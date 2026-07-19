"""
GET /api/v1/tasks/{task_id} – poll a background task.

The single status surface for every async job the platform runs (AI dossier
compilation, batch screening). Clients submit work, get a 202 + task_id, then
poll here until `status` is terminal.

Tenant isolation: a task's payload carries screening results, so polling is
scoped to the submitting company. Another tenant's task_id is indistinguishable
from a nonexistent one (404 either way) — the status code can't be used to probe
which task ids are real.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import jobs
from ..deps import require_active

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

# Poll cadence hint for clients, so the interval lives with the server that
# knows its own load rather than being hardcoded in the UI. While a task is
# streaming LLM tokens (`partial` present), the hint tightens so the dossier
# text reads as live typing instead of 1.2s slabs.
_POLL_HINT_MS = 1200
_POLL_HINT_STREAMING_MS = 350


@router.get("/{task_id}")
def get_task(task_id: str, user: dict = Depends(require_active)):
    """Status, progress and (when finished) the result of a background task."""
    job = jobs.get_for_tenant(task_id, user["company_id"])
    if not job:
        raise HTTPException(status_code=404, detail="Task not found or expired.")

    streaming = job["status"] == jobs.RUNNING and "partial" in job
    resp = {
        "task_id": task_id,
        "status": job["status"],          # queued | running | done | error
        "detail": job.get("detail"),      # human-readable stage for the HUD
        "percent": job.get("percent", 0),
        "kind": job.get("kind"),
        "poll_after_ms": _POLL_HINT_STREAMING_MS if streaming else _POLL_HINT_MS,
    }
    if "partial" in job:
        # Token stream of the dossier currently being drafted by the local LLM.
        resp["partial"] = job["partial"]
    if job["status"] == jobs.DONE:
        resp["result"] = job.get("result")
    elif job["status"] == jobs.ERROR:
        resp["error"] = job.get("error")
    return resp
