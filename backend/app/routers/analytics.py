"""
GET /v1/analytics?period=day|month|year|all – compliance management metrics.

Feeds the frontend Management Dashboard KPI cards. Period drives a created_at
lower bound; disposition-driven KPIs (false positives closed, escalations) come
straight from the analyst workflow tables, so status changes made in the case
workspace are reflected here immediately.

Tenant-scoped (any active company user via `require_active`) - carries no
ingestion/system-health data. That's platform-internal architecture info, not
a client's own screening metrics, so it's restricted to the System Admin
surface (`GET /api/v1/system/metrics`, `require_system_admin`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query

from .. import db
from ..deps import require_active

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])

_WINDOWS = {"day": timedelta(days=1), "month": timedelta(days=30), "year": timedelta(days=365)}


def _since(period: str) -> str | None:
    if period == "all":
        return None
    delta = _WINDOWS.get(period, _WINDOWS["month"])
    # SQLite datetime('now') stores UTC 'YYYY-MM-DD HH:MM:SS'.
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%d %H:%M:%S")


@router.get("")
def get_analytics(
    period: str = Query("all", pattern="^(day|month|year|all)$"),
    user: dict = Depends(require_active),
):
    metrics = db.analytics(_since(period), company_id=user["company_id"])
    return {
        "period": period,
        "metrics": metrics,
    }
