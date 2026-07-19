"""
Open-source intelligence tabs for a screening case.

  POST /v1/search/google  – general web/news results for the subject, shaped for
                            the "Google Search" tab (title, snippet, domain).
  POST /v1/search/ai      – structured "AI Search" dossier from the local llama3.1
                            engine (executive summary, risk assessment,
                            corporate/political associations), with a polished
                            deterministic fallback when no engine is reachable.

Both are advisory: nothing here sets a disposition. Every call is audited.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db
from ..ai import ai_search_intelligence
from ..deps import require_active
from ..web_search import google_search

router = APIRouter(prefix="/v1/search", tags=["intelligence"])


class GoogleIn(BaseModel):
    name: str = Field(min_length=1)
    case_id: str | None = None
    limit: int = Field(default=8, ge=1, le=20)


class MatchLite(BaseModel):
    matched_name: str | None = None
    source: str | None = None
    category: str | None = None
    score: float | None = None


class ArticleLite(BaseModel):
    title: str | None = None
    source: str | None = None


class AiSearchIn(BaseModel):
    name: str = Field(min_length=1)
    case_id: str | None = None
    risk_level: str = "MEDIUM"
    matches: list[MatchLite] = Field(default_factory=list)
    articles: list[ArticleLite] = Field(default_factory=list)


@router.post("/google")
def google(body: GoogleIn, user: dict = Depends(require_active)):
    res = google_search(body.name, limit=body.limit)
    db.append_audit(
        action="GOOGLE_SEARCH", actor=user["name"], resource_type="search",
        resource_id=body.case_id or body.name,
        payload={"query": body.name, "count": len(res["results"]), "live": res["live"]},
    )
    return res


@router.post("/ai")
def ai_search(body: AiSearchIn, user: dict = Depends(require_active)):
    dossier = ai_search_intelligence(
        body.name,
        matches=[m.model_dump() for m in body.matches],
        articles=[a.model_dump() for a in body.articles],
        risk_level=(body.risk_level or "MEDIUM").upper(),
    )
    db.append_audit(
        action="AI_SEARCH", actor=user["name"], resource_type="search",
        resource_id=body.case_id or body.name,
        payload={"query": body.name, "engine": dossier.get("engine")},
    )
    return dossier
