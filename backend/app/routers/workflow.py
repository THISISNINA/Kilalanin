"""
Analyst workflow: alert disposition, escalation, and "Good Guy" whitelisting.

  POST /v1/cases/{id}/disposition   – mark False Positive / Potential / True Match,
                                       with a mandatory compliance justification.
  POST /v1/cases/{id}/escalate      – route to a compliance officer.
  GET  /v1/cases/{id}/dispositions  – disposition history for a case.
  POST /v1/whitelist                – permanently suppress future alerts (good guy).
  GET  /v1/whitelist                – list whitelist entries.
  DELETE /v1/whitelist/{id}         – remove a whitelist entry.

Every action is written to the tamper-evident audit ledger.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..deps import require_active, require_tenant_access
from ..services import wl_subject_key

router = APIRouter(tags=["workflow"])


def _tenant_case(case_id: str, user: dict) -> dict:
    """Fetch a case, enforcing tenant isolation (404 if not in the user's company)."""
    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    return case


def _require_hits(case: dict) -> None:
    """A case with zero matches is Clear — it cannot be dispositioned or escalated.
    This is the guard that prevents no-hit cases from being flagged 'Escalated'."""
    if (case.get("hit_count") or 0) == 0:
        raise HTTPException(
            status_code=409,
            detail="This case returned no matches and is Clear. There is nothing to disposition or escalate.",
        )

# Status shown on the dashboard for each disposition.
_STATUS_MAP = {
    "FALSE_POSITIVE": "Cleared",
    "POTENTIAL_MATCH": "To Be Reviewed",
    "TRUE_MATCH": "Blocked",
    "ESCALATED": "Escalated",
}


class DispositionIn(BaseModel):
    disposition: str = Field(pattern="^(FALSE_POSITIVE|POTENTIAL_MATCH|TRUE_MATCH)$")
    justification: str = Field(min_length=3)
    match_entity_id: str | None = None
    # Convenience: whitelist the (subject, entity) at the same time as a FP.
    whitelist: bool = False


@router.post("/v1/cases/{case_id}/disposition", status_code=201)
def set_disposition(case_id: str, body: DispositionIn, user: dict = Depends(require_active)):
    case = _tenant_case(case_id, user)
    _require_hits(case)

    row = db.add_disposition(
        screening_id=case_id, match_entity_id=body.match_entity_id,
        disposition=body.disposition, justification=body.justification, analyst=user["name"],
    )

    # §4 state machine: status is DERIVED from the hit collection — a case-level disposition (match_entity_id=None) bulk-closes every hit, a hit-level one closes only its own hit, and the case closes only once zero matches remain open.
    resolution = db.screening_resolution(case_id)
    if body.match_entity_id is None:
        new_status = _STATUS_MAP[body.disposition]
    elif resolution["open_matches"] == 0:
        new_status = "Blocked" if resolution["any_true_match"] else "Cleared"
    else:
        # Unadjudicated hits remain: the case must stay in an open state.
        cur = case.get("status")
        new_status = cur if cur not in db.CLOSED_STATUSES else "To Be Reviewed"
    db.update_screening_status(case_id, new_status)

    db.append_audit(
        action="DISPOSITION", actor=user["name"], resource_type="screening",
        resource_id=case_id,
        payload={"disposition": body.disposition, "justification": body.justification,
                 "match_entity_id": body.match_entity_id,
                 "open_matches": resolution["open_matches"],
                 "status": new_status},
    )

    whitelisted = None
    if body.whitelist and body.disposition == "FALSE_POSITIVE":
        whitelisted = _do_whitelist(case, body.match_entity_id, body.justification, user)

    return {"success": True, "case_id": case_id, "disposition": body.disposition,
            "status": new_status, "resolution": resolution,
            "disposition_id": row["id"], "whitelisted": whitelisted}


class EscalateIn(BaseModel):
    justification: str = Field(min_length=3)
    officer: str | None = None


@router.post("/v1/cases/{case_id}/escalate", status_code=201)
def escalate(case_id: str, body: EscalateIn, user: dict = Depends(require_active)):
    case = _tenant_case(case_id, user)
    _require_hits(case)
    db.add_disposition(case_id, None, "ESCALATED", body.justification, user["name"])
    db.update_screening_status(case_id, "Escalated")
    db.append_audit(
        action="ESCALATION", actor=user["name"], resource_type="screening",
        resource_id=case_id, payload={"officer": body.officer, "justification": body.justification},
    )
    return {"success": True, "case_id": case_id, "status": "Escalated",
            "officer": body.officer}


@router.get("/v1/cases/{case_id}/dispositions")
def dispositions(case_id: str, user: dict = Depends(require_active)):
    _tenant_case(case_id, user)
    return {"items": db.list_dispositions(case_id)}


class GoogleDispositionIn(BaseModel):
    disposition: str = Field(pattern="^(FALSE_POSITIVE|TRUE_MATCH|PARTIAL_MATCH)$")
    justification: str = Field(min_length=3)
    result_url: str = Field(min_length=1)
    result_title: str | None = None


@router.post("/v1/cases/{case_id}/google-disposition", status_code=201)
def set_google_disposition(case_id: str, body: GoogleDispositionIn, user: dict = Depends(require_active)):
    """Advisory closure of a Google/open-source search result. Deliberately
    does NOT call db.update_screening_status() — Google results are advisory
    (CLAUDE.md §4 governs watchlist/sanctions/press/adverse-media hits only,
    resolved via /v1/cases/{id}/disposition, not this endpoint)."""
    _tenant_case(case_id, user)
    row = db.add_google_disposition(
        screening_id=case_id, result_url=body.result_url, result_title=body.result_title,
        disposition=body.disposition, justification=body.justification, analyst=user["name"],
    )
    db.append_audit(
        action="GOOGLE_DISPOSITION", actor=user["name"], resource_type="screening",
        resource_id=case_id,
        payload={"disposition": body.disposition, "justification": body.justification,
                 "result_url": body.result_url, "result_title": body.result_title},
    )
    return {"success": True, "case_id": case_id, "disposition": row}


@router.get("/v1/cases/{case_id}/google-dispositions")
def google_dispositions(case_id: str, user: dict = Depends(require_active)):
    _tenant_case(case_id, user)
    return {"items": db.list_google_dispositions(case_id)}


def _do_whitelist(case: dict, entity_id: str | None, reason: str, user: dict) -> dict:
    # subject_data stores encrypted DOB, so the key uses only the name to stay stable and avoid decrypting here.
    company_id = case["company_id"]
    key = wl_subject_key(company_id, case["subject_name"])
    row = db.add_whitelist(
        subject_key=key, subject_label=case["subject_name"], entity_id=entity_id,
        reason=reason, created_by=user["name"], company_id=company_id,
    )
    db.append_audit(
        action="WHITELIST_ADD", actor=user["name"], resource_type="whitelist",
        resource_id=str(row["id"]),
        payload={"subject": case["subject_name"], "entity_id": entity_id, "reason": reason},
    )
    return row


class WhitelistIn(BaseModel):
    subject_name: str = Field(min_length=1)
    entity_id: str | None = None       # None = suppress all alerts for the subject
    reason: str = Field(min_length=3)


@router.post("/v1/whitelist", status_code=201)
def add_whitelist(body: WhitelistIn, user: dict = Depends(require_active)):
    row = db.add_whitelist(
        subject_key=wl_subject_key(user["company_id"], body.subject_name),
        subject_label=body.subject_name, entity_id=body.entity_id,
        reason=body.reason, created_by=user["name"], company_id=user["company_id"],
    )
    db.append_audit(
        action="WHITELIST_ADD", actor=user["name"], resource_type="whitelist",
        resource_id=str(row["id"]),
        payload={"subject": body.subject_name, "entity_id": body.entity_id, "reason": body.reason},
    )
    return {"success": True, "whitelist": row}


@router.get("/v1/whitelist")
def get_whitelist(user: dict = Depends(require_active)):
    return {"items": db.list_whitelist(company_id=user["company_id"])}


@router.delete("/v1/whitelist/{wl_id}")
def remove_whitelist(wl_id: int, user: dict = Depends(require_active)):
    entry = db.get_whitelist_entry(wl_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Whitelist entry not found")
    require_tenant_access(user, entry.get("company_id"))
    db.delete_whitelist(wl_id)
    db.append_audit("WHITELIST_REMOVE", user["name"], "whitelist", str(wl_id), {})
    return {"success": True, "removed": wl_id}
