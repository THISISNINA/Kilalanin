"""
Populate the local cache with REAL data from the live official sources.

    python3 -m app.ingestion.bootstrap            # all bulk sources
    python3 -m app.ingestion.bootstrap ofac_sdn un_sc fbi_wanted   # a subset

This is the "replace the demo seed with real ingestion" entry point. It runs the
same fault-tolerant `ingest_source` used by the daily worker, so any source that
is unreachable from the current network is skipped safely (the cache keeps
whatever it already had) and the reachable ones populate real records.
"""

from __future__ import annotations

import sys

from .. import db
from .sanctions import ingest_all
from .sources import BULK_SOURCES


def run(keys: list[str] | None = None) -> dict:
    db.init_db()
    sources = BULK_SOURCES
    if keys:
        wanted = set(keys)
        sources = [s for s in BULK_SOURCES if s.key in wanted]
        if not sources:
            print(f"No matching sources for {keys}. Available: {[s.key for s in BULK_SOURCES]}")
            return {}
    print(f"Bootstrapping {len(sources)} source(s) from live endpoints…\n")
    results = ingest_all(sources)
    for r in results:
        flag = {"ok": "OK  ", "partial": "SKIP", "error": "ERR ", "skipped": "GUARD"}.get(r["status"], "?")
        extra = f"+{r.get('added',0)} -{r.get('removed',0)} ~{r.get('updated',0)}" if r["status"] == "ok" else r.get("error", "")
        print(f"  [{flag}] {r['source']:<38} {r.get('records',0):>6} rows  {extra}")
    counts = db.entity_count()
    print(f"\nLocal cache now holds {counts['total']} entities: {counts['by_category']}")
    return {"results": results, "counts": counts}


if __name__ == "__main__":
    run(sys.argv[1:] or None)
