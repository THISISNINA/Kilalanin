"""
GET /v1/audit           – list recent ledger entries (or filter by resource)
GET /v1/audit/verify    – verify the entire hash chain integrity
POST /v1/audit/note     – analyst note (audited action)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import db
from ..audit import verify_chain
from ..deps import require_active, require_tenant_access

router = APIRouter(prefix="/v1/audit", tags=["audit"])


@router.get("")
def list_audit(
    limit: int = Query(100, le=1000),
    resource_id: str | None = None,
    user: dict = Depends(require_active),
):
    return {"items": db.read_audit_for_company(user["company_id"], limit=limit, resource_id=resource_id)}


@router.get("/verify")
def verify(user: dict = Depends(require_active)):
    """Recompute the SHA-256 chain and report the first break (if any).

    Deliberately not tenant-scoped: the hash chain is a single platform-wide sequence (each
    entry's hash covers the previous entry regardless of tenant), so a per-company "verify my
    slice" isn't cryptographically meaningful. The response exposes only {valid, checked,
    broken_at, reason} — no row payloads/PII — so the residual cross-tenant leak is limited to
    the platform's total audit-row count and whether the chain is intact; this endpoint backs a
    live case-detail feature for every tenant user (frontend/screening/screening.js), so it isn't
    restricted to Super Admins."""
    result = verify_chain(db.read_full_chain())
    return result


class NoteIn(BaseModel):
    resource_type: str = "screening"
    resource_id: str
    note: str


@router.post("/note", status_code=201)
def add_note(body: NoteIn, user: dict = Depends(require_active)):
    # Only "screening" (the default, and the only type the frontend sends) can be tenant-verified
    # here; without this, a user from company B could pollute company A's case with a note.
    if body.resource_type == "screening":
        case = db.get_screening(body.resource_id)
        if not case:
            raise HTTPException(status_code=404, detail="Case not found")
        require_tenant_access(user, case.get("company_id"))
    row = db.append_audit(
        action="ANALYST_NOTE", actor=user["name"],
        resource_type=body.resource_type, resource_id=body.resource_id,
        payload={"note": body.note},
    )
    return {"success": True, "seq": row["seq"], "entry_hash": row["entry_hash"]}
