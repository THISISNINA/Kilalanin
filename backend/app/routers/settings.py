"""
GET  /v1/settings   – current risk-appetite configuration + system status
PATCH /v1/settings  – update thresholds / weights / enabled modules (audited)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import config, db, jobs
from ..ai import ai_available
from ..crypto import encryption_status
from ..deps import require_active, require_admin
from ..ingestion.sources import REGULATOR_DOMAINS, SANCTIONS_SOURCES
from ..matching.engine import MAX_THRESHOLD, MIN_THRESHOLD

router = APIRouter(prefix="/v1/settings", tags=["settings"])


@router.get("")
def get_settings(user: dict = Depends(require_active)):
    s = db.get_settings("default")
    s["system"] = {
        "threshold_range": [MIN_THRESHOLD, MAX_THRESHOLD],
        "ai_narratives": "live" if ai_available() else "offline-fallback",
        "encryption": encryption_status(),
        "entity_counts": db.entity_count(),
        "sanctions_sources": [s.name for s in SANCTIONS_SOURCES],
        "regulator_domains": len(REGULATOR_DOMAINS),
        "recent_deltas": db.recent_deltas(10),
        "news_provider": config.NEWS_PROVIDER,
        "job_store": jobs.backend_kind(),
    }
    return s


class SettingsPatch(BaseModel):
    default_threshold: float | None = None
    category_weights: dict[str, float] | None = None
    level_thresholds: dict[str, int] | None = None
    enabled_modules: list[str] | None = None
    regulatory_scope: list[str] | None = None


@router.patch("")
def update_settings(body: SettingsPatch, user: dict = Depends(require_admin)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if "default_threshold" in patch:
        t = patch["default_threshold"]
        if not (MIN_THRESHOLD <= t <= MAX_THRESHOLD):
            raise HTTPException(
                status_code=422,
                detail=f"default_threshold must be between {MIN_THRESHOLD} and {MAX_THRESHOLD}",
            )
    updated = db.update_settings("default", patch)
    db.append_audit("SETTINGS_CHANGE", user["name"], "settings", "default", patch)
    return updated
