"""
Platform (System / Super Admin) control plane.

This router is completely separate from the tenant screening workflow. It manages
the *lifecycle of companies* on the platform:

  Public
    POST /api/v1/system/companies/request              – request company access

  System Admin only  (dependencies=[Depends(require_system_admin)])
    GET  /api/v1/system/companies/requests             – review the request queue
    POST /api/v1/system/companies/approve/{request_id} – provision tenant + admin
    POST /api/v1/system/companies/reject/{request_id}  – reject a request
    GET  /api/v1/system/companies                      – tenant management table
    POST /api/v1/system/companies/{company_id}/toggle-status – suspend / reactivate
    GET  /api/v1/system/metrics                        – platform analytics + AI health

PRIVACY: the System Admin surface never exposes client screening data — only
platform metadata (tenant status, user counts, aggregate volumes). This keeps the
super-admin role GDPR / AML privacy-compliant.
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from .. import db
from ..ai import engine_status
from ..deps import is_system_tenant, require_system_admin
from ..ingestion.sources import BULK_SOURCES
from ..notifications import send_admin_invite
from ..security import hash_password

router = APIRouter(prefix="/api/v1/system", tags=["system-admin"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class TenantRequestIn(BaseModel):
    requested_name: str = Field(min_length=1, max_length=200)
    contact_email: EmailStr
    requested_code: str | None = Field(default=None, max_length=32)
    note: str | None = Field(default=None, max_length=500)


class ToggleStatusIn(BaseModel):
    # Optional explicit target; when omitted the endpoint flips active<->suspended.
    status: str | None = Field(default=None, pattern="^(active|suspended)$")


# ── Public: request company access ───────────────────────────────────────────

@router.post("/companies/request", status_code=201)
def request_access(body: TenantRequestIn):
    """Public onboarding form. Anyone can submit; it lands in the `pending` queue
    for a System Admin to review. No account or tenant is created here."""
    req = db.create_tenant_request(
        requested_name=body.requested_name.strip(),
        contact_email=str(body.contact_email).lower().strip(),
        requested_code=(body.requested_code or "").strip() or None,
        note=(body.note or "").strip() or None,
    )
    db.append_audit("TENANT_REQUEST", str(body.contact_email), "tenant_request",
                    str(req["id"]), {"requested_name": req["requested_name"]})
    return {
        "success": True,
        "request_id": req["id"],
        "status": req["status"],
        "message": "Your request has been received and is pending review by a platform administrator.",
    }


# ── System Admin: request queue ──────────────────────────────────────────────

@router.get("/companies/requests", dependencies=[Depends(require_system_admin)])
def list_requests(status: str | None = None):
    return {"items": db.list_tenant_requests(status)}


def _registration_link(request: Request, token: str) -> str:
    """Absolute activation URL a provisioned admin follows to set their password."""
    base = str(request.base_url).rstrip("/")
    return f"{base}/login_signup_page/login_signup.html?activate={token}"


@router.post("/companies/approve/{request_id}")
def approve_request(request_id: int, http_request: Request,
                    sysadmin: dict = Depends(require_system_admin)):
    """Provision a tenant from a pending request:
      1. create the Company (honouring the requester's preferred id/code),
      2. mint a cryptographically secure activation token,
      3. create the designated Company Admin account (contact email), and
      4. yield a single-use registration link (also emailed if SMTP is set up).
    """
    req = db.get_tenant_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found.")
    if req["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"Request already {req['status']}.")

    contact_email = req["contact_email"].lower().strip()
    if db.get_user(contact_email):
        raise HTTPException(
            status_code=409,
            detail="An account already exists for that contact email; cannot provision.",
        )

    company = db.create_company(
        name=req["requested_name"], admin_email=contact_email,
        preferred_id=req.get("requested_code"), preferred_code=req.get("requested_code"),
    )

    # Cryptographically secure, single-use activation token for the invited admin.
    activation_token = secrets.token_urlsafe(32)
    # A random, unusable password until the admin activates and sets their own.
    placeholder_hash = hash_password(secrets.token_urlsafe(24))
    display_name = contact_email.split("@")[0].replace(".", " ").title()
    db.create_user(
        email=contact_email, display_name=display_name, company=company["name"],
        password_hash=placeholder_hash, role="admin", company_id=company["id"],
        status="active", activation_token=activation_token,
    )

    db.set_tenant_request_status(request_id, "approved", company_id=company["id"],
                                 decided_by=sysadmin["email"])
    db.append_audit("TENANT_APPROVED", sysadmin["email"], "company", company["id"],
                    {"request_id": request_id, "admin_email": contact_email})

    link = _registration_link(http_request, activation_token)
    emailed = send_admin_invite(
        to_email=contact_email, company_name=company["name"],
        registration_link=link, activation_code=company["code"],
    )
    return {
        "success": True,
        "company": {
            "id": company["id"], "name": company["name"], "code": company["code"],
            "status": company["status"],
        },
        "admin_email": contact_email,
        "activation_token": activation_token,
        "registration_link": link,
        "email_sent": emailed,
    }


@router.post("/companies/reject/{request_id}")
def reject_request(request_id: int, sysadmin: dict = Depends(require_system_admin)):
    req = db.get_tenant_request(request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found.")
    if req["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"Request already {req['status']}.")
    updated = db.set_tenant_request_status(request_id, "rejected", decided_by=sysadmin["email"])
    db.append_audit("TENANT_REJECTED", sysadmin["email"], "tenant_request",
                    str(request_id), {})
    return {"success": True, "request": updated}


# ── System Admin: tenant management ──────────────────────────────────────────

@router.get("/companies", dependencies=[Depends(require_system_admin)])
def list_companies():
    """Platform metadata only: tenant name, status and onboarded-user counts."""
    return {"items": db.list_companies_with_stats()}


@router.post("/companies/{company_id}/toggle-status")
def toggle_status(company_id: str, body: ToggleStatusIn | None = None,
                  sysadmin: dict = Depends(require_system_admin)):
    """Suspend or reactivate an entire company. Suspension blocks access for every
    user matching that company_id immediately (enforced in deps.require_active)."""
    if is_system_tenant(company_id):
        # Not a customer tenant — and suspending it would lock every Super Admin
        # out of this very console. Reject cleanly rather than 500 on the
        # ValueError the db layer raises as its last line of defence.
        raise HTTPException(
            status_code=400,
            detail="The reserved platform tenant cannot be suspended or reactivated.",
        )
    company = db.get_company(company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")
    target = (body.status if body and body.status
              else ("suspended" if company.get("status") == "active" else "active"))
    updated = db.set_company_status(company_id, target)
    db.append_audit("COMPANY_STATUS_CHANGE", sysadmin["email"], "company", company_id,
                    {"status": target})
    return {"success": True, "company": {
        "id": updated["id"], "name": updated["name"], "status": updated["status"]}}


# ── System Admin: platform analytics + health ────────────────────────────────

@router.get("/metrics", dependencies=[Depends(require_system_admin)])
def metrics():
    """Aggregate platform analytics + local AI engine health. No client data."""
    m = db.platform_metrics()
    source_names = {s.key: s.name for s in BULK_SOURCES}
    sync_status = [
        {**row, "name": source_names.get(row["source"], row["source"])}
        for row in db.sync_status_by_source()
    ]
    return {
        "platform": m,
        "ai": engine_status(),
        "sync_status": sync_status,
        "last_sync": db.last_successful_sync(),
        "entities": db.entity_count(),
    }
