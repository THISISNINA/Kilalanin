"""Delta processing for hourly watchlist refreshes: hashes each incoming record and diffs against the stored set so only added/updated/removed rows are written (removed = delisting, must stop matching)."""

from __future__ import annotations

import hashlib
import json

from .. import db


def record_hash(entity: dict, names: list[dict]) -> str:
    """Stable SHA-256 of the fields that define a record; excludes volatile columns (ingested_at) so an unchanged record hashes identically across runs."""
    material = {
        "id": entity["id"],
        "category": entity["category"],
        "entity_type": entity.get("entity_type"),
        "source": entity["source"],
        "primary_name": entity["primary_name"],
        "program": entity.get("program"),
        "listing_ref": entity.get("listing_ref"),
        "date_of_birth": entity.get("date_of_birth"),
        "nationality": entity.get("nationality"),
        "passport_no": entity.get("passport_no"),
        "national_id": entity.get("national_id"),
        "remarks": entity.get("remarks"),
        "names": sorted(n["name"] for n in names),
    }
    blob = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def apply_delta(source: str, incoming: list[tuple[dict, list[dict]]]) -> dict:
    """Diff `incoming` (entity, names) records against the stored set for a
    source and apply only the changes. Returns a summary dict."""
    stored = db.source_hashes(source)
    incoming_ids: set[str] = set()
    added = updated = unchanged = 0

    for entity, names in incoming:
        h = record_hash(entity, names)
        entity["record_hash"] = h
        eid = entity["id"]
        incoming_ids.add(eid)
        prev = stored.get(eid, "__absent__")
        if prev == "__absent__":
            db.upsert_entity(entity, names)
            added += 1
        elif prev != h:
            db.upsert_entity(entity, names)
            updated += 1
        else:
            unchanged += 1

    removed_ids = [eid for eid in stored if eid not in incoming_ids]
    db.delete_entities(removed_ids)

    summary = {
        "source": source,
        "added": added,
        "removed": len(removed_ids),
        "updated": updated,
        "unchanged": unchanged,
    }
    db.record_delta(source, added, len(removed_ids), updated, unchanged)
    db.append_audit(
        action="INGESTION_DELTA", actor="system", resource_type="source",
        resource_id=source, payload=summary,
    )
    return summary
