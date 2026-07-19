"""
Composite risk-scoring engine.

Turns a set of candidate matches into a single risk level
(HIGH / MEDIUM / LOW / CLEAR) plus a numeric 0..100 score.

The legacy CRITICAL tier is deprecated (CLAUDE.md §3): the platform recognises
exactly three risk tiers — LOW, MEDIUM and HIGH. `normalize_level()` maps any
legacy CRITICAL value (old stored cases, old tenant settings) to HIGH.

The engine is a *framework tool*: it never auto-clears or auto-blocks. It
produces a recommendation and an escalation flag for a human analyst. Risk
appetite (category weights and level cut-offs) is configurable per customer via
the settings API, satisfying the "inject your own risk appetite" requirement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

# Category severity weights (0..1). Higher = more serious.
DEFAULT_CATEGORY_WEIGHTS = {
    "SANCTIONS": 1.00,
    "CRIMINAL": 0.90,
    "PEP": 0.70,
    "REGULATORY": 0.65,
    "ADVERSE_MEDIA": 0.55,
}

# Composite-score cut-offs mapping to risk levels.
DEFAULT_LEVEL_THRESHOLDS = {
    "HIGH": 65,
    "MEDIUM": 40,
    "LOW": 1,
    # anything below LOW -> CLEAR
}

RISK_ORDER = ["CLEAR", "LOW", "MEDIUM", "HIGH"]


def normalize_level(level: str | None) -> str:
    """Map the deprecated CRITICAL tier (and unknown values) into the
    three-tier model. Safe on already-normal values."""
    if not level:
        return "CLEAR"
    level = level.upper()
    return "HIGH" if level == "CRITICAL" else level


def normalize_thresholds(thresholds: dict[str, int] | None) -> dict[str, int] | None:
    """Drop the deprecated CRITICAL cut-off from tenant-stored thresholds."""
    if not thresholds:
        return thresholds
    return {k: v for k, v in thresholds.items() if k.upper() != "CRITICAL"}

# Identifiers that strengthen or weaken confidence in a match.
STRONG_IDENTIFIERS = ("date_of_birth", "passport_no", "national_id")
WEAK_IDENTIFIERS = ("nationality", "country_residence", "birth_country")

# ---------------------------------------------------------------------------
# Override matrix.
#
# A near-perfect name hit against a designated high-priority list (a global
# sanctions regime or terrorism list) must NEVER be diluted below its floor by
# the missing-identifier deduction. A universally designated state actor with a
# 100% name match is not a homonym problem — it is a prohibited-party problem;
# the analyst still adjudicates, but the tier reflects the true exposure.
# ---------------------------------------------------------------------------
OVERRIDE_MIN_SCORE = 0.95          # name-match score that arms the override
HIGH_PRIORITY_TIERS = (1, 3)       # Global Sanctions, Terrorism Lists
HIGH_PRIORITY_LIST_CODES = {
    "OFAC-SDN", "OFAC-CONS", "OFAC-SSI", "UNSC", "UK-OFSI", "EU-FSF",
    "UN-ALQAIDA-ISIL", "UK-TAFL", "EU-TERROR",
}
# Category of the triggering match → forced risk floor. HIGH is the top tier:
# a designated party / state actor floors at HIGH (never Medium — CLAUDE.md §3).
OVERRIDE_FLOOR = {
    "SANCTIONS": "HIGH",
    "PEP": "HIGH",
    "CRIMINAL": "HIGH",
    "REGULATORY": "HIGH",
    "ADVERSE_MEDIA": "HIGH",
}


def _is_high_priority_list(match: MatchResult) -> bool:
    if match.source_list_tier in HIGH_PRIORITY_TIERS:
        return True
    if (match.source_list_code or "").upper() in HIGH_PRIORITY_LIST_CODES:
        return True
    # Legacy rows ingested before the taxonomy backfill carry no tier/code —
    # classify their source string on the fly.
    if match.source_list_tier is None and not match.source_list_code:
        from ..taxonomy import classify_source
        tier, code = classify_source(match.source, match.category, match.program)
        return tier in HIGH_PRIORITY_TIERS or code in HIGH_PRIORITY_LIST_CODES
    return False


def _override_floor(matches: list[MatchResult]) -> tuple[str, MatchResult] | None:
    """Return (forced_level, triggering_match) when the override matrix fires."""
    best: tuple[str, MatchResult] | None = None
    for m in matches:
        if m.score < OVERRIDE_MIN_SCORE or not _is_high_priority_list(m):
            continue
        floor = OVERRIDE_FLOOR.get(m.category, "HIGH")
        if best is None or RISK_ORDER.index(floor) > RISK_ORDER.index(best[0]):
            best = (floor, m)
    return best


@dataclass
class MatchResult:
    """A single candidate hit produced by the matching engine."""

    entity_id: str
    matched_name: str
    category: str                 # SANCTIONS | PEP | CRIMINAL | ADVERSE_MEDIA | REGULATORY
    source: str                   # e.g. "OFAC SDN", "EU Consolidated"
    score: float                  # fuzzy similarity 0..1
    matched_identifiers: list[str] = field(default_factory=list)
    missing_identifiers: list[str] = field(default_factory=list)
    program: str | None = None    # sanctions program / list detail
    listing_ref: str | None = None
    source_list_tier: int | None = None   # 10-tier taxonomy tier (1..10)
    source_list_code: str | None = None   # e.g. OFAC-SDN, UNSC, BIS-EL
    narrative: str | None = None  # AI compliance narrative (filled later)


@dataclass
class RiskAssessment:
    level: str
    score: int
    recommendation: str
    escalate: bool
    rationale: str
    matches: list[MatchResult]


def _confidence_factor(match: MatchResult) -> float:
    """Scale a match by how well its identifiers are corroborated.

    Missing strong identifiers (DOB, passport) reduce confidence and force the
    homonym / escalation path rather than a clean high-confidence hit.
    """
    factor = 1.0
    for ident in STRONG_IDENTIFIERS:
        if ident in match.missing_identifiers:
            factor -= 0.12
    for ident in match.matched_identifiers:
        if ident in STRONG_IDENTIFIERS:
            factor += 0.06
    return max(0.5, min(1.15, factor))


def assess(
    matches: Iterable[MatchResult],
    *,
    category_weights: dict[str, float] | None = None,
    level_thresholds: dict[str, int] | None = None,
) -> RiskAssessment:
    """Compute a composite risk assessment for a screening result set."""
    weights = category_weights or DEFAULT_CATEGORY_WEIGHTS
    thresholds = normalize_thresholds(level_thresholds) or DEFAULT_LEVEL_THRESHOLDS
    matches = list(matches)

    if not matches:
        return RiskAssessment(
            level="CLEAR",
            score=0,
            recommendation="No matches above threshold. Standard onboarding may proceed subject to internal policy.",
            escalate=False,
            rationale="Screening returned no candidate matches at the configured threshold.",
            matches=[],
        )

    # Composite = strongest single hit (0.7 weight) + breadth of hits (0.3).
    contributions = []
    for m in matches:
        w = weights.get(m.category, 0.5)
        contributions.append(m.score * w * _confidence_factor(m))
    peak = max(contributions)
    breadth = sum(contributions) / len(contributions)
    composite = round((0.7 * peak + 0.3 * breadth) * 100)
    composite = max(0, min(100, composite))

    level = "CLEAR"
    for name in ("HIGH", "MEDIUM", "LOW"):
        if composite >= thresholds.get(name, 999):
            level = name
            break

    # Override matrix: a >=95% hit on a high-priority list forces its floor
    # regardless of missing secondary identifiers.
    override = _override_floor(matches)
    if override and RISK_ORDER.index(override[0]) > RISK_ORDER.index(level):
        forced, trigger = override
        level = forced
        composite = max(composite, min(100, thresholds.get(forced, composite)))
    else:
        override = None

    # Missing key identifiers => escalate (homonym management path).
    any_missing_strong = any(
        set(STRONG_IDENTIFIERS) & set(m.missing_identifiers) for m in matches
    )
    escalate = level == "HIGH" or any_missing_strong

    top = max(matches, key=lambda m: m.score)
    rationale = (
        f"{len(matches)} candidate match(es); strongest is a {top.score:.0%} name "
        f"match against {top.source} ({top.category}). Composite score {composite}/100."
    )
    if override:
        _forced, trigger = override
        rationale += (
            f" Override matrix applied: {trigger.score:.0%} name match against the "
            f"high-priority list {trigger.source}"
            f"{f' ({trigger.source_list_code})' if trigger.source_list_code else ''} — "
            f"risk floored at {level}; missing secondary identifiers do not dilute a "
            "designated-list match."
        )
    elif any_missing_strong:
        rationale += " Key identifiers (DOB / passport) are missing — homonym risk cannot be excluded."

    recommendation = _recommendation(level, escalate)

    # Order matches strongest-first for the analyst.
    matches.sort(key=lambda m: (weights.get(m.category, 0.5) * m.score), reverse=True)
    return RiskAssessment(
        level=level,
        score=composite,
        recommendation=recommendation,
        escalate=escalate,
        rationale=rationale,
        matches=matches,
    )


def recommendation_for(level: str, escalate: bool = False) -> str:
    """Public helper: the standard analyst recommendation for a risk level.
    Used by the case API so a stored case shows the same guidance the live
    screening response carried."""
    return _recommendation(level, escalate)


def _recommendation(level: str, escalate: bool) -> str:
    level = normalize_level(level)
    if level == "HIGH":
        return ("Do NOT proceed without compliance sign-off. Escalate for manual "
                "adjudication before onboarding; treat a designated-list match as a "
                "potential true match and request additional identifiers to confirm "
                "or discount it. File for MLRO review where the trigger is a "
                "prohibited list.")
    if level == "MEDIUM":
        return ("Analyst review required. Corroborate identity with supporting documents; "
                "apply enhanced due diligence if the match is not discounted.")
    if level == "LOW":
        base = "Low-confidence hit. Analyst should review and document a discount rationale."
        return base + (" Escalation flagged due to missing identifiers." if escalate else "")
    return "No action beyond standard record-keeping."
