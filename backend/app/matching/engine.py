"""
Matching engine — ties fuzzy name matching to the configurable threshold and
identifier corroboration, producing MatchResult objects for the risk engine.

`screen()` is deliberately storage-agnostic: it takes the query subject and an
iterable of candidate records (already loaded from the DB), so it can be unit
tested with in-memory fixtures and reused by both the individual and entity
screening flows.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .fuzzy import similarity
from .risk import MatchResult

# Threshold is clamped to the regulatory-sane band.
MIN_THRESHOLD = 0.60
MAX_THRESHOLD = 1.00

# The analyst UI no longer exposes a raw percentage. It exposes a Match Mode
# toggle, which maps to one of these internal thresholds:
#   * exact — strict: only true (normalised-equal / near-identical) matches.
#   * fuzzy — tolerant: catches minor spelling variants & transliterations.
MODE_THRESHOLDS = {"exact": 1.00, "fuzzy": 0.85}
DEFAULT_MODE = "fuzzy"


def threshold_for_mode(mode: str | None) -> float:
    """Resolve a Match Mode ('exact' | 'fuzzy') to its internal threshold."""
    return MODE_THRESHOLDS.get((mode or DEFAULT_MODE).lower(), MODE_THRESHOLDS[DEFAULT_MODE])


@dataclass
class Subject:
    """The person or entity being screened."""

    full_name: str
    entity: bool = False
    date_of_birth: str | None = None
    nationality: str | None = None
    country_residence: str | None = None
    passport_no: str | None = None
    national_id: str | None = None
    registry_code: str | None = None            # corporate registry / tax ID
    aliases: list[str] = field(default_factory=list)
    # Strip low-value corporate words ("Ltd", "Inc", "Co") before matching.
    # Defaults to True for entities; the corporate UI exposes this as a toggle.
    strip_noise: bool | None = None

    def noise_enabled(self) -> bool:
        return self.entity if self.strip_noise is None else self.strip_noise

    def provided_identifiers(self) -> dict[str, str | None]:
        return {
            "date_of_birth": self.date_of_birth,
            "passport_no": self.passport_no,
            "national_id": self.national_id,
            "nationality": self.nationality,
            "country_residence": self.country_residence,
        }


@dataclass
class Candidate:
    """A watchlist record loaded from the local normalized store."""

    entity_id: str
    primary_name: str
    category: str
    source: str
    names: list[str] = field(default_factory=list)  # primary + aliases
    date_of_birth: str | None = None
    nationality: str | None = None
    passport_no: str | None = None
    national_id: str | None = None
    program: str | None = None
    listing_ref: str | None = None
    source_list_tier: int | None = None
    source_list_code: str | None = None


def clamp_threshold(value: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.80
    return max(MIN_THRESHOLD, min(MAX_THRESHOLD, v))


def _identifier_overlap(subject: Subject, candidate: Candidate) -> tuple[list[str], list[str]]:
    """Return (matched_identifiers, missing_identifiers) for corroboration.

    An identifier is 'matched' only when both sides supply it AND they agree.
    An identifier is 'missing' when the subject did not supply it OR the
    candidate record has no value to compare — this drives homonym escalation.
    """
    matched: list[str] = []
    missing: list[str] = []
    pairs = {
        "date_of_birth": (subject.date_of_birth, candidate.date_of_birth),
        "passport_no": (subject.passport_no, candidate.passport_no),
        "national_id": (subject.national_id, candidate.national_id),
        "nationality": (subject.nationality, candidate.nationality),
    }
    for ident, (s_val, c_val) in pairs.items():
        if s_val and c_val:
            if str(s_val).strip().lower() == str(c_val).strip().lower():
                matched.append(ident)
            # a positive disagreement is neither 'matched' nor 'missing'
        else:
            missing.append(ident)
    return matched, missing


# Shared scoring pool, created on first use. One pool for the process — a
# per-request pool would pay thread startup on every screen.
_SCORING_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()


def _scoring_pool() -> ThreadPoolExecutor:
    global _SCORING_POOL
    if _SCORING_POOL is None:
        with _POOL_LOCK:
            if _SCORING_POOL is None:
                from .. import config

                _SCORING_POOL = ThreadPoolExecutor(
                    max_workers=max(1, config.MATCH_WORKERS),
                    thread_name_prefix="kilala-match",
                )
    return _SCORING_POOL


def _score_chunk(
    subject: Subject,
    query_names: list[str],
    noise: bool,
    th: float,
    chunk: list[Candidate],
) -> list[MatchResult]:
    """Score one slice of candidates. Pure function of its arguments, so chunks
    can run on any thread in any order without sharing state."""
    results: list[MatchResult] = []
    for cand in chunk:
        cand_names = cand.names or [cand.primary_name]
        best = 0.0
        best_name = cand.primary_name
        for qn in query_names:
            for cn in cand_names:
                s = similarity(qn, cn, entity=noise)
                if s > best:
                    best, best_name = s, cn
        if best < th:
            continue
        matched_ids, missing_ids = _identifier_overlap(subject, cand)
        results.append(
            MatchResult(
                entity_id=cand.entity_id,
                matched_name=best_name,
                category=cand.category,
                source=cand.source,
                score=best,
                matched_identifiers=matched_ids,
                missing_identifiers=missing_ids,
                program=cand.program,
                listing_ref=cand.listing_ref,
                source_list_tier=cand.source_list_tier,
                source_list_code=cand.source_list_code,
            )
        )
    return results


def _watchlist_chunks(candidates: list[Candidate], workers: int) -> list[list[Candidate]]:
    """Partition candidates by source watchlist, then split oversized lists.

    Grouping by source is what makes the fan-out "check every enabled watchlist
    concurrently" rather than an arbitrary shard; the secondary split keeps one
    dominant list (e.g. OFAC SDN at 10x the others) from serialising the run.
    """
    by_source: dict[str, list[Candidate]] = {}
    for c in candidates:
        by_source.setdefault(c.source, []).append(c)
    target = max(500, len(candidates) // max(1, workers))
    chunks: list[list[Candidate]] = []
    for group in by_source.values():
        for i in range(0, len(group), target):
            chunks.append(group[i : i + target])
    return chunks


def screen(
    subject: Subject,
    candidates: list[Candidate],
    *,
    threshold: float = 0.80,
) -> list[MatchResult]:
    """Score every candidate against the subject; return those >= threshold.

    The subject's aliases are considered, and the best-scoring alias/name pair
    is used. Never auto-clears or auto-blocks; simply returns scored candidates.

    Enabled watchlists are checked concurrently: candidates are partitioned by
    source list and scored on a shared thread pool. Output is deterministic
    regardless of chunking — results carry no ordering state and the final sort
    breaks score ties on entity_id.
    """
    from .. import config

    th = clamp_threshold(threshold)
    query_names = [subject.full_name, *subject.aliases]
    noise = subject.noise_enabled()

    chunks = _watchlist_chunks(candidates, config.MATCH_WORKERS)
    if len(candidates) < config.MATCH_PARALLEL_MIN_CANDIDATES or len(chunks) < 2:
        results = _score_chunk(subject, query_names, noise, th, candidates)
    else:
        futures = [
            _scoring_pool().submit(_score_chunk, subject, query_names, noise, th, chunk)
            for chunk in chunks
        ]
        results = [m for f in futures for m in f.result()]

    results.sort(key=lambda m: (-m.score, m.entity_id))
    return results
