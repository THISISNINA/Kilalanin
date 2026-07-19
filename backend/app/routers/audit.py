"""
GET /v1/audit           – list recent ledger entries (or filter by resource)
GET /v1/audit/verify    – verify the entire hash chain integrity
POST /v1/audit/note     – analyst note (audited action)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from .. import db
from ..audit import verify_chain
from ..deps import require_active

router = APIRouter(prefix="/v1/audit", tags=["audit"])


@router.get("")
def list_audit(
    limit: int = Query(100, le=1000),
    resource_id: str | None = None,
    user: dict = Depends(require_active),
):
    # Tenant-scoped: only entries touching this company's cases/users are returned.
    return {"items": db.read_audit_for_company(user["company_id"], limit=limit, resource_id=resource_id)}


@router.get("/verify")
def verify(user: dict = Depends(require_active)):
    """Recompute the SHA-256 chain and report the first break (if any)."""
    result = verify_chain(db.read_full_chain())
    return result


class NoteIn(BaseModel):
    resource_type: str = "screening"
    resource_id: str
    note: str


@router.post("/note", status_code=201)
def add_note(body: NoteIn, user: dict = Depends(require_active)):
    row = db.append_audit(
        action="ANALYST_NOTE", actor=user["name"],
        resource_type=body.resource_type, resource_id=body.resource_id,
        payload={"note": body.note},
    )
    return {"success": True, "seq": row["seq"], "entry_hash": row["entry_hash"]}
