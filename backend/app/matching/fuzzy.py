# Fuzzy name-matching primitives, pure stdlib so the matching core is unit-testable in isolation from the web layer. Scores only — never auto-clears or auto-blocks.

from __future__ import annotations

import unicodedata
from functools import lru_cache

__all__ = [
    "normalise",
    "levenshtein",
    "levenshtein_ratio",
    "jaro",
    "jaro_winkler",
    "token_sort_ratio",
    "similarity",
]

# stripped when comparing entity names so "Sunrise Trading Corp." and "Sunrise Trading" are treated as the same core
_ENTITY_NOISE = {
    "corp", "corporation", "inc", "incorporated", "llc", "ltd", "limited",
    "co", "company", "plc", "gmbh", "sa", "ag", "bv", "nv", "pte", "llp",
    "trading", "holdings", "group", "international", "intl",
}

# The Arabic definite article ("al-") is romanised inconsistently across sanctions lists
# and news sources (al-, el-, ad-, ash-, ...) depending on the sun-letter it precedes.
# Left in as an ordinary token, an unmatched "Al" vs "El" pair (~0.67 similarity, below
# the token-match floor) drags the Dice score down even when the given name and surname
# both match strongly — e.g. "Muammar Al-Qadafi" vs "Moammar El-Gadhafi" scored 0.588
# (a MISS at the 0.85 fuzzy threshold) though "Muammar"~"Moammar" (0.91) and
# "Qadafi"~"Gadhafi" (0.85) both cleared it individually. Always stripped, on both sides
# of an individual or entity comparison, the same way corporate suffixes are.
_TRANSLITERATION_PARTICLES = {"al", "el", "ad", "ash", "adh", "ath"}


def strip_accents(text: str) -> str:
    """Fold accented characters to their ASCII base (José -> Jose)."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


@lru_cache(maxsize=8192)
def normalise(name: str, *, drop_entity_noise: bool = False) -> str:
    # memoized: a screen re-normalises the same query name once per candidate (50k+ times), so this collapses that to one computation
    if not name:
        return ""
    text = strip_accents(name).lower()
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text)
    tokens = [t for t in cleaned.split() if t]
    tokens = [t for t in tokens if t not in _TRANSLITERATION_PARTICLES] or tokens
    if drop_entity_noise:
        tokens = [t for t in tokens if t not in _ENTITY_NOISE] or tokens
    return " ".join(tokens)


def levenshtein(a: str, b: str) -> int:
    """Classic Levenshtein edit distance between two strings."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def levenshtein_ratio(a: str, b: str) -> float:
    """Normalised Levenshtein similarity in [0, 1]."""
    if not a and not b:
        return 1.0
    longest = max(len(a), len(b))
    if longest == 0:
        return 1.0
    return 1.0 - levenshtein(a, b) / longest


def jaro(a: str, b: str) -> float:
    """Jaro similarity in [0, 1]."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    match_dist = max(len(a), len(b)) // 2 - 1
    if match_dist < 0:
        match_dist = 0

    a_matches = [False] * len(a)
    b_matches = [False] * len(b)
    matches = 0
    for i, ca in enumerate(a):
        lo = max(0, i - match_dist)
        hi = min(i + match_dist + 1, len(b))
        for j in range(lo, hi):
            if b_matches[j] or ca != b[j]:
                continue
            a_matches[i] = b_matches[j] = True
            matches += 1
            break
    if matches == 0:
        return 0.0

    transpositions = 0
    k = 0
    for i in range(len(a)):
        if not a_matches[i]:
            continue
        while not b_matches[k]:
            k += 1
        if a[i] != b[k]:
            transpositions += 1
        k += 1
    transpositions //= 2

    m = matches
    return (m / len(a) + m / len(b) + (m - transpositions) / m) / 3.0


def jaro_winkler(a: str, b: str, *, prefix_weight: float = 0.1) -> float:
    """Jaro-Winkler similarity — boosts scores for a shared prefix."""
    base = jaro(a, b)
    prefix = 0
    for ca, cb in zip(a, b):
        if ca != cb or prefix == 4:
            break
        prefix += 1
    return base + prefix * prefix_weight * (1 - base)


def token_sort_ratio(a: str, b: str) -> float:
    """Order-independent comparison — matches 'Juan Dela Cruz' vs 'Cruz Juan Dela'."""
    a_sorted = " ".join(sorted(a.split()))
    b_sorted = " ".join(sorted(b.split()))
    return jaro_winkler(a_sorted, b_sorted)


# tuned so transliteration variants (Ahmed<->Ahmad, Mohammed<->Muhammad) still pair, while unrelated parts do not
_TOKEN_MATCH_FLOOR = 0.82


def _token_alignment(q_tokens: list[str], c_tokens: list[str]) -> tuple[float, int]:
    # greedy best-pairing; each token matches at most one counterpart, so a single shared part can't imply the whole names match
    used: set[int] = set()
    total = 0.0
    pairs = 0
    for qt in q_tokens:
        best, best_j = 0.0, -1
        for j, ct in enumerate(c_tokens):
            if j in used:
                continue
            s = jaro_winkler(qt, ct)
            if s > best:
                best, best_j = s, j
        if best_j >= 0 and best >= _TOKEN_MATCH_FLOOR:
            used.add(best_j)
            total += best
            pairs += 1
    return total, pairs


def similarity(query: str, candidate: str, *, entity: bool = False) -> float:
    # token-aware, not one opaque string: prevents a shared first name (e.g. "Ahmad") from inflating unrelated people's score
    q = normalise(query, drop_entity_noise=entity)
    c = normalise(candidate, drop_entity_noise=entity)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0

    q_tokens = q.split()
    c_tokens = c.split()
    total, pairs = _token_alignment(q_tokens, c_tokens)

    dice = (2 * total) / (len(q_tokens) + len(c_tokens))

    # containment only lifts the score when EVERY query token matches (a deliberate partial search); otherwise Dice governs, fixing the "one shared token = 100%" bug
    if pairs == len(q_tokens):
        score = max(dice, total / len(q_tokens))
    else:
        score = dice

    # Single-token names get a typo-tolerant floor (no token structure to lean on).
    if len(q_tokens) == 1 and len(c_tokens) == 1:
        score = max(score, jaro_winkler(q, c), levenshtein_ratio(q, c))

    return round(min(1.0, score), 4)
