"""Shared FastAPI dependencies (auth + tenant gatekeeping)."""

from __future__ import annotations

from fastapi import Header, HTTPException

from . import config, db
from .security import verify_token


def is_system_tenant(company_id: str | None) -> bool:
    """True for the reserved platform tenant (config.SYSTEM_TENANT_ID).

    The one sanctioned way to ask "is this the global admin scope?". Tenant
    filters and middleware call this instead of testing for NULL, so platform
    scope is an explicit, greppable decision rather than an absence of data.
    """
    return company_id == config.SYSTEM_TENANT_ID


def current_user(authorization: str | None = Header(default=None)) -> dict:
    """Resolve the analyst identity from the Bearer token. Used as the audit actor.

    Returns identity + tenant claims (company_id, status). This resolves ANY
    valid session — including a not-yet-approved one — so the locked "pending"
    screen can still call /v1/auth/me. Endpoints that mutate or expose tenant
    data must additionally depend on `require_active`.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1]
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return {
        "email": payload["sub"],
        "name": payload.get("name", payload["sub"]),
        "role": payload.get("role", "analyst"),
        "company_id": payload.get("cid"),
        "status": payload.get("status", "active"),
        "is_system_admin": bool(payload.get("sys", False)),
        # Public-demo session id (None for real accounts). Carried so /auth/me
        # can reissue tokens without detaching them from the demo workspace.
        "demo_sid": payload.get("demo"),
    }


def require_active(authorization: str | None = Header(default=None)) -> dict:
    """Like current_user, but rejects accounts still awaiting admin approval AND
    users whose entire company has been suspended by a System Admin."""
    user = current_user(authorization)
    if user["status"] != "active":
        raise HTTPException(
            status_code=403,
            detail="Your account is awaiting Company Admin approval.",
        )
    cid = user.get("company_id")
    if not cid:
        # Post-refactor, every account carries a tenant (Super Admins carry the
        # sentinel). A tenant-less token is a pre-refactor leftover or a forgery;
        # either way there is no scope to authorise it against. Fail closed.
        raise HTTPException(
            status_code=401,
            detail="Session is not bound to a tenant. Please sign in again.",
        )
    # The platform tenant is never suspendable, so skip the lookup entirely.
    if is_system_tenant(cid):
        return user
    # Platform-level suspension: block every user of a suspended tenant. Served
    # from a short-lived cache that a suspend invalidates on write, so the cutoff
    # is still immediate for existing sessions (no re-login needed).
    if db.company_status(cid) == "suspended":
        raise HTTPException(
            status_code=403,
            detail="Your company's access has been suspended. Contact the platform administrator.",
        )
    return user


def require_system_admin(authorization: str | None = Header(default=None)) -> dict:
    """Strict gate for platform Super Admin endpoints.

    A Company Admin or Company User can NEVER pass this check — it requires the
    global `is_system_admin` flag carried on the token AND confirmed live against
    the database (so a revoked flag can't be replayed with an old token).
    """
    user = current_user(authorization)
    if not user["is_system_admin"]:
        raise HTTPException(status_code=403, detail="System Administrator access required.")
    row = db.get_user(user["email"])
    if not row or not row.get("is_system_admin"):
        raise HTTPException(status_code=403, detail="System Administrator access required.")
    return user


def require_admin(authorization: str | None = Header(default=None)) -> dict:
    """Admin-only endpoints (the master administrator of a company)."""
    user = require_active(authorization)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required.")
    if not user["company_id"]:
        raise HTTPException(status_code=403, detail="Administrator is not bound to a company.")
    if is_system_tenant(user["company_id"]):
        # The sentinel is not a customer tenant: it has no users to manage, no
        # settings and no cases. Company-admin routes scoped to it are meaningless.
        raise HTTPException(
            status_code=403,
            detail="The platform tenant has no company administration surface.",
        )
    return user


def require_tenant_access(user: dict, resource_company_id: str | None) -> None:
    """Authorise `user` to touch a row owned by `resource_company_id`.

    Fails closed on a NULL/blank owner. A row without a tenant is unattributable,
    and the safe reading of "no owner" is "nobody", not "everybody" — the older
    `if row_cid and row_cid != user_cid` idiom made exactly the opposite call and
    left legacy NULL-tenant rows readable by every tenant.

    Raises 404 (not 403) so a probe cannot use the status code to confirm that a
    case id exists in another tenant.
    """
    if not resource_company_id:
        raise HTTPException(status_code=404, detail="Not found")
    if resource_company_id != user.get("company_id"):
        raise HTTPException(status_code=404, detail="Not found")
