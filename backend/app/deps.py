"""Shared FastAPI dependencies (auth + tenant gatekeeping)."""

from __future__ import annotations

from fastapi import Header, HTTPException

from . import config, db
from .security import verify_token


def is_system_tenant(company_id: str | None) -> bool:
    # The one sanctioned way to ask "is this the global admin scope?" - callers test this instead of NULL.
    return company_id == config.SYSTEM_TENANT_ID


def current_user(authorization: str | None = Header(default=None)) -> dict:
    # Resolves ANY valid session, including not-yet-approved, so the locked "pending" screen can still call /v1/auth/me.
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
        # public-demo session id (None for real accounts); lets /auth/me reissue tokens without detaching the demo workspace
        "demo_sid": payload.get("demo"),
        "demo_unlimited": bool(payload.get("demo_unlimited", False)),
    }


def require_active(authorization: str | None = Header(default=None)) -> dict:
    # Like current_user, but also rejects pending-approval accounts and accounts whose company is suspended.
    user = current_user(authorization)
    if user["status"] != "active":
        raise HTTPException(
            status_code=403,
            detail="Your account is awaiting Company Admin approval.",
        )
    cid = user.get("company_id")
    if not cid:
        # every account carries a tenant post-refactor; a tenant-less token is a forgery or stale leftover - fail closed
        raise HTTPException(
            status_code=401,
            detail="Session is not bound to a tenant. Please sign in again.",
        )
    if is_system_tenant(cid):
        return user
    # served from a cache that a suspend invalidates on write, so the cutoff is immediate without requiring a re-login
    if db.company_status(cid) == "suspended":
        raise HTTPException(
            status_code=403,
            detail="Your company's access has been suspended. Contact the platform administrator.",
        )
    return user


def require_system_admin(authorization: str | None = Header(default=None)) -> dict:
    # requires is_system_admin on the token AND confirmed live against the DB, so a revoked flag can't be replayed
    user = current_user(authorization)
    if not user["is_system_admin"]:
        raise HTTPException(status_code=403, detail="System Administrator access required.")
    row = db.get_user(user["email"])
    if not row or not row.get("is_system_admin"):
        raise HTTPException(status_code=403, detail="System Administrator access required.")
    return user


def require_admin(authorization: str | None = Header(default=None)) -> dict:
    user = require_active(authorization)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required.")
    if not user["company_id"]:
        raise HTTPException(status_code=403, detail="Administrator is not bound to a company.")
    if is_system_tenant(user["company_id"]):
        # the sentinel is not a customer tenant - it has no users, settings, or cases to administer
        raise HTTPException(
            status_code=403,
            detail="The platform tenant has no company administration surface.",
        )
    return user


def require_tenant_access(user: dict, resource_company_id: str | None) -> None:
    # fails closed on a NULL/blank owner (unlike the older `if row_cid and row_cid != user_cid` idiom); 404 not 403 avoids leaking existence
    if not resource_company_id:
        raise HTTPException(status_code=404, detail="Not found")
    if resource_company_id != user.get("company_id"):
        raise HTTPException(status_code=404, detail="Not found")
