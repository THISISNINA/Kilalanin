"""
Auth endpoints: signup, login, session refresh.

Multi-tenancy: every account belongs to a Company.
  * Sign up WITHOUT a join code  -> creates a new Company; you become its
    master administrator (role=admin, status=active) and receive a shareable
    join code for coworkers.
  * Sign up WITH a valid join code -> you join that Company as an analyst in
    'pending' status until the Company Admin approves you.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field

from .. import config, db, demo
from ..deps import current_user
from ..security import hash_password, issue_token, verify_password, verify_token

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class SignupIn(BaseModel):
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    email: EmailStr
    company: str = Field(min_length=1)          # company name (used when creating)
    company_code: str | None = None             # join code (used when joining)
    password: str = Field(min_length=8)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenOut(BaseModel):
    token: str
    display_name: str
    email: str
    role: str
    status: str
    company_id: str | None = None
    company_name: str | None = None
    company_code: str | None = None             # returned to admins so they can share it
    company_status: str | None = None           # active | suspended (drives the UI lock)
    is_system_admin: bool = False               # platform Super Admin (routes to /system-admin)
    demo: bool = False                          # public-demo session (client keeps it tab-scoped)


class ActivateIn(BaseModel):
    token: str = Field(min_length=8)
    password: str = Field(min_length=8)


def _session(user: dict, company: dict | None) -> TokenOut:
    is_sys = bool(user.get("is_system_admin"))
    token = issue_token(
        user["email"], user["display_name"], user["role"],
        company_id=user.get("company_id"), status=user.get("status", "active"),
        is_system_admin=is_sys,
    )
    # Only surface the shareable join code to the administrator.
    code = company["code"] if (company and user["role"] == "admin") else None
    return TokenOut(
        token=token, display_name=user["display_name"], email=user["email"],
        role=user["role"], status=user.get("status", "active"),
        company_id=user.get("company_id"),
        company_name=(company["name"] if company else user.get("company")),
        company_code=code,
        company_status=(company["status"] if company else None),
        is_system_admin=is_sys,
    )


def _is_demo_login(email: str, password: str) -> bool:
    """True when demo mode is live and these are the advertised credentials.

    The credentials come exclusively from the environment (DEMO_EMAIL /
    DEMO_PASSWORD) — nothing is hardcoded, and with either unset the demo login
    simply does not exist. Constant-time compare on the secret."""
    if not (config.DEMO_MODE and config.DEMO_EMAIL and config.DEMO_PASSWORD):
        return False
    if email.lower().strip() != config.DEMO_EMAIL.lower().strip():
        return False
    return hmac.compare_digest(password.encode(), config.DEMO_PASSWORD.encode())


def _demo_session() -> TokenOut:
    """Provision an isolated in-memory workspace for this visitor and bind the
    token to it. Concurrent logins to the shared demo account each get their
    own workspace — nobody sees or wipes anyone else's work (see demo.py)."""
    sess = demo.create_session()
    token = issue_token(
        sess["email"], sess["display_name"], "admin",
        company_id=sess["company_id"], status="active",
        extra={"demo": sess["sid"]},
    )
    return TokenOut(
        token=token, display_name=sess["display_name"], email=sess["email"],
        role="admin", status="active",
        company_id=sess["company_id"], company_name=sess["company_name"],
        demo=True,
    )


@router.get("/demo")
def demo_info():
    """Public: is this deployment in demo mode, and if so which credentials to
    show on the login page. Values are served from the environment at runtime —
    the repository itself contains no credentials."""
    if not (config.DEMO_MODE and config.DEMO_EMAIL and config.DEMO_PASSWORD):
        return {"demo_mode": False}
    return {
        "demo_mode": True,
        "email": config.DEMO_EMAIL,
        "password": config.DEMO_PASSWORD,
        "screen_limit": config.DEMO_SCREEN_LIMIT,
    }


@router.post("/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn):
    if config.DEMO_MODE:
        raise HTTPException(
            status_code=403,
            detail="Sign-ups are disabled in this public demo. "
                   "Log in with the demo credentials shown on the login page.",
        )
    if db.get_user(body.email):
        raise HTTPException(status_code=409, detail="An account with that email already exists.")
    display_name = f"{body.first_name[0]}. {body.last_name}"

    if body.company_code:
        # --- Join an existing tenant (gatekept) ---
        company = db.get_company_by_code(body.company_code)
        if not company:
            raise HTTPException(status_code=404, detail="Invalid company join code.")
        user = db.create_user(
            email=body.email, display_name=display_name, company=company["name"],
            password_hash=hash_password(body.password),
            role="analyst", company_id=company["id"], status="pending",
        )
        db.append_audit("SIGNUP_PENDING", body.email, "user", body.email,
                        {"company_id": company["id"]})
    else:
        # --- Create a new tenant; first registrant is the administrator ---
        if db.find_company_by_name(body.company):
            raise HTTPException(
                status_code=409,
                detail="A company with that name already exists. Ask your admin for the join code.",
            )
        company = db.create_company(name=body.company, admin_email=body.email)
        user = db.create_user(
            email=body.email, display_name=display_name, company=company["name"],
            password_hash=hash_password(body.password),
            role="admin", company_id=company["id"], status="active",
        )
        db.append_audit("COMPANY_CREATE", body.email, "company", company["id"],
                        {"name": company["name"], "code": company["code"]})

    return _session(user, company)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn):
    # Public demo account: checked BEFORE the users table — the demo identity
    # lives per-session in memory, never as a persistent user row. No audit
    # entry lands in the real ledger; the session's own ledger starts pristine.
    if _is_demo_login(body.email, body.password):
        return _demo_session()
    user = db.get_user(body.email)
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    db.append_audit("LOGIN", body.email, "user", body.email, {})
    company = db.get_company(user["company_id"]) if user.get("company_id") else None
    return _session(user, company)


@router.post("/logout")
def logout(authorization: str | None = Header(default=None)):
    """Destroy server-side session state. For a demo session this discards the
    visitor's entire in-memory workspace, so the next login on this browser —
    or any other — starts from pristine default seeds. For regular accounts
    sessions are stateless tokens, so there is nothing to destroy server-side;
    the client drops its stored token either way."""
    if authorization and authorization.lower().startswith("bearer "):
        payload = verify_token(authorization.split(" ", 1)[1])
        sid = (payload or {}).get("demo")
        if sid:
            demo.close_session(sid)
    return {"success": True}


@router.post("/activate", response_model=TokenOut)
def activate(body: ActivateIn):
    """Complete an invited Company Admin account via the one-time activation token
    the System Admin issued at provisioning time. Sets the password, consumes the
    token, and returns a live session."""
    user = db.get_user_by_activation_token(body.token.strip())
    if not user:
        raise HTTPException(status_code=404, detail="Invalid or already-used activation link.")
    db.set_password(user["email"], hash_password(body.password))
    db.set_activation_token(user["email"], None)  # consume the one-time token
    db.append_audit("ADMIN_ACTIVATED", user["email"], "user", user["email"],
                    {"company_id": user.get("company_id")})
    row = db.get_user(user["email"])
    company = db.get_company(row["company_id"]) if row.get("company_id") else None
    return _session(row, company)


@router.get("/me", response_model=TokenOut)
def me(user: dict = Depends(current_user)):
    """Live session refresh — reflects the DB so a freshly-approved analyst is
    upgraded from 'pending' to 'active' (and gets a new token) without re-login."""
    if user.get("demo_sid"):
        # Reissue WITH the demo claim — a token minted without it would detach
        # this client from its in-memory workspace and hit the real database.
        token = issue_token(
            user["email"], user["name"], user["role"],
            company_id=user["company_id"], status="active",
            extra={"demo": user["demo_sid"]},
        )
        return TokenOut(
            token=token, display_name=user["name"], email=user["email"],
            role=user["role"], status="active",
            company_id=user["company_id"], company_name=demo.DEMO_COMPANY_NAME,
            demo=True,
        )
    row = db.get_user(user["email"])
    if not row:
        raise HTTPException(status_code=401, detail="Account no longer exists.")
    company = db.get_company(row["company_id"]) if row.get("company_id") else None
    return _session(row, company)
