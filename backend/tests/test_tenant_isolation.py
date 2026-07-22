"""
Cross-tenant IDOR regression suite (2026-07-21 route-protection/security audit).

Runs with no third-party dependencies:  python3 backend/tests/test_tenant_isolation.py

Covers the gaps found in that audit and fixed alongside it:
  * workflow.py  GET dispositions / google-dispositions now 404 across tenants
  * monitoring.py list/pause/run are now scoped to the caller's company_id
  * audit.py     POST /note can no longer attach a note to another company's case
  * settings.py  PATCH now requires an admin, not just an active analyst
  * db.py        next_system_id() mints per-company SYSTEM-NNNNNN ids that can't collide
  * db.py        search_screenings() locks CASE_ID/REFERENCE/SUBJECT search to company_id
  * screen.py    system_id is never returned in case JSON — internal id only, not user-facing
"""

import json
import os
import sys
import tempfile

if "KILALA_DB" not in os.environ:
    os.environ["KILALA_DB"] = os.path.join(
        tempfile.mkdtemp(prefix="kilalanin-tenant-isolation-"), "test.db"
    )

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException  # noqa: E402

from app import db, security  # noqa: E402
from app.deps import require_admin  # noqa: E402
from app.routers import audit as audit_router  # noqa: E402
from app.routers import monitoring as monitoring_router  # noqa: E402
from app.routers import screen as screen_router  # noqa: E402
from app.routers import workflow  # noqa: E402
from app.routers.monitoring import ScheduleIn  # noqa: E402
from app.routers.workflow import GoogleDispositionIn  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


def raises_404(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return False
    except HTTPException as e:
        return e.status_code == 404


def seed_screening(case_id, company_id, subject_name, client_case_id=None, inquiry_ref=None):
    """Insert a minimal, hit-free screening via the real db.insert_screening() path (so
    next_system_id() actually runs) and return the stored row."""
    db.insert_screening(
        {
            "id": case_id, "company_id": company_id, "client_case_id": client_case_id,
            "inquiry_ref": inquiry_ref, "batch_id": None, "subject_type": "individual",
            "subject_name": subject_name, "subject_data": "{}",
            "threshold": 0.85, "modules": json.dumps(["SANCTIONS"]),
            "risk_level": "LOW", "risk_score": 0, "hit_count": 0,
            "escalate": 0, "status": "To Be Reviewed", "owner": "Analyst",
        },
        [],
    )
    return db.get_screening(case_id)


db.init_db()

USER_A = {"name": "Analyst A", "email": "a@co-a.test", "role": "analyst", "company_id": "CO-A"}
USER_B = {"name": "Analyst B", "email": "b@co-b.test", "role": "analyst", "company_id": "CO-B"}
USER_A_SYS = {"name": "Analyst A", "email": "a@co-sys-a.test", "role": "analyst", "company_id": "CO-SYS-A"}

with db.cursor() as conn:
    for cid, name in (("CO-A", "Company A"), ("CO-B", "Company B")):
        conn.execute(
            "INSERT OR IGNORE INTO companies (id, name, code, admin_email) VALUES (?,?,?,?)",
            (cid, name, f"{cid}-CODE", f"admin@{cid}.test"),
        )

print("\n[1] workflow.py — dispositions/google-dispositions are tenant-scoped")
db.insert_screening(
    {
        "id": "CASE-TI-001", "company_id": "CO-A", "inquiry_ref": None,
        "batch_id": None, "subject_type": "individual",
        "subject_name": "Cross Tenant Subject", "subject_data": "{}",
        "threshold": 0.85, "modules": json.dumps(["SANCTIONS"]),
        "risk_level": "HIGH", "risk_score": 90, "hit_count": 1,
        "escalate": 1, "status": "Hit", "owner": "Analyst A",
    },
    [
        {
            "screening_id": "CASE-TI-001", "entity_id": "CASE-TI-001-E1",
            "matched_name": "CROSS TENANT SUBJECT", "category": "SANCTIONS",
            "source": "OFAC SDN", "program": None, "listing_ref": None,
            "score": 0.97, "matched_identifiers": "[]",
            "missing_identifiers": "[]", "source_list_tier": 1,
            "source_list_code": "OFAC-SDN", "narrative": None,
        }
    ],
)
check("owner (company A) CAN read dispositions",
      workflow.dispositions("CASE-TI-001", user=USER_A) is not None)
check("other tenant (company B) is 404'd on dispositions",
      raises_404(workflow.dispositions, "CASE-TI-001", user=USER_B))

workflow.set_google_disposition(
    "CASE-TI-001",
    GoogleDispositionIn(disposition="FALSE_POSITIVE", justification="QA check",
                        result_url="https://example.test/x"),
    user=USER_A,
)
check("owner (company A) CAN read google-dispositions",
      workflow.google_dispositions("CASE-TI-001", user=USER_A) is not None)
check("other tenant (company B) is 404'd on google-dispositions",
      raises_404(workflow.google_dispositions, "CASE-TI-001", user=USER_B))

print("\n[2] monitoring.py — schedules are tenant-scoped")
monitoring_router.schedule(
    ScheduleIn(subject_name="Monitored Subject", frequency="daily"), user=USER_A,
)
mon_id = db.list_monitoring(company_id="CO-A")[0]["id"]
check("insert_monitoring stamped the schedule with the owner's company_id",
      db.get_monitoring(mon_id)["company_id"] == "CO-A")
check("company A's list only shows its own schedule",
      any(m["id"] == mon_id for m in monitoring_router.list_schedules(user=USER_A)["items"]))
check("company B's list does NOT include company A's schedule",
      not any(m["id"] == mon_id for m in monitoring_router.list_schedules(user=USER_B)["items"]))
check("company B cannot pause company A's schedule (404)",
      raises_404(monitoring_router.pause, mon_id, active=False, user=USER_B))
check("company B cannot trigger company A's schedule (404)",
      raises_404(monitoring_router.run_now, mon_id, user=USER_B))
check("company A itself can still pause its own schedule",
      monitoring_router.pause(mon_id, active=False, user=USER_A)["success"] is True)

print("\n[3] audit.py — /note cannot be pinned to another tenant's case")
check("owner (company A) CAN attach a note to its own case",
      audit_router.add_note(
          audit_router.NoteIn(resource_id="CASE-TI-001", note="ok"), user=USER_A,
      )["success"] is True)
check("other tenant (company B) is 404'd attaching a note to company A's case",
      raises_404(
          audit_router.add_note,
          audit_router.NoteIn(resource_id="CASE-TI-001", note="pollute"),
          user=USER_B,
      ))

print("\n[4] settings.py — PATCH requires an admin, not just an active analyst")
analyst_token = security.issue_token("analyst@co-a.test", "Analyst A", "analyst", company_id="CO-A")
admin_token = security.issue_token("admin@co-a.test", "Admin A", "admin", company_id="CO-A")
try:
    require_admin(f"Bearer {analyst_token}")
    analyst_rejected = False
except HTTPException as e:
    analyst_rejected = e.status_code == 403
check("a plain analyst is rejected by require_admin (403)", analyst_rejected)
check("a company admin passes require_admin", require_admin(f"Bearer {admin_token}")["role"] == "admin")

print("\n[5] db.py — per-company SYSTEM-NNNNNN ids don't collide across tenants")
with db.cursor() as conn:
    for cid, name in (("CO-SYS-A", "Sys Company A"), ("CO-SYS-B", "Sys Company B")):
        conn.execute(
            "INSERT OR IGNORE INTO companies (id, name, code, admin_email) VALUES (?,?,?,?)",
            (cid, name, f"{cid}-CODE", f"admin@{cid}.test"),
        )

sys_a = seed_screening("CASE-TI-SYSA-1", "CO-SYS-A", "Sys Test Subject A")
sys_b = seed_screening("CASE-TI-SYSB-1", "CO-SYS-B", "Sys Test Subject B")
check("company A's first screening gets SYSTEM-000001", sys_a["system_id"] == "SYSTEM-000001")
check("company B's first screening ALSO gets SYSTEM-000001 (no cross-tenant collision)",
      sys_b["system_id"] == "SYSTEM-000001")
check("the real internal ids stay globally unique despite the shared system_id",
      sys_a["id"] != sys_b["id"])

sys_a2 = seed_screening("CASE-TI-SYSA-2", "CO-SYS-A", "Sys Test Subject A2")
check("company A's second screening advances to SYSTEM-000002 (its own counter, not B's)",
      sys_a2["system_id"] == "SYSTEM-000002")

print("\n[6] db.search_screenings — identical CASE_ID/REFERENCE/SUBJECT never leak across tenants")
seed_screening("CASE-TI-DUPA", "CO-SYS-A", "John Smith", client_case_id="CASE-100", inquiry_ref="REF-2026")
seed_screening("CASE-TI-DUPB", "CO-SYS-B", "John Smith", client_case_id="CASE-100", inquiry_ref="REF-2026")

case_id_hits_a = db.search_screenings(company_id="CO-SYS-A", query="CASE-100")
case_id_hits_b = db.search_screenings(company_id="CO-SYS-B", query="CASE-100")
check("company A's CASE-100 search returns only company A's row",
      len(case_id_hits_a) == 1 and case_id_hits_a[0]["id"] == "CASE-TI-DUPA")
check("company B's CASE-100 search returns only company B's row",
      len(case_id_hits_b) == 1 and case_id_hits_b[0]["id"] == "CASE-TI-DUPB")

ref_hits_a = db.search_screenings(company_id="CO-SYS-A", query="REF-2026")
check("company A's REF-2026 search does not include company B's row",
      all(r["id"] != "CASE-TI-DUPB" for r in ref_hits_a))

subj_hits_a = db.search_screenings(company_id="CO-SYS-A", query="John Smith")
subj_hits_b = db.search_screenings(company_id="CO-SYS-B", query="John Smith")
check("company A's 'John Smith' search returns only company A's row",
      len(subj_hits_a) == 1 and subj_hits_a[0]["id"] == "CASE-TI-DUPA")
check("company B's 'John Smith' search returns only company B's row",
      len(subj_hits_b) == 1 and subj_hits_b[0]["id"] == "CASE-TI-DUPB")

check("search never matches the internal system_id — SYSTEM-000001 returns nothing for either tenant",
      db.search_screenings(company_id="CO-SYS-A", query="SYSTEM-000001") == []
      and db.search_screenings(company_id="CO-SYS-B", query="SYSTEM-000001") == [])

check("search_screenings fails closed (no results) when company_id is empty",
      db.search_screenings(company_id="", query="John Smith") == [])

print("\n[7] system_id is never exposed in API-facing case JSON")
check("get_case strips system_id from the response",
      "system_id" not in screen_router.get_case("CASE-TI-DUPA", user=USER_A_SYS))
list_result = screen_router.list_cases(limit=50, offset=0, q=None, user=USER_A_SYS)
check("list_cases strips system_id from every row",
      all("system_id" not in r for r in list_result["items"]))
search_result = screen_router.list_cases(limit=50, offset=0, q="CASE-100", user=USER_A_SYS)
check("list_cases (search branch) strips system_id from every row",
      all("system_id" not in r for r in search_result["items"]))

print("\n" + "=" * 50)
print(f"  {PASS} passed, {FAIL} failed")
print("=" * 50)
sys.exit(1 if FAIL else 0)
