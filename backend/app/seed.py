# Seeds a representative sample across all five modules so the API is fully exercisable offline.

from __future__ import annotations

from . import db
from .ingestion.sanctions import normalize_record

# (source_id, category, source, primary_name, aliases, kwargs)
SEED = [
    # SANCTIONS - OFAC SDN (Specially Designated Nationals)
    ("OFAC-SDN-10001", "SANCTIONS", "OFAC SDN", "Juan Dela Cruz",
     ["Juan D. Cruz", "Juan Delacruz"],
     dict(program="SDNTK", nationality="PH", listing_ref="10001",
          remarks="Designated under narcotics trafficking sanctions.")),
    ("OFAC-SDN-10002", "SANCTIONS", "OFAC SDN", "Rafael Ortega Villanueva",
     ["Rafael O. Villanueva", "El Rafa"],
     dict(program="SDNTK", nationality="CO", listing_ref="10002",
          remarks="Foreign Narcotics Kingpin Designation Act; cartel financial network.")),
    ("OFAC-SDN-10003", "SANCTIONS", "OFAC SDN", "Mikhail Andreyevich Orlov",
     ["Mikhail Orlov", "M.A. Orlov"],
     dict(program="Ukraine-EO13662", nationality="RU", listing_ref="10003",
          remarks="Designated for activities undermining Ukraine's sovereignty.")),
    ("OFAC-SDN-10004", "SANCTIONS", "OFAC SDN", "Farid Al-Rashidi",
     ["Fareed Al Rashidi", "F. Al-Rashidi"],
     dict(program="SDGT", nationality="IQ", listing_ref="10004",
          remarks="Specially Designated Global Terrorist; material support to a terrorist organization.")),
    ("OFAC-SDN-10005", "SANCTIONS", "OFAC SDN", "Global Horizon Shipping FZE",
     ["Global Horizon Shipping", "Horizon Shipping FZE"],
     dict(entity_type="entity", program="IFSR", listing_ref="10005",
          remarks="Front company used to evade Iran sanctions via ship-to-ship transfers.")),
    ("OFAC-SDN-10006", "SANCTIONS", "OFAC SDN", "Grigori Semyonovich Volkov",
     ["Grigoriy Volkov", "G.S. Volkov"],
     dict(program="Executive Order 13818 (Global Magnitsky)", nationality="RU", listing_ref="10006",
          remarks="Designated for serious human rights abuse and corruption.")),

    # SANCTIONS - UN Security Council Consolidated List
    ("UN-SC-30988", "SANCTIONS", "UN Security Council", "Sunrise Trading Corporation",
     ["Sunrise Trading Corp", "Sunrise Trading Co Ltd"],
     dict(entity_type="entity", program="ISIL/Al-Qaida", listing_ref="QDe.201")),
    ("UN-SC-30989", "SANCTIONS", "UN Security Council", "Abdirahman Yusuf Sheikh",
     ["Abdirahman Y. Sheikh", "Abdirahman Sheikh Yusuf"],
     dict(program="ISIL/Al-Qaida", nationality="SO", listing_ref="QDi.412",
          remarks="Listed pursuant to UNSC resolutions 1267/1989/2253 for financing acts of terrorism.")),
    ("UN-SC-30990", "SANCTIONS", "UN Security Council", "Al-Furqan Relief Foundation",
     ["Al-Furqan Foundation", "Furqan Relief"],
     dict(entity_type="entity", program="ISIL/Al-Qaida", listing_ref="QDe.219",
          remarks="Charitable front used to channel funds to a UN-designated terrorist network.")),
    ("UN-SC-30991", "SANCTIONS", "UN Security Council", "Kwon Chol-min",
     ["Kwon Chol Min", "K.C. Min"],
     dict(program="DPRK (1718 Committee)", nationality="KP", listing_ref="KPi.045",
          remarks="Listed for supporting DPRK weapons-of-mass-destruction programs.")),

    # SANCTIONS - UAE Local Terrorist List (Federal Law No. 7 of 2014)
    ("UAE-LTL-40001", "SANCTIONS", "UAE Local Terrorist List", "Yousef Hassan Ahmad Al Mulla",
     ["Yousef H. Al Mulla", "Yousif Hassan Ahmad Al Mulla"],
     dict(program="UAE Cabinet Resolution - Terrorism Financing", nationality="AE", listing_ref="UAE-LTL-40001",
          remarks="Designated on the UAE Local Terrorist List for financing terrorism.")),
    ("UAE-LTL-40002", "SANCTIONS", "UAE Local Terrorist List", "Rashid Obaid Al Marzooqi",
     ["Rashid O. Al Marzooqi"],
     dict(program="UAE Cabinet Resolution - Terrorism Financing", nationality="AE", listing_ref="UAE-LTL-40002",
          remarks="Designated for providing material support to a proscribed organization.")),
    ("UAE-LTL-40003", "SANCTIONS", "UAE Local Terrorist List", "Al Noor Charitable Trust",
     ["Al Noor Trust", "Al-Noor Charitable Foundation"],
     dict(entity_type="entity", program="UAE Cabinet Resolution - Terrorism Financing",
          listing_ref="UAE-LTL-40003",
          remarks="Charitable-front entity designated for terrorism-financing activity.")),
    ("UAE-LTL-40004", "SANCTIONS", "UAE Local Terrorist List", "Saeed Khalfan Al Shamsi",
     ["Saeed K. Al Shamsi"],
     dict(program="UAE Cabinet Resolution - Terrorism Financing", nationality="AE", listing_ref="UAE-LTL-40004",
          remarks="Designated pursuant to UAE Federal Law No. 7 of 2014.")),

    # SANCTIONS - other national lists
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
