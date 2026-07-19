"""
CLAUDE.md §4 state-machine verification: a case may only reach a closed status
("Cleared" / "Blocked") once EVERY hit is explicitly adjudicated.

Runs with no third-party dependencies:  python3 backend/tests/test_state_machine.py

Reproduces the CASE001 regression (9 matches, 7 hit-level false positives) and
verifies: partial adjudication never closes the case, full adjudication does,
a hit-level TRUE_MATCH anywhere resolves to Blocked, the manual status route
rejects premature closes with 409, and the boot migration reopens legacy
prematurely-closed rows.
"""

import json
import os
import sys
import tempfile

if "KILALA_DB" not in os.environ:
    os.environ["KILALA_DB"] = os.path.join(
        tempfile.mkdtemp(prefix="kilalanin-statemachine-"), "test.db"
    )

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException  # noqa: E402

from app import db  # noqa: E402
from app.routers.screen import StatusIn, change_status  # noqa: E402
from app.routers.workflow import DispositionIn, set_disposition  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


USER = {"name": "QA Analyst", "company_id": "CO-TEST"}


def make_case(case_id, n_matches, status="Hit"):
    db.insert_screening(
        {
            "id": case_id, "company_id": "CO-TEST", "inquiry_ref": None,
            "batch_id": None, "subject_type": "individual",
            "subject_name": "Bashar Al-assad", "subject_data": "{}",
            "threshold": 0.85, "modules": json.dumps(["SANCTIONS"]),
            "risk_level": "HIGH", "risk_score": 90, "hit_count": n_matches,
            "escalate": 1, "status": status, "owner": "QA Analyst",
        },
        [
            {
                "screening_id": case_id, "entity_id": f"{case_id}-E{i}",
                "matched_name": f"AL-ASSAD variant {i}", "category": "SANCTIONS",
                "source": "OFAC SDN", "program": None, "listing_ref": None,
                "score": 0.97, "matched_identifiers": "[]",
                "missing_identifiers": "[]", "source_list_tier": 1,
                "source_list_code": "OFAC-SDN", "narrative": None,
            }
            for i in range(1, n_matches + 1)
        ],
    )


def close_hit(case_id, entity_id, disposition="FALSE_POSITIVE"):
    return set_disposition(
        case_id,
        DispositionIn(disposition=disposition, justification="QA adjudication",
                      match_entity_id=entity_id),
        user=USER,
    )


db.init_db()

print("\n[1] CASE001 regression — partial adjudication must NOT close the case")
make_case("CASE001", 9)
resp = None
for i in range(1, 8):                       # close 7 of 9 hits
    resp = close_hit("CASE001", f"CASE001-E{i}")
case = db.get_screening("CASE001")
check("7 of 9 closed => status stays open (not Cleared)", case["status"] not in db.CLOSED_STATUSES)
check("status preserved as 'Hit' while hits remain", case["status"] == "Hit")
check("response reports 2 open matches", resp["resolution"]["open_matches"] == 2)
check("response status matches stored status", resp["status"] == case["status"])

print("\n[2] Full adjudication closes the case")
close_hit("CASE001", "CASE001-E8")
resp = close_hit("CASE001", "CASE001-E9")
case = db.get_screening("CASE001")
check("9 of 9 closed => Cleared", case["status"] == "Cleared")
check("response reports 0 open matches", resp["resolution"]["open_matches"] == 0)

print("\n[3] A confirmed true match anywhere resolves the case as Blocked")
make_case("CASE-TM", 2)
close_hit("CASE-TM", "CASE-TM-E1", "TRUE_MATCH")
check("1 of 2 closed => still open", db.get_screening("CASE-TM")["status"] not in db.CLOSED_STATUSES)
close_hit("CASE-TM", "CASE-TM-E2")
check("fully adjudicated with a TRUE_MATCH => Blocked", db.get_screening("CASE-TM")["status"] == "Blocked")

print("\n[4] Case-level disposition is a bulk adjudication and may close directly")
make_case("CASE-BULK", 3)
resp = set_disposition(
    "CASE-BULK",
    DispositionIn(disposition="FALSE_POSITIVE", justification="bulk close"),
    user=USER,
)
check("bulk close => Cleared", db.get_screening("CASE-BULK")["status"] == "Cleared")
check("bulk close reports 0 open", resp["resolution"]["open_matches"] == 0)

print("\n[5] Manual status route rejects premature closes")
make_case("CASE-MAN", 2)
close_hit("CASE-MAN", "CASE-MAN-E1")
try:
    change_status("CASE-MAN", StatusIn(status="Cleared"), user=USER)
    check("Cleared rejected while 1 hit open (409)", False)
except HTTPException as exc:
    check("Cleared rejected while 1 hit open (409)", exc.status_code == 409)
    check("rejection names the open-hit count", "1 of 2" in exc.detail)
change_status("CASE-MAN", StatusIn(status="Escalated"), user=USER)
check("open statuses still writable", db.get_screening("CASE-MAN")["status"] == "Escalated")
close_hit("CASE-MAN", "CASE-MAN-E2")
change_status("CASE-MAN", StatusIn(status="Cleared"), user=USER)
check("Cleared accepted once all hits adjudicated", db.get_screening("CASE-MAN")["status"] == "Cleared")

print("\n[6] Boot migration reopens legacy prematurely-closed cases")
make_case("CASE-LEG", 3, status="Cleared")           # closed by the old bug…
db.add_disposition("CASE-LEG", "CASE-LEG-E1", "FALSE_POSITIVE", "old", "QA Analyst")
make_case("CASE-OK", 2, status="Cleared")            # …vs a legitimate bulk close
db.add_disposition("CASE-OK", None, "FALSE_POSITIVE", "bulk", "QA Analyst")
with db.cursor() as conn:
    db._migrate_premature_closures(conn)
check("premature closure reopened => To Be Reviewed",
      db.get_screening("CASE-LEG")["status"] == "To Be Reviewed")
check("legitimately bulk-closed case untouched",
      db.get_screening("CASE-OK")["status"] == "Cleared")

print("\n[7] Supersession — a case-level close is bulk only when it is the LATEST closing action")
# The CASE-000018 artifact: an accidental case-level FP recorded FIRST, then
# hit-level closes. The stale bulk row must not close the case while matches
# remain uncovered.
make_case("CASE-SUP", 4)
set_disposition(
    "CASE-SUP",
    DispositionIn(disposition="FALSE_POSITIVE", justification="accidental bulk"),
    user=USER,
)  # old-bug artifact: case-level first
close_hit("CASE-SUP", "CASE-SUP-E1")
close_hit("CASE-SUP", "CASE-SUP-E2")
case = db.get_screening("CASE-SUP")
res = db.screening_resolution("CASE-SUP")
check("superseded bulk row does not close the case", case["status"] not in db.CLOSED_STATUSES)
check("2 of 4 derived open despite the stale bulk row", res["open_matches"] == 2)
close_hit("CASE-SUP", "CASE-SUP-E3")
close_hit("CASE-SUP", "CASE-SUP-E4")
check("full per-hit coverage then closes it", db.get_screening("CASE-SUP")["status"] == "Cleared")

# Legitimate finish: hit-level closes first, case-level LAST => bulk close valid.
make_case("CASE-FIN", 3)
close_hit("CASE-FIN", "CASE-FIN-E1")
set_disposition(
    "CASE-FIN",
    DispositionIn(disposition="FALSE_POSITIVE", justification="close remaining"),
    user=USER,
)
check("trailing case-level close is a valid bulk adjudication",
      db.get_screening("CASE-FIN")["status"] == "Cleared")

print("\n[8] Migration also repairs the superseded-bulk artifact")
make_case("CASE-LEG2", 3, status="Cleared")
db.add_disposition("CASE-LEG2", None, "FALSE_POSITIVE", "accidental bulk", "QA Analyst")
db.add_disposition("CASE-LEG2", "CASE-LEG2-E1", "FALSE_POSITIVE", "hit close", "QA Analyst")
with db.cursor() as conn:
    db._migrate_premature_closures(conn)
check("Cleared case with superseded bulk row reopened",
      db.get_screening("CASE-LEG2")["status"] == "To Be Reviewed")

print(f"\nRESULT: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
