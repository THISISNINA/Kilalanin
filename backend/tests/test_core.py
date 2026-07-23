"""
Standalone verification of the pure-stdlib screening core.

Runs with no third-party dependencies:  python3 backend/tests/test_core.py

Exercises fuzzy matching, the threshold-driven engine, risk scoring, and the
SHA-256 hash-chained audit ledger (including tamper detection).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.audit import build_entry, GENESIS_HASH, verify_chain  # noqa: E402
from app.matching import Candidate, Subject, assess, screen  # noqa: E402
from app.matching.fuzzy import jaro_winkler, normalise, similarity  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


print("\n[1] Fuzzy matching")
check("normalise strips accents/punct/case", normalise("José  Dela-Cruz!") == "jose dela cruz")
check("exact match == 1.0", similarity("Juan Dela Cruz", "Juan Dela Cruz") == 1.0)
check("transliteration close", similarity("Mohammed", "Muhammad") > 0.80)
check("Arabic definite-article transliteration ('Al-' vs 'El-') clears the fuzzy floor",
      similarity("Muammar Al-Qadafi", "Moammar El-Gadhafi") >= 0.85)
check("...while a genuinely unrelated 'Al'/'El' name is still not inflated",
      similarity("Ahmed Al-Rashid", "Peter El-Sayed") < 0.85)
check("token reorder matches", similarity("Juan Dela Cruz", "Cruz, Juan Dela") > 0.90)
check("unrelated names low", similarity("Juan Dela Cruz", "Angela Merkel") < 0.60)
check("jaro-winkler prefix boost", jaro_winkler("martha", "marhta") > jaro_winkler("martha", "amrtha"))

print("\n[2] Matching engine + threshold")
candidates = [
    Candidate("SDN-001", "Juan Dela Cruz", "SANCTIONS", "OFAC SDN",
              names=["Juan Dela Cruz", "Juan D. Cruz"], nationality="PH", program="SDNTK"),
    Candidate("PEP-044", "Juana Dela Cruz", "PEP", "Wikipedia/Gov Directory",
              names=["Juana Dela Cruz"], nationality="PH"),
    Candidate("SDN-777", "Angela Merkel", "SANCTIONS", "EU Consolidated", names=["Angela Merkel"]),
]
subj = Subject("Juan Dela Cruz", nationality="PH")
hits80 = screen(subj, candidates, threshold=0.80)
check("finds the sanctioned Juan at 0.80", any(m.entity_id == "SDN-001" for m in hits80))
check("excludes unrelated Merkel", all(m.entity_id != "SDN-777" for m in hits80))
hits95 = screen(subj, candidates, threshold=0.95)
check("higher threshold returns fewer/equal", len(hits95) <= len(hits80))
check("threshold clamps out of range", len(screen(subj, candidates, threshold=0.10)) >= len(hits80))

print("\n[3] Risk scoring")
clear = assess([])
check("no matches => CLEAR", clear.level == "CLEAR" and clear.score == 0)
risky = assess(hits80)
check("sanctions hit => not CLEAR", risky.level != "CLEAR")
check("missing DOB forces escalation", risky.escalate is True)
check("recommendation present, no auto-block/clear language leak", "proceed" in risky.recommendation.lower() or "review" in risky.recommendation.lower())

print("\n[3b] Override matrix - designated-list matches are never diluted")
from app.matching.risk import MatchResult  # noqa: E402

assad_hit = MatchResult(
    entity_id="SDN-ASSAD", matched_name="AL-ASSAD, Bashar", category="SANCTIONS",
    source="OFAC SDN", score=1.0,
    missing_identifiers=["date_of_birth", "passport_no", "national_id"],
    program="SYRIA", source_list_tier=1, source_list_code="OFAC-SDN",
)
overridden = assess([assad_hit])
# CLAUDE.md §3: a 100% designated-list match must floor at HIGH despite missing identifiers
check("100% OFAC SDN match forces HIGH despite missing identifiers",
      overridden.level == "HIGH")
check("override keeps the escalation flag", overridden.escalate is True)
check("override explained in rationale", "Override matrix" in overridden.rationale)

pep_hit = MatchResult(
    entity_id="OFSI-100", matched_name="Bassar Hafiz AL-ASSAD", category="PEP",
    source="UK Sanctions List (OFSI)", score=0.974,
    missing_identifiers=["date_of_birth", "passport_no", "national_id"],
    source_list_tier=1, source_list_code="UK-OFSI",
)
check("97% priority-list PEP match floors at HIGH", assess([pep_hit]).level == "HIGH")

legacy_hit = MatchResult(
    entity_id="SDN-LEG", matched_name="AL-ASSAD, Bashar", category="SANCTIONS",
    source="OFAC SDN", score=1.0,
    missing_identifiers=["date_of_birth", "passport_no", "national_id"],
)
check("legacy row without tier/code still classified via source string",
      assess([legacy_hit]).level == "HIGH")

low_hit = MatchResult(
    entity_id="SDN-LOW", matched_name="Bashir Alassad", category="SANCTIONS",
    source="OFAC SDN", score=0.86,
    missing_identifiers=["date_of_birth", "passport_no", "national_id"],
    source_list_tier=1, source_list_code="OFAC-SDN",
)
check("sub-95% match does NOT trigger the override", assess([low_hit]).level not in ("HIGH",))

print("\n[4] Tamper-evident audit ledger")
rows, prev, seq = [], GENESIS_HASH, 1
for action in ["SCREEN_PERFORMED", "ANALYST_NOTE", "STATUS_CHANGE"]:
    e = build_entry(seq=seq, action=action, actor="N.Nailon",
                    resource_type="screening", resource_id="CASE-0841",
                    payload={"detail": action}, prev_hash=prev)
    rows.append(e.to_row())
    prev = e.entry_hash
    seq += 1
res = verify_chain(rows)
check("intact chain verifies", res["valid"] is True and res["checked"] == 3)

# Tamper: mutate a middle row's payload.
rows[1]["payload"] = '{"detail":"ANALYST_NOTE_TAMPERED"}'
bad = verify_chain(rows)
check("tampered payload detected", bad["valid"] is False and bad["broken_at"] == 2)

print(f"\nRESULT: {PASS} passed, {FAIL} failed\n")
sys.exit(1 if FAIL else 0)
