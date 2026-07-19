"""
Adverse-media as a true background job (submit → poll).

  POST /v1/media           – submit a live media screen; returns a task_id (202)
  GET  /v1/media/{job_id}  – poll job status; returns the classified result when done

The live news fetch + AI classification runs on the bounded worker pool, so the
request path never blocks and a burst can't spawn unbounded workers. Every
completed screen is written to the tamper-evident audit ledger from inside the
job.

GET /api/v1/tasks/{task_id} is the canonical poll surface for all async work;
the poll route here is retained for existing clients and delegates to the same
tenant-scoped store.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import db, jobs
from ..deps import require_active
from ..media import screen_media

router = APIRouter(prefix="/v1/media", tags=["adverse-media"])


class MediaIn(BaseModel):
    name: str = Field(min_length=1)
    case_id: str | None = None
    limit: int = Field(default=8, ge=1, le=20)


def _run_media(report, name: str, case_id: str | None, limit: int, actor: str) -> dict:
    """Background worker: fetch (with progress) + classify, then audit."""
    result = screen_media(name, limit=limit, report=report)
    db.append_audit(
        action="MEDIA_SCREEN", actor=actor, resource_type="media",
        resource_id=case_id or name,
        payload={"query": name, "count": result["count"],
                 "overall_risk": result["overall_risk"],
                 "provider": result.get("provider", {}).get("key")},
    )
    return result


@router.post("", status_code=202)
def submit_media(body: MediaIn, user: dict = Depends(require_active)):
    try:
        job_id = jobs.submit(
            _run_media, body.name, body.case_id, body.limit, user["name"],
            company_id=user["company_id"], actor=user["name"], kind="media_screen",
        )
    except jobs.QueueFull as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content={
        "task_id": job_id, "job_id": job_id, "status": "queued"})


@router.get("/{job_id}")
def poll_media(job_id: str, user: dict = Depends(require_active)):
    # Tenant-scoped: a media dossier holds screening data, so one tenant must
    # never be able to poll another's job_id and read the result payload.
    job = jobs.get_for_tenant(job_id, user["company_id"])
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired")
    # `detail` carries the live stage (e.g. which provider is being queried).
    resp = {"job_id": job_id, "task_id": job_id, "status": job["status"],
            "detail": job.get("detail"), "percent": job.get("percent", 0)}
    if job["status"] == jobs.DONE:
        resp.update(job["result"] or {})
    elif job["status"] == jobs.ERROR:
        resp["error"] = job["error"]
    return resp
