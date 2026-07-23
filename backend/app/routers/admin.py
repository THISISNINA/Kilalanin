"""
Company administration terminal - master administrator only.

  GET  /v1/admin/company              – tenant summary (name, join code, counts)
  GET  /v1/admin/members              – all coworkers in the company
  GET  /v1/admin/pending              – coworkers awaiting approval
  POST /v1/admin/users/{id}/approve   – grant access (pending -> active)
  POST /v1/admin/users/{id}/decline   – deny access  (pending -> declined)

Every action is company-scoped: an admin can only ever see or mutate users that
belong to their own tenant, and each decision is written to the audit ledger.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import db
from ..deps import require_admin

router = APIRouter(prefix="/v1/admin", tags=["admin"])


def _public(u: dict) -> dict:
    return {
        "id": u["id"], "email": u["email"], "display_name": u["display_name"],
        "role": u["role"], "status": u["status"], "created_at": u["created_at"],
    }


def _guard_same_company(user_id: int, admin: dict) -> dict:
    target = db.get_user_by_id(user_id)
    if not target or target["company_id"] != admin["company_id"]:
        raise HTTPException(status_code=404, detail="User not found in your company.")
    if target["email"] == admin["email"]:
        raise HTTPException(status_code=400, detail="You cannot change your own access state.")
    return target


@router.get("/company")
def company(admin: dict = Depends(require_admin)):
    c = db.get_company(admin["company_id"])
    if not c:
        raise HTTPException(status_code=404, detail="Company not found.")
    members = db.list_company_users(admin["company_id"])
    return {
        "id": c["id"], "name": c["name"], "code": c["code"],
        "member_count": sum(1 for m in members if m["status"] == "active"),
        "pending_count": sum(1 for m in members if m["status"] == "pending"),
    }


@router.get("/members")
def members(admin: dict = Depends(require_admin)):
    return {"items": [_public(u) for u in db.list_company_users(admin["company_id"])]}


@router.get("/pending")
def pending(admin: dict = Depends(require_admin)):
    return {"items": [_public(u) for u in db.list_company_users(admin["company_id"], "pending")]}


@router.post("/users/{user_id}/approve")
def approve(user_id: int, admin: dict = Depends(require_admin)):
    target = _guard_same_company(user_id, admin)
    updated = db.set_user_status(user_id, "active")
    db.append_audit("USER_APPROVE", admin["name"], "user", target["email"],
                    {"company_id": admin["company_id"]})
    return {"success": True, "user": _public(updated)}


@router.post("/users/{user_id}/decline")
def decline(user_id: int, admin: dict = Depends(require_admin)):
    target = _guard_same_company(user_id, admin)
    updated = db.set_user_status(user_id, "declined")
    db.append_audit("USER_DECLINE", admin["name"], "user", target["email"],
                    {"company_id": admin["company_id"]})
    return {"success": True, "user": _public(updated)}
