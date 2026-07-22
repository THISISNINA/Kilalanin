"""
GET /v1/reports/{case_id}/pdf – compile a regulator-ready report for a case.

Bundles the case, its matches + AI narratives, and the case's audit-trail slice.
Emits a PDF when reportlab is installed, else a self-contained HTML report.
The report generation itself is audited.
"""

from __future__ import annotations

import base64
import logging
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import require_active, require_tenant_access
from ..reports import render_pdf

router = APIRouter(prefix="/v1/reports", tags=["reports"])
log = logging.getLogger("kilalanin.reports")


def _safe_filename(name: str) -> str:
    """Strip characters that could break out of the quoted Content-Disposition filename
    (CR/LF header injection, embedded quotes) — needed now that the download name comes from
    analyst-entered text (client_case_id / subject_name) rather than the internal system id."""
    cleaned = re.sub(r'[\r\n"]', "", name or "").strip()
    return cleaned or "screening-report"


@router.get("/{case_id}/pdf")
def case_pdf(case_id: str, user: dict = Depends(require_active)):
    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    case["dispositions"] = db.list_dispositions(case_id)
    audit_rows = db.read_audit(limit=1000, resource_id=case_id)
    content, content_type = render_pdf(case, audit_rows)
    db.append_audit("REPORT_GENERATED", user["name"], "screening", case_id,
                    {"format": content_type})
    ext = "pdf" if content_type == "application/pdf" else "html"
    name = _safe_filename(case.get("client_case_id") or case["subject_name"])
    return Response(
        content=content, media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"'},
    )


class BundleIn(BaseModel):
    """Client-held OSINT evidence to fold into the four-PDF dossier."""
    google: dict = Field(default_factory=dict)   # {results:[{title,url,snippet,domain,source,closed,disposition,justification}]}
    ai: dict = Field(default_factory=dict)        # {executive_summary, risk_assessment[], associations[]}


@router.post("/{case_id}/bundle")
def case_bundle(case_id: str, body: BundleIn, user: dict = Depends(require_active)):
    """Render the four screening PDFs and return them base64-encoded, for the frontend to zip client-side with JSZip."""
    from ..reports.bundle import build_bundle

    case = db.get_screening(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    require_tenant_access(user, case.get("company_id"))
    case["dispositions"] = db.list_dispositions(case_id)
    audit_rows = db.read_audit(limit=1000, resource_id=case_id)
    try:
        bundle = build_bundle(case, audit_rows, body.google, body.ai)
    except Exception:  # noqa: BLE001 — reportlab missing / render error
        log.exception("Report bundle failed for case %s", case_id)
        raise HTTPException(status_code=500, detail="Report bundle generation failed.")
    db.append_audit("REPORT_BUNDLE", user["name"], "screening", case_id,
                    {"files": [f["name"] for f in bundle["files"]]})
    return {
        "folder": bundle["folder"],
        "zip_name": bundle["zip_name"],
        "files": [{"name": f["name"], "b64": base64.b64encode(f["bytes"]).decode("ascii")}
                  for f in bundle["files"]],
    }
