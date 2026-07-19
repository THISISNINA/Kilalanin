"""
Fuzzy name-matching primitives for the Kilalanin screening engine.

Pure standard library — no third-party dependencies — so the matching core can
run, be unit-tested, and be reasoned about in isolation from the web layer.

Algorithms implemented:
  * normalise()        – deterministic name canonicalisation
  * levenshtein()      – edit distance + ratio (0..1)
  * jaro() / jaro_winkler() – Jaro-Winkler similarity (0..1)
  * token_sort_ratio() – order-independent token comparison
  * similarity()       – composite score used by the engine

The engine treats a score >= `threshold` (0.60..0.95, supplied per request) as a
candidate match. Nothing here auto-clears or auto-blocks; it only scores.
"""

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

# Common corporate suffixes stripped when comparing entity names so that
# "Sunrise Trading Corp." and "Sunrise Trading" are treated as the same core.
_ENTITY_NOISE = {
    "corp", "corporation", "inc", "incorporated", "llc", "ltd", "limited",
    "co", "company", "plc", "gmbh", "sa", "ag", "bv", "nv", "pte", "llp",
    "trading", "holdings", "group", "international", "intl",
}


def strip_accents(text: str) -> str:
    """Fold accented characters to their ASCII base (José -> Jose)."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


@lru_cache(maxsize=8192)
def normalise(name: str, *, drop_entity_noise: bool = False) -> str:
    """Canonicalise a name for comparison.

    Lowercase, strip accents, remove punctuation, collapse whitespace, and
    optionally drop generic corporate suffixes. Deterministic so identical
    inputs always hash/compare identically (important for the audit ledger) —
    which is also why it can be memoized: during a screen the QUERY name is
    re-normalised once per candidate (50k+ times); the cache collapses that to
    one computation, and hot entries survive eviction because they are
    re-requested on every comparison. Thread-safe (lru_cache locks internally).
    """
    if not name:
        return ""
    text = strip_accents(name).lower()
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text)
    tokens = [t for t in cleaned.split() if t]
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

    # Count transpositions.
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


# A per-token pair must clear this to count as "the same name part". Tuned so
# transliteration variants (Ahmed↔Ahmad, Mohammed↔Muhammad) still pair, while
# unrelated parts (Adriss↔Hasan) do not.
_TOKEN_MATCH_FLOOR = 0.82


def _token_alignment(q_tokens: list[str], c_tokens: list[str]) -> tuple[float, int]:
    """Greedy best-pairing of two token lists.

    Returns (summed_score_of_matched_pairs, matched_pair_count). Each query
    token is matched to at most one candidate token (and vice versa), and only
    pairs at or above `_TOKEN_MATCH_FLOOR` are counted — so a single shared name
    part cannot, on its own, imply the whole names match.
    """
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
    """Composite, token-aware similarity score used by the matching engine.

    Name matching is done part-by-part rather than as one opaque string. This
    prevents a shared first name (e.g. "Ahmad") from inflating the score of two
    otherwise unrelated people ("Ahmad Adriss" vs "Ahmad Hasan Muhammad"), while
    still rewarding transliteration variants and reordered name parts.

    The score is the strongest of:
      * a Dice-style token overlap  — 2·Σmatched / (|q|+|c|), penalising extra
        unmatched parts on EITHER side;
      * containment                 — matched / min(|q|,|c|), so a genuine
        subset ("Putin" ⊂ "Vladimir Putin") still scores well;
      * a whole-string Levenshtein floor, but only for single-token names, to
        catch simple typos ("Putin" vs "Putyn").

    Returns a value in [0, 1] rounded to 4 dp.
    """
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

    # Query-coverage rule (fixes the "one shared token = 100%" bug):
    # containment may only lift the score when EVERY query token is matched —
    # i.e. a deliberate partial search such as "Putin" -> "Vladimir Putin".
    # When some query tokens go unmatched ("Nina Bianca Nailon" vs a lone
    # "Bianca"), Dice governs, and each unmatched query token drags the score
    # down proportionally. No single-token hit can ever reach 100% of a
    # multi-token query.
    if pairs == len(q_tokens):
        score = max(dice, total / len(q_tokens))
    else:
        score = dice

    # Single-token names get a typo-tolerant floor (no token structure to lean on).
    if len(q_tokens) == 1 and len(c_tokens) == 1:
        score = max(score, jaro_winkler(q, c), levenshtein_ratio(q, c))

    return round(min(1.0, score), 4)
