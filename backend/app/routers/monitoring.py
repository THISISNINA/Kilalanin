"""
POST /v1/monitoring/schedule   – schedule daily/weekly/monthly re-screening
GET  /v1/monitoring            – list schedules
POST /v1/monitoring/{id}/pause – pause / resume
POST /v1/monitoring/{id}/run   – trigger an immediate re-screen
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..crypto import encrypt_field
from ..deps import require_active, require_tenant_access
from ..ingestion.scheduler import next_run_time
from ..services import rescreen_monitoring

router = APIRouter(prefix="/v1/monitoring", tags=["monitoring"])


def _tenant_monitoring(mon_id: str, user: dict) -> dict:
    """Fetch a monitoring schedule, enforcing tenant isolation (404 if not in the user's company)."""
    mon = db.get_monitoring(mon_id)
    if not mon:
        raise HTTPException(status_code=404, detail="Monitoring schedule not found")
    require_tenant_access(user, mon.get("company_id"))
    return mon


class ScheduleIn(BaseModel):
    case_id: str | None = None
    subject_name: str
    frequency: str = Field(pattern="^(daily|weekly|monthly)$")
    threshold: float = 0.80
    # Optional subject identifiers for standalone monitoring (not tied to a case)
    date_of_birth: str | None = None
    nationality: str | None = None
    passport_no: str | None = None
    aliases: list[str] = Field(default_factory=list)
    entity: bool = False


@router.post("/schedule", status_code=201)
def schedule(body: ScheduleIn, user: dict = Depends(require_active)):
    subject_data = {
        "full_name": body.subject_name,
        "entity": body.entity,
        "date_of_birth": encrypt_field(body.date_of_birth),
        "nationality": body.nationality,
        "passport_no": encrypt_field(body.passport_no),
        "aliases": body.aliases,
    }
    mon_id = db.next_monitoring_id()
    db.insert_monitoring({
        "id": mon_id,
        "company_id": user["company_id"],
        "screening_id": body.case_id,
        "subject_name": body.subject_name,
        "subject_data": json.dumps(subject_data),
        "frequency": body.frequency,
        "threshold": body.threshold,
        "active": 1,
        "owner": user["name"],
        "next_run_at": next_run_time(body.frequency),
    })
    db.append_audit(
        "MONITOR_SCHEDULE", user["name"], "monitoring", mon_id,
        {"subject_name": body.subject_name, "frequency": body.frequency},
    )
    return {"success": True, "monitoring_id": mon_id, "frequency": body.frequency}


@router.get("")
def list_schedules(user: dict = Depends(require_active)):
    return {"items": db.list_monitoring(company_id=user["company_id"])}


@router.post("/{mon_id}/pause")
def pause(mon_id: str, active: bool = False, user: dict = Depends(require_active)):
    _tenant_monitoring(mon_id, user)
    db.set_monitoring_active(mon_id, active)
    db.append_audit("MONITOR_TOGGLE", user["name"], "monitoring", mon_id, {"active": active})
    return {"success": True, "monitoring_id": mon_id, "active": active}


@router.post("/{mon_id}/run")
def run_now(mon_id: str, user: dict = Depends(require_active)):
    mon = _tenant_monitoring(mon_id, user)
    result = rescreen_monitoring(mon)
    return {"success": True, "monitoring_id": mon_id, "case_id": result["case_id"],
            "risk_level": result["risk_level"]}
