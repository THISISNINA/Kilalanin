"""
POST /v1/screen        – run a screening (individual or entity)
GET  /v1/screen/{id}   – fetch a stored case
GET  /v1/screen        – list cases (dashboard case manager)
POST /v1/screen/{id}/status – analyst status change (audited)
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import config, db, jobs, ratelimit
from ..deps import require_active, require_tenant_access
from ..matching import Subject
from ..matching.risk import recommendation_for
from ..services import run_screening

router = APIRouter(prefix="/v1/screen", tags=["screening"])


def _throttle_screen(user: dict) -> None:
    # Keyed per-account (not per-IP): a valid session must not be able to spam screenings
    # to exhaust the AI engine's quota or hammer the matching pool, same rationale as the
    # login throttle in auth.py.
    try:
        ratelimit.check("screen:acct", user["email"],
                        config.SCREEN_RATE_LIMIT_PER_ACCOUNT, config.SCREEN_RATE_LIMIT_WINDOW)
    except ratelimit.RateLimitExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc),
                            headers={"Retry-After": str(exc.retry_after)}) from exc


class DateOfBirth(BaseModel):
    day: str | None = None
    month: str | None = None
    year: str | None = None

    def iso(self) -> str | None:
        if self.year and self.month and self.day:
            return f"{self.year}-{int(self.month):02d}-{int(self.day):02d}"
        return None


class ScreenIn(BaseModel):
    # Matches the individual screening form payload; entity form maps too.
    client_case_id: str | None = None       # analyst-entered custom Case ID
    inquiry_ref: str | None = None           # analyst-entered Reference / Report ID
    batch_id: str | None = None
    subject_type: str = Field(default="individual")  # individual | entity
    title: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None       # entity name or precomposed name
    father_name: str | None = None
    mother_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    nationality: str | None = None
    country_residence: str | None = None
    passport_no: str | None = None
    national_id: str | None = None
    registry_code: str | None = None            # corporate registry / tax ID
    country_registration: str | None = None      # corporate country of registration
    strip_noise: bool | None = None              # corporate low-value-word filter toggle
    date_of_birth: DateOfBirth | None = None
    birth_country: str | None = None
    watchlist_sources: list[str] = Field(default_factory=list)
    # Match Mode toggle from the UI: "exact" (strict) or "fuzzy" (spelling/transliteration tolerant); supersedes the legacy numeric threshold.
    match_mode: str = Field(default="fuzzy", pattern="^(exact|fuzzy)$")
    match_threshold: float | None = None  # legacy; ignored when match_mode is set

    def to_subject(self) -> Subject:
        if self.full_name:
            name = self.full_name
        else:
            name = " ".join(p for p in [self.first_name, self.last_name] if p).strip()
        if not name:
            raise HTTPException(status_code=422, detail="A subject name is required.")
        return Subject(
            full_name=name,
            entity=self.subject_type == "entity",
            date_of_birth=self.date_of_birth.iso() if self.date_of_birth else None,
            nationality=self.nationality or self.country_registration,
            country_residence=self.country_residence,
            passport_no=self.passport_no,
            national_id=self.national_id or self.registry_code,
            registry_code=self.registry_code,
            aliases=self.aliases,
            strip_noise=self.strip_noise,
        )

    def modules(self) -> list[str]:
        # UI "watchlist sources" tags map to module keys; empty => all enabled.
        mapping = {
            "sanctions": "SANCTIONS", "pep": "PEP", "criminal": "CRIMINAL",
            "adverse": "ADVERSE_MEDIA", "adverse_media": "ADVERSE_MEDIA",
            "regulatory": "REGULATORY", "watchlist": "REGULATORY",
        }
        picked = [mapping[s.lower()] for s in self.watchlist_sources if s.lower() in mapping]
        return picked or config.MODULES


@router.post("")
def create_screening(body: ScreenIn, user: dict = Depends(require_active)):
    """Run a screening synchronously, holding the request open for the whole run (including local-LLM narration); interactive clients should prefer /v1/screen/async."""
    _throttle_screen(user)
    subject = body.to_subject()
    result = run_screening(
        subject=subject,
        match_mode=body.match_mode,
        modules=body.modules(),
        owner=user["name"],
        company_id=user["company_id"],
        client_case_id=body.client_case_id,
        inquiry_ref=body.inquiry_ref,
        batch_id=body.batch_id,
    )
    return {"success": True, **result}


def _run_screen_task(report, body: ScreenIn, user: dict) -> dict:
    """Worker: the same screening, reporting genuine stages as it goes."""
    result = run_screening(
        subject=body.to_subject(),
        match_mode=body.match_mode,
        modules=body.modules(),
        owner=user["name"],
        company_id=user["company_id"],
        client_case_id=body.client_case_id,
        inquiry_ref=body.inquiry_ref,
        batch_id=body.batch_id,
        report=report,
    )
    return {"success": True, **result}


@router.post("/async", status_code=202)
def create_screening_async(body: ScreenIn, user: dict = Depends(require_active)):
    """Queue a screening on the bounded worker pool; return 202 + task_id immediately. Poll GET /api/v1/tasks/{task_id} for live progress."""
    _throttle_screen(user)
    body.to_subject()  # validate now so a bad payload 422s here, not inside the task
    try:
        task_id = jobs.submit(
            _run_screen_task, body, user,
            company_id=user["company_id"], actor=user["name"], kind="screen",
        )
    except jobs.QueueFull as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content={"task_id": task_id, "status": "queued"})


@router.get("/{case_id}")
def get_case(case_id: str, user: dict = Depends(require_active)):
    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    # Tenant isolation: never expose another company's case (or an unowned one).
    require_tenant_access(user, case.get("company_id"))
    for m in case["matches"]:
        m["matched_identifiers"] = json.loads(m.get("matched_identifiers") or "[]")
        m["missing_identifiers"] = json.loads(m.get("missing_identifiers") or "[]")
    case["modules"] = json.loads(case["modules"])
    case["dispositions"] = db.list_dispositions(case_id)
    case["recommendation"] = recommendation_for(case.get("risk_level") or "CLEAR",
                                                bool(case.get("escalate")))
    case.pop("subject_data", None)  # do not expose the encrypted PII snapshot
    case.pop("system_id", None)  # internal id — never surfaced to the UI
    return case


@router.get("")
def list_cases(
    limit: int = Query(50, le=200), offset: int = 0, q: str | None = None,
    user: dict = Depends(require_active),
):
    # q searches manual CASE ID, REFERENCE and SUBJECT in one pass — always locked to the
    # caller's own tenant (see db.search_screenings) so a shared query string across two
    # companies can never surface the other company's rows.
    if q:
        rows = db.search_screenings(
            company_id=user["company_id"], query=q, limit=limit, offset=offset
        )
    else:
        rows = db.list_screenings(limit=limit, offset=offset, company_id=user["company_id"])
    for r in rows:
        r.pop("subject_data", None)
        r.pop("system_id", None)  # internal id — never surfaced to the UI
    return {"items": rows, "count": len(rows)}


class StatusIn(BaseModel):
    status: str
    note: str | None = None


@router.post("/{case_id}/status")
def change_status(case_id: str, body: StatusIn, user: dict = Depends(require_active)):
    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    # §4: a closed status is rejected — never silently corrected — while any hit remains unadjudicated.
    if body.status in db.CLOSED_STATUSES and (case.get("hit_count") or 0) > 0:
        resolution = db.screening_resolution(case_id)
        if resolution["open_matches"] > 0:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot set status '{body.status}': {resolution['open_matches']} of "
                    f"{resolution['total_matches']} hits are still unadjudicated. "
                    "Close every hit (or apply a case-level disposition) first."
                ),
            )
    db.update_screening_status(case_id, body.status)
    db.append_audit(
        action="STATUS_CHANGE", actor=user["name"], resource_type="screening",
        resource_id=case_id, payload={"status": body.status, "note": body.note},
    )
    return {"success": True, "case_id": case_id, "status": body.status}
