"""
Commercial-grade, tier-scoped screening routes.

These expose dedicated collection buckets from the 10-tier public-source
taxonomy (app/taxonomy.py). Each route screens the SAME subject payload as
POST /v1/screen, but restricts the candidate set to the tiers that back that
bucket, and every match carries `source_list_tier` + `source_list_code` so the
caller knows exactly which tier and database it triggered on.

    POST /api/v1/screen/sanctions          Tiers 1 & 2
    POST /api/v1/screen/terrorists         Tier 3 (+ terrorism-program records)
    POST /api/v1/screen/wanted-persons     Tier 4
    POST /api/v1/screen/debarments         Tier 5
    POST /api/v1/screen/regulatory-actions Tier 6
    POST /api/v1/screen/corporates         Tier 7
    POST /api/v1/screen/pep                Tier 8
    POST /api/v1/screen/adverse-media      Tier 9
    POST /api/v1/screen/crypto-vasps       Tier 10
    GET  /api/v1/screen/tiers              taxonomy inventory (tiers + live counts)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from .. import db
from ..deps import require_active
from ..services import run_screening
from ..taxonomy import BUCKETS, TIERS
from .screen import ScreenIn

router = APIRouter(prefix="/api/v1/screen", tags=["screening-tiers"])


def _run_bucket(bucket: str, body: ScreenIn, user: dict) -> dict:
    cfg = BUCKETS[bucket]
    subject = body.to_subject()
    terror = bool(cfg.get("terror"))
    # For the terrorism bucket we scan sanctions records and keep only those on a
    # terrorism program / Tier-3 list; otherwise scope strictly to the bucket tiers.
    result = run_screening(
        subject=subject,
        match_mode=body.match_mode,
        modules=["SANCTIONS"] if terror else body.modules(),
        tiers=None if terror else cfg["tiers"],
        terror_only=terror,
        owner=user["name"],
        company_id=user["company_id"],
        client_case_id=body.client_case_id,
        inquiry_ref=body.inquiry_ref,
        batch_id=body.batch_id,
    )
    result["bucket"] = bucket
    result["bucket_label"] = cfg["label"]
    result["tiers_screened"] = cfg["tiers"]
    return {"success": True, **result}


def _make_route(bucket: str):
    def route(body: ScreenIn, user: dict = Depends(require_active)):
        return _run_bucket(bucket, body, user)
    route.__name__ = f"screen_{bucket.replace('-', '_')}"
    return route


# Register one POST endpoint per bucket.
for _bucket in BUCKETS:
    router.add_api_route(
        f"/{_bucket}", _make_route(_bucket), methods=["POST"],
        summary=f"Screen against {BUCKETS[_bucket]['label']}",
    )


@router.get("/tiers", summary="10-tier taxonomy inventory + live entity counts")
def tiers(user: dict = Depends(require_active)):
    """Return the full 10-tier taxonomy with the live count of ingested entities
    per tier and per source_list_code — the map behind the commercial routes."""
    inv = db.tier_inventory()
    by_tier: dict[int, dict] = {
        t: {"tier": t, "name": name, "entities": 0, "codes": []}
        for t, name in TIERS.items()
    }
    for row in inv:
        t = row["tier"]
        if t in by_tier:
            by_tier[t]["entities"] += row["n"]
            if row["code"]:
                by_tier[t]["codes"].append({"code": row["code"], "count": row["n"]})
    routes = {b: {"path": f"/api/v1/screen/{b}", "tiers": cfg["tiers"], "label": cfg["label"]}
              for b, cfg in BUCKETS.items()}
    return {"tiers": list(by_tier.values()), "routes": routes}
