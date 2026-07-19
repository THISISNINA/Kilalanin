"""
Live adverse-media orchestration.

On demand (triggered by an analyst screening), query a live news provider chain
for the subject, then route the extracted headlines through the Claude
classification engine to flag them across the 15+ adverse-media risk categories.
Results are returned as distinct "media hits" the frontend renders as risk cards.

News sourcing is pluggable (`news_providers.py`): a configured chain is tried in
order and the first provider that returns results wins. A `report` callback lets
the caller (the async job) stream human-readable progress — including which
provider is being tried — to the UI.

Classification degrades to a deterministic keyword classifier when no
ANTHROPIC_API_KEY is set, so the module always returns useful output.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable

from .ai import classify_media_batch
from .news_providers import build_chain

log = logging.getLogger("kilalanin.media")

Reporter = Callable[[str], None]


def _noop(_msg: str) -> None:
    pass


def search_news(name: str, *, limit: int = 8, report: Reporter = _noop) -> tuple[list[dict], dict]:
    """Run the provider chain; return (articles, provider_meta).

    provider_meta = {"key": ..., "label": ...} of the provider that served, or
    a "none" marker if every provider came back empty.
    """
    chain = build_chain()
    for i, provider in enumerate(chain):
        report(f"Querying {provider.label}…")
        articles = provider.search(name, limit)
        if articles:
            return articles, {"key": provider.key, "label": provider.label}
        # Note the fall-through so the UI can show "GDELT empty → RSS fallback".
        if i + 1 < len(chain):
            report(f"{provider.label} returned nothing — falling back to {chain[i + 1].label}…")
    return [], {"key": "none", "label": chain[-1].label if chain else "none"}


def screen_media(name: str, *, limit: int = 8, report: Reporter = _noop) -> dict:
    """Full adverse-media screen: provider-chain search, then AI-classify.

    Returns query, provider used, per-article risk cards, and an overall risk.
    Items the classifier judges non-adverse / off-subject (risk NONE) are dropped.
    """
    articles, provider = search_news(name, limit=limit, report=report)
    fetched_at = datetime.now(timezone.utc).isoformat()
    if not articles:
        return {"query": name, "count": 0, "articles": [], "overall_risk": "CLEAR",
                "provider": provider, "fetched_at": fetched_at}

    report(f"Classifying {len(articles)} article(s) with AI…")
    classifications = classify_media_batch(name, articles)
    rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1, "NONE": 0, "CLEAR": 0}
    hits, peak = [], 0
    for art, cls in zip(articles, classifications):
        risk = (cls.get("risk") or "LOW").upper()
        if risk == "NONE":
            continue
        peak = max(peak, rank.get(risk, 1))
        hits.append({
            **art,
            "categories": cls.get("categories") or [],
            "risk": risk,
            "summary": cls.get("summary") or art["title"],
        })

    return {
        "query": name,
        "count": len(hits),
        "articles": hits,
        "overall_risk": {3: "HIGH", 2: "MEDIUM", 1: "LOW", 0: "CLEAR"}[peak],
        "provider": provider,
        "fetched_at": fetched_at,
    }
