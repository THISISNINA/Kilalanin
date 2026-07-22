"""
Public demo mode verification: shared login, isolated per-visitor workspaces.

Runs with no third-party dependencies:  python3 backend/tests/test_demo_mode.py

Covers the four contract points:
  1. Sign-ups are disabled (403) while demo mode is on.
  2. Concurrent sessions are fully isolated — two visitors on the SAME demo
     account never see each other's cases, settings, audit ledger, or quota.
  3. The per-session screening quota (3) is enforced on every persisting path.
  4. Logout destroys only that visitor's workspace, the persistent database
     stays pristine, and the next login starts from default seeds.
"""

import os
import sys
import tempfile

if "KILALA_DB" not in os.environ:
    os.environ["KILALA_DB"] = os.path.join(
        tempfile.mkdtemp(prefix="kilalanin-demo-"), "test.db"
    )

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException  # noqa: E402

from app import config, db, demo  # noqa: E402

# Demo mode ON, credentials from the (test) environment — before touching routes.
config.DEMO_MODE = True
config.DEMO_EMAIL = "demo@kilalanin.io"
config.DEMO_PASSWORD = "test-demo-secret"
config.DEMO_SCREEN_LIMIT = 3

from app.routers.auth import LoginIn, SignupIn, demo_info, login, logout, signup  # noqa: E402
from app.routers.batch import _reject_over_demo_quota  # noqa: E402
from app.routers.screen import ScreenIn, create_screening, list_cases  # noqa: E402
from app.security import verify_token  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


db.init_db()
# a watchlist record in the REAL database, visible through every session's attached read path
db.upsert_entity(
    {
        "id": "TEST-SDN-1", "category": "SANCTIONS", "entity_type": "individual",
        "source": "OFAC SDN", "primary_name": "Testy Sanctionson", "program": "SDNTK",
        "listing_ref": None, "date_of_birth": None, "nationality": "PH",
        "passport_no": None, "national_id": None, "remarks": None,
        "record_hash": None, "source_updated_at": None,
        "source_list_tier": 1, "source_list_code": "OFAC-SDN",
    },
    [{"name": "Testy Sanctionson", "name_type": "primary", "normalized": "testy sanctionson"}],
)


def demo_login():
    res = login(LoginIn(email=config.DEMO_EMAIL, password=config.DEMO_PASSWORD))
    sid = verify_token(res.token)["demo"]
    user = {"name": res.display_name, "email": res.email,
            "company_id": res.company_id, "role": res.role, "status": "active"}
    return sid, user, res


def in_session(sid, fn, *args, **kwargs):
    """Run fn as the middleware would: with the session ContextVar bound."""
    token = demo.set_current(sid)
    try:
        return fn(*args, **kwargs)
    finally:
        demo.reset_current(token)


def screen_once(sid, user, name="Testy Sanctionson"):
    body = ScreenIn(subject_type="individual", full_name=name, match_mode="fuzzy")
    return in_session(sid, create_screening, body, user)


print("\n[1] Signup disabled + credentials endpoint")
try:
    signup(SignupIn(first_name="A", last_name="B", email="x@y.com",
                    company="Acme", password="longenough1!"))
    check("signup blocked in demo mode", False)
except HTTPException as e:
    check("signup blocked in demo mode (403)", e.status_code == 403)
info = demo_info()
check("demo endpoint advertises env credentials",
      info["demo_mode"] and info["email"] == config.DEMO_EMAIL
      and info["password"] == config.DEMO_PASSWORD and info["screen_limit"] == 3)
try:
    login(LoginIn(email=config.DEMO_EMAIL, password="wrong-password"))
    check("wrong demo password rejected", False)
except HTTPException as e:
    check("wrong demo password rejected (401)", e.status_code == 401)

print("\n[2] Concurrent-session isolation")
sid_a, user_a, res_a = demo_login()
sid_b, user_b, res_b = demo_login()
check("each login gets its own session id", sid_a != sid_b)
check("each login gets its own tenant", res_a.company_id != res_b.company_id)
check("token is flagged as demo", res_a.demo is True)

ra = screen_once(sid_a, user_a)
check("visitor A can screen and gets hits", ra["hit_count"] >= 1)
cases_a = in_session(sid_a, list_cases, limit=50, offset=0, user=user_a)
cases_b = in_session(sid_b, list_cases, limit=50, offset=0, user=user_b)
check("A sees own case", cases_a["count"] == 1)
check("B sees NOTHING of A's work", cases_b["count"] == 0)

sa = in_session(sid_a, db.get_settings, "default")
in_session(sid_a, db.update_settings, "default", {"default_threshold": 0.9})
sb = in_session(sid_b, db.get_settings, "default")
check("A's settings change never reaches B",
      sb["default_threshold"] == sa["default_threshold"] != 0.9)
check("audit ledgers are separate",
      len(in_session(sid_a, db.read_audit, 100)) > 0
      and len(in_session(sid_b, db.read_audit, 100)) == 0)

print("\n[3] Per-session screening quota")
screen_once(sid_a, user_a, "Second Subject")
screen_once(sid_a, user_a, "Third Subject")
try:
    screen_once(sid_a, user_a, "Fourth Subject")
    check("4th screening blocked", False)
except demo.DemoQuotaExceeded:
    check("4th screening blocked (quota)", True)
check("B's quota untouched by A", in_session(sid_b, demo.remaining_screens) == 3)
try:
    in_session(sid_b, _reject_over_demo_quota, 4)
    check("batch beyond quota rejected up front", False)
except HTTPException as e:
    check("batch beyond quota rejected up front (403)", e.status_code == 403)
check("batch within quota accepted", in_session(sid_b, _reject_over_demo_quota, 3) is None)

print("\n[4] Logout wipe + pristine reset + no DB pollution")
with db.cursor() as conn:
    real_rows = conn.execute(
        "SELECT COUNT(*) FROM screenings WHERE company_id LIKE 'DEMO-%'"
    ).fetchone()[0]
check("real database holds ZERO demo screenings", real_rows == 0)
with db.cursor() as conn:
    real_users = conn.execute(
        "SELECT COUNT(*) FROM users WHERE email=?", (config.DEMO_EMAIL,)
    ).fetchone()[0]
check("real database holds no demo user row", real_users == 0)

logout(authorization=f"Bearer {res_a.token}")
check("A's session destroyed on logout", not demo.session_exists(sid_a))
check("B unaffected by A's logout", demo.session_exists(sid_b))
try:
    in_session(sid_a, list_cases, limit=50, offset=0, user=user_a)
    check("dead session rejected", False)
except demo.DemoSessionGone:
    check("dead session rejected (→ 401 via handler)", True)

sid_c, user_c, _ = demo_login()
cases_c = in_session(sid_c, list_cases, limit=50, offset=0, user=user_c)
sc = in_session(sid_c, db.get_settings, "default")
check("next login starts pristine (no cases)", cases_c["count"] == 0)
check("next login starts pristine (default settings)",
      sc["default_threshold"] == config.DEFAULT_SETTINGS["default_threshold"])
check("fresh quota for the new session", in_session(sid_c, demo.remaining_screens) == 3)

demo.close_session(sid_b)
demo.close_session(sid_c)

print("\n[5] Hidden unlimited demo identity")
config.DEMO_UNLIMITED_EMAIL = "unlimited@kilalanin.io"
config.DEMO_UNLIMITED_PASSWORD = "test-unlimited-secret"

res_u = login(LoginIn(email=config.DEMO_UNLIMITED_EMAIL, password=config.DEMO_UNLIMITED_PASSWORD))
sid_u = verify_token(res_u.token)["demo"]
user_u = {"name": res_u.display_name, "email": res_u.email,
          "company_id": res_u.company_id, "role": res_u.role, "status": "active"}
check("unlimited login still returns a demo-flagged session", res_u.demo is True)
check("unlimited login is flagged demo_unlimited", res_u.demo_unlimited is True)

info = demo_info()
check("GET /v1/auth/demo advertises only the standard account",
      info["email"] == config.DEMO_EMAIL and info["email"] != config.DEMO_UNLIMITED_EMAIL)
check("GET /v1/auth/demo response carries no unlimited-related key",
      not any("unlimited" in k for k in info))

# The whole point: run well past the standard 3-screening cap with zero quota errors.
# Same subject on every call (re-screening is a legitimate, common action) — an appended
# per-call suffix would just dilute the fuzzy-match score against the seeded entity.
N = config.DEMO_SCREEN_LIMIT * 2
for i in range(N):
    r = screen_once(sid_u, user_u)
    check(f"unlimited screening {i + 1}/{N} succeeded", r["hit_count"] >= 1)
check("remaining_screens() reports no cap for the unlimited session",
      in_session(sid_u, demo.remaining_screens) is None)
check("batch pre-check never rejects the unlimited session",
      in_session(sid_u, _reject_over_demo_quota, 999) is None)

# A fresh STANDARD session is still capped at 3 — the hidden identity doesn't weaken it.
# Built directly via create_session (fresh IP) rather than demo_login(), since sections
# 2-4 already spent the shared "unknown" test-harness IP's per-IP session budget.
sess_d = demo.create_session("203.0.113.11", unlimited=False)
sid_d = sess_d["sid"]
check("standard session is still capped at the configured limit",
      in_session(sid_d, demo.remaining_screens) == config.DEMO_SCREEN_LIMIT)

# create_session(unlimited=True) also skips the per-IP workspace-creation limiter that
# protects the standard account — called directly (not through the rate-limited HTTP
# login endpoint) so this isolates that one mechanism. Never touching _IP_SESSIONS means
# it neither trips NOR consumes that budget, so it's checked against its own IP.
extra = [demo.create_session("203.0.113.9", unlimited=True)
         for _ in range(config.DEMO_IP_SESSION_LIMIT + 2)]
check("unlimited create_session bypasses the per-IP workspace limiter",
      len(extra) == config.DEMO_IP_SESSION_LIMIT + 2)

# The limiter still protects the STANDARD account, from a separate IP so the count above
# (which the unlimited path never recorded against) can't mask a regression here.
std_ip = "203.0.113.10"
std_sessions = [demo.create_session(std_ip, unlimited=False)
                for _ in range(config.DEMO_IP_SESSION_LIMIT)]
try:
    demo.create_session(std_ip, unlimited=False)
    check("standard sessions are still capped per-IP", False)
except demo.DemoQuotaExceeded:
    check("standard sessions are still capped per-IP", True)

demo.close_session(sid_u)
demo.close_session(sid_d)
for s in extra:
    demo.close_session(s["sid"])
for s in std_sessions:
    demo.close_session(s["sid"])

print(f"\n{'='*50}\n  {PASS} passed, {FAIL} failed\n{'='*50}")
sys.exit(1 if FAIL else 0)
