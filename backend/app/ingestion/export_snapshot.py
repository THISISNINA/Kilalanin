"""One-off tool: freeze the currently-ingested real sanctions/wanted-persons data into a bundled,
gzip-compressed JSON snapshot (backend/app/seed_data/sanctions_snapshot.json.gz) that seed.py
loads at boot. Lets a demo deployment (KILALA_BOOTSTRAP=0, no live ingestion) ship with a real,
if dated, dataset instead of only the small hand-written SEED list.

Run manually against a DB that already has live-ingested data:
    python3 -m app.ingestion.export_snapshot

PII fields are decrypted to plaintext before writing - the snapshot is re-encrypted under
whichever KILALA_DATA_KEY is active wherever it's loaded (seed.py runs every row back through
normalize_record(), the same path live ingestion uses).
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from .. import config, db
from ..crypto import DecryptionError, decrypt_field

SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "seed_data" / "sanctions_snapshot.json.gz"

# Real bulk-ingested categories; PEP/ADVERSE_MEDIA/REGULATORY stay as the small hand-written
# SEED rows since those aren't bulk-sourced (normally AI-detected at screen time).
SNAPSHOT_CATEGORIES = ["SANCTIONS", "CRIMINAL"]


def _safe_decrypt(token: str | None) -> str | None:
    if token is None:
        return None
    try:
        return decrypt_field(token)
    except DecryptionError:
        # Encrypted under a key this process can't open (e.g. a stale dev key) - drop the
        # field rather than fail the whole export; the record itself is still useful.
        return None


def run() -> int:
    db.init_db()
    conn = db.connect()
    placeholders = ",".join("?" * len(SNAPSHOT_CATEGORIES))
    rows = conn.execute(
        f"""SELECT id, category, entity_type, source, primary_name, program, listing_ref,
                   date_of_birth, nationality, passport_no, national_id, remarks,
                   source_updated_at, source_list_tier, source_list_code
            FROM entities WHERE category IN ({placeholders})""",
        SNAPSHOT_CATEGORIES,
    ).fetchall()

    names_by_entity: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT entity_id, name, name_type FROM entity_names WHERE name_type != 'primary'"
    ).fetchall():
        names_by_entity.setdefault(r["entity_id"], []).append(r["name"])

    records = []
    for r in rows:
        records.append({
            "id": r["id"],
            "category": r["category"],
            "entity_type": r["entity_type"],
            "source": r["source"],
            "primary_name": r["primary_name"],
            "aliases": names_by_entity.get(r["id"], []),
            "program": r["program"],
            "listing_ref": r["listing_ref"],
            "date_of_birth": _safe_decrypt(r["date_of_birth"]),
            "nationality": r["nationality"],
            "passport_no": _safe_decrypt(r["passport_no"]),
            "national_id": _safe_decrypt(r["national_id"]),
            "remarks": r["remarks"],
            "source_updated_at": r["source_updated_at"],
        })

    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(SNAPSHOT_PATH, "wt", encoding="utf-8") as fh:
        json.dump(records, fh, separators=(",", ":"))

    by_category: dict[str, int] = {}
    for rec in records:
        by_category[rec["category"]] = by_category.get(rec["category"], 0) + 1
    print(f"Wrote {len(records)} records to {SNAPSHOT_PATH} "
          f"({SNAPSHOT_PATH.stat().st_size / 1_048_576:.1f} MB): {by_category}")
    return len(records)


if __name__ == "__main__":
    run()
