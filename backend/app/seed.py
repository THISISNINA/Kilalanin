"""
Seed a representative sample across all five modules so the API is fully
exercisable offline (no live downloads, no API keys required).

Run:  python3 -m app.seed         (from the backend/ directory)
"""

from __future__ import annotations

from . import db
from .ingestion.sanctions import normalize_record

# (source_id, category, source, primary_name, aliases, kwargs)
SEED = [
    # --- SANCTIONS ---
    ("OFAC-SDN-10001", "SANCTIONS", "OFAC SDN", "Juan Dela Cruz",
     ["Juan D. Cruz", "Juan Delacruz"],
     dict(program="SDNTK", nationality="PH", listing_ref="10001",
          remarks="Designated under narcotics trafficking sanctions.")),
    ("EU-CONS-20044", "SANCTIONS", "EU Consolidated", "Viktor Ivanov",
     ["Viktor Ivanovich Ivanov", "V. Ivanov"],
     dict(program="Ukraine sovereignty", nationality="RU", listing_ref="EU2044")),
    ("UN-SC-30988", "SANCTIONS", "UN Security Council", "Sunrise Trading Corporation",
     ["Sunrise Trading Corp", "Sunrise Trading Co Ltd"],
     dict(entity_type="entity", program="ISIL/Al-Qaida", listing_ref="QDe.201")),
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

    # --- PEP (would normally be AI-detected in real time) ---
    ("PEP-PH-0044", "PEP", "Government Directory / Wikipedia", "Juana Dela Cruz",
     ["Juana D. Cruz"], dict(nationality="PH",
     remarks="Serving cabinet minister; classified as domestic PEP.")),
    ("PEP-RU-0910", "PEP", "Wikipedia / State Media", "Dmitri Volkov",
     ["Dmitry Volkov"], dict(nationality="RU",
     remarks="Regional governor; PEP with close associates flagged.")),

    # --- CRIMINAL ---
    ("FBI-WANTED-9007", "CRIMINAL", "FBI Most Wanted", "David Thompson",
     ["Dave Thompson"], dict(nationality="US", remarks="Wanted: wire fraud.")),

    # --- ADVERSE MEDIA ---
    ("ADVMEDIA-1201", "ADVERSE_MEDIA", "News API (financial_crime)", "Global Apex Holdings",
     ["Apex Holdings"], dict(entity_type="entity",
     remarks="Multiple articles alleging money laundering and sanctions evasion.")),

    # --- REGULATORY WATCHLIST ---
    ("REG-SEC-3390", "REGULATORY", "SEC Enforcement", "William Baker",
     ["Will Baker"], dict(nationality="US",
     remarks="SEC administrative proceeding; securities fraud.")),
    ("REG-FCA-4471", "REGULATORY", "FCA Warning List", "Sterling Capital Partners",
     ["Sterling Capital"], dict(entity_type="entity",
     remarks="FCA warning: unauthorised firm.")),
]


def run() -> int:
    db.init_db()
    for source_id, category, source, name, aliases, kwargs in SEED:
        entity, names = normalize_record(
            source_id=source_id, category=category, source_name=source,
            primary_name=name, aliases=aliases, source_updated_at="2026-07-01", **kwargs,
        )
        db.upsert_entity(entity, names)
    counts = db.entity_count()
    print(f"Seeded {counts['total']} entities: {counts['by_category']}")
    return counts["total"]


if __name__ == "__main__":
    run()
