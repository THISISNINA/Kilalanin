"""
GET /v1/reports/{case_id}/pdf – compile a regulator-ready report for a case.

Bundles the case, its matches + AI narratives, and the case's audit-trail slice.
Emits a PDF when reportlab is installed, else a self-contained HTML report.
The report generation itself is audited.
"""

from __future__ import annotations

import base64

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import require_active, require_tenant_access
from ..reports import render_pdf

router = APIRouter(prefix="/v1/reports", tags=["reports"])


@router.get("/{case_id}/pdf")
def case_pdf(case_id: str, user: dict = Depends(require_active)):
    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    audit_rows = db.read_audit(limit=1000, resource_id=case_id)
    content, content_type = render_pdf(case, audit_rows)
    db.append_audit("REPORT_GENERATED", user["name"], "screening", case_id,
                    {"format": content_type})
    ext = "pdf" if content_type == "application/pdf" else "html"
    return Response(
        content=content, media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{case_id}.{ext}"'},
    )


class BundleIn(BaseModel):
    """Client-held OSINT evidence to fold into the four-PDF dossier."""
    google: dict = Field(default_factory=dict)   # {results:[{title,url,snippet,domain,source,flagged}]}
    ai: dict = Field(default_factory=dict)        # {executive_summary, risk_assessment[], associations[]}


@router.post("/{case_id}/bundle")
def case_bundle(case_id: str, body: BundleIn, user: dict = Depends(require_active)):
    """Render the four screening PDFs and return them base64-encoded.

    The frontend zips them into "[Subject] - Screening Result.zip" with JSZip so
    the analyst gets a single, correctly-named folder of reports.
    """
    from ..reports.bundle import build_bundle

    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    audit_rows = db.read_audit(limit=1000, resource_id=case_id)
    try:
        bundle = build_bundle(case, audit_rows, body.google, body.ai)
    except Exception as exc:  # noqa: BLE001 — reportlab missing / render error
        raise HTTPException(status_code=500, detail=f"Report bundle failed: {exc}")
    db.append_audit("REPORT_BUNDLE", user["name"], "screening", case_id,
                    {"files": [f["name"] for f in bundle["files"]]})
    return {
        "folder": bundle["folder"],
        "zip_name": bundle["zip_name"],
        "files": [{"name": f["name"], "b64": base64.b64encode(f["bytes"]).decode("ascii")}
                  for f in bundle["files"]],
    }
