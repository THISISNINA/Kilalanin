# Seeds a representative sample across all five modules so the API is fully exercisable offline.

from __future__ import annotations

import gzip
import json
from pathlib import Path

from . import db
from .ingestion.sanctions import normalize_record

SNAPSHOT_PATH = Path(__file__).resolve().parent / "seed_data" / "sanctions_snapshot.json.gz"

# (source_id, category, source, primary_name, aliases, kwargs)
# Hand-written illustrative rows for the categories that AREN'T bulk-snapshotted below (PEP,
# ADVERSE_MEDIA, REGULATORY are normally AI-detected at screen time, not bulk-sourced). The real
# OFAC SDN / UN Consolidated / UAE Local Terrorist List / FBI Most Wanted depth comes from
# _load_bulk_snapshot() - a frozen copy of real, live-ingested government data (see
# app/ingestion/export_snapshot.py) - so these few SANCTIONS/CRIMINAL rows just guarantee the
# demo still has *something* even if the snapshot file is ever missing.
SEED = [
    # SANCTIONS
    ("OFAC-SDN-10001", "SANCTIONS", "OFAC SDN", "Juan Dela Cruz",
     ["Juan D. Cruz", "Juan Delacruz"],
     dict(program="SDNTK", nationality="PH", listing_ref="10001",
          remarks="Designated under narcotics trafficking sanctions.")),
    ("EU-CONS-20044", "SANCTIONS", "EU Consolidated", "Viktor Ivanov",
     ["Viktor Ivanovich Ivanov", "V. Ivanov"],
     dict(program="Ukraine sovereignty", nationality="RU", listing_ref="EU2044")),
    ("UK-OFSI-40712", "SANCTIONS", "UK OFSI", "Ahmed Hassan Mohammed",
     ["Ahmad Hasan Muhammad", "Ahmed H. Mohammed"],
     dict(nationality="SY", program="Counter-terrorism", listing_ref="OFSI-40712")),
    ("US-CSL-BIS-5001", "SANCTIONS", "US Consolidated Screening List (BIS Entity List)",
     "Zenith Semiconductor Ltd", ["Zenith Semiconductors"],
     dict(entity_type="entity", program="Entity List", listing_ref="BIS-5001")),
    ("CA-SEMA-6100", "SANCTIONS", "Canada SEMA", "Sergei Petrov",
     ["Sergey Petrov"], dict(nationality="RU", program="Russia (Special Economic Measures)")),
    ("AU-DFAT-7220", "SANCTIONS", "Australia DFAT", "Kim Jong Nam",
     ["Kim Jong-nam"], dict(nationality="KP", program="DPRK")),

    # PEP (would normally be AI-detected in real time)
    ("PEP-PH-0044", "PEP", "Government Directory / Wikipedia", "Juana Dela Cruz",
     ["Juana D. Cruz"], dict(nationality="PH",
     remarks="Serving cabinet minister; classified as domestic PEP.")),
    ("PEP-RU-0910", "PEP", "Wikipedia / State Media", "Dmitri Volkov",
     ["Dmitry Volkov"], dict(nationality="RU",
     remarks="Regional governor; PEP with close associates flagged.")),

    # CRIMINAL
    ("FBI-WANTED-9007", "CRIMINAL", "FBI Most Wanted", "David Thompson",
     ["Dave Thompson"], dict(nationality="US", remarks="Wanted: wire fraud.")),

    # ADVERSE MEDIA
    ("ADVMEDIA-1201", "ADVERSE_MEDIA", "News API (financial_crime)", "Global Apex Holdings",
     ["Apex Holdings"], dict(entity_type="entity",
     remarks="Multiple articles alleging money laundering and sanctions evasion.")),

    # REGULATORY WATCHLIST
    ("REG-SEC-3390", "REGULATORY", "SEC Enforcement", "William Baker",
     ["Will Baker"], dict(nationality="US",
     remarks="SEC administrative proceeding; securities fraud.")),
    ("REG-FCA-4471", "REGULATORY", "FCA Warning List", "Sterling Capital Partners",
     ["Sterling Capital"], dict(entity_type="entity",
     remarks="FCA warning: unauthorised firm.")),
]


def _load_bulk_snapshot() -> int:
    """Load the frozen real-data snapshot (if bundled) via one batched transaction - safe to call
    every boot since bulk_upsert_entities() upserts by id just like the per-row SEED loop above."""
    if not SNAPSHOT_PATH.exists():
        return 0
    with gzip.open(SNAPSHOT_PATH, "rt", encoding="utf-8") as fh:
        rows = json.load(fh)
    records = [
        normalize_record(
            source_id=row["id"], category=row["category"], source_name=row["source"],
            primary_name=row["primary_name"], aliases=row.get("aliases") or [],
            entity_type=row.get("entity_type") or "individual",
            program=row.get("program"), listing_ref=row.get("listing_ref"),
            date_of_birth=row.get("date_of_birth"), nationality=row.get("nationality"),
            passport_no=row.get("passport_no"), national_id=row.get("national_id"),
            remarks=row.get("remarks"), source_updated_at=row.get("source_updated_at"),
        )
        for row in rows
    ]
    return db.bulk_upsert_entities(records)


def run() -> int:
    db.init_db()
    for source_id, category, source, name, aliases, kwargs in SEED:
        entity, names = normalize_record(
            source_id=source_id, category=category, source_name=source,
            primary_name=name, aliases=aliases, source_updated_at="2026-07-01", **kwargs,
        )
        db.upsert_entity(entity, names)
    snapshot_loaded = _load_bulk_snapshot()
    counts = db.entity_count()
    print(f"Seeded {counts['total']} entities ({snapshot_loaded} from bundled snapshot): "
          f"{counts['by_category']}")
    return counts["total"]


if __name__ == "__main__":
    run()
