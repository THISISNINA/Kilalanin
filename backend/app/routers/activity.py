"""
GET /v1/activity – tenant-scoped live operational feed.

Powers the console's "Latest Activity History" ticker: recent screenings,
dispositions/escalations and access-control decisions across the company,
newest first. Read-only and cheap so the client can poll it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from .. import db
from ..deps import require_active

router = APIRouter(prefix="/v1/activity", tags=["activity"])


@router.get("")
def activity(limit: int = Query(25, le=50), user: dict = Depends(require_active)):
    return {"items": db.recent_activity(user["company_id"], limit=limit)}
