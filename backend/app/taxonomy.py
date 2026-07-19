"""
Global public-source taxonomy for AML / sanctions screening.

Every watchlist entity is tagged with:
  * source_list_tier  (1..10) — the logical tier in the 10-tier inventory
  * source_list_code  (e.g. "OFAC-SDN", "UNSC", "BIS-EL", "VARA-VASP")

so a match can state exactly which tier and which database it triggered on.
`classify_source()` maps a messy source string (as ingested from a feed) to a
(tier, code). The commercial API routes in routers/screen_tiers.py screen against
specific tier/category buckets defined in BUCKETS.
"""

from __future__ import annotations

# --- The 10 tiers -----------------------------------------------------------
TIERS: dict[int, str] = {
    1: "Global Sanctions",
    2: "Export Controls & Restricted Parties",
    3: "Terrorism Lists",
    4: "Law Enforcement / Wanted Persons",
    5: "International Debarment Lists",
    6: "Financial Regulatory Enforcement",
    7: "Corporate Registries",
    8: "Politically Exposed Persons (PEP)",
    9: "Adverse Media",
    10: "Crypto / VASP Sources",
}

# --- Source-string → (tier, code) classifier --------------------------------
# Ordered: the FIRST matching substring (case-insensitive) wins, so put the
# most specific patterns first. Codes follow the convention <AUTHORITY>-<LIST>.
_PATTERNS: list[tuple[str, int, str]] = [
    # Tier 1 — global sanctions
    ("specially designated nationals", 1, "OFAC-SDN"),
    ("ofac sdn", 1, "OFAC-SDN"),
    ("sectoral sanctions", 1, "OFAC-SSI"),
    ("palestinian legislative council", 1, "OFAC-PLC"),
    ("chinese military-industrial", 1, "OFAC-NS-CMIC"),
    ("menu-based", 1, "OFAC-MBS"),
    ("capta", 1, "OFAC-CAPTA"),
    ("foreign sanctions evaders", 1, "OFAC-FSE"),
    ("ofac consolidated", 1, "OFAC-CONS"),
    ("ofac", 1, "OFAC-SDN"),
    ("un security council", 1, "UNSC"),
    ("un sc", 1, "UNSC"),
    ("consolidated united nations", 1, "UNSC"),
    ("ofsi", 1, "UK-OFSI"),
    ("uk sanctions", 1, "UK-OFSI"),
    ("eu consolidated", 1, "EU-FSF"),
    ("eu financial sanctions", 1, "EU-FSF"),
    ("canadian autonomous", 1, "CA-SEMA"),
    ("canada sema", 1, "CA-SEMA"),
    ("sema", 1, "CA-SEMA"),
    ("dfat", 1, "AU-DFAT"),
    ("seco", 1, "CH-SECO"),
    ("switzerland", 1, "CH-SECO"),
    ("mof", 1, "JP-MOF"),
    ("meti", 1, "JP-METI"),
    ("new zealand", 1, "NZ-RUS"),
    ("nz mfat", 1, "NZ-RUS"),
    ("singapore", 1, "SG-TFS"),
    ("uae targeted financial", 1, "UAE-TFS"),
    # Tier 2 — export controls & restricted parties
    ("entity list", 2, "BIS-EL"),
    ("denied persons", 2, "BIS-DPL"),
    ("unverified list", 2, "BIS-UVL"),
    ("military end user", 2, "BIS-MEU"),
    ("bureau of industry", 2, "BIS-EL"),
    ("bis", 2, "BIS-EL"),
    ("itar", 2, "DDTC-DEBARRED"),
    ("aeca", 2, "DDTC-DEBARRED"),
    ("debarred", 2, "DDTC-DEBARRED"),
    ("nonproliferation", 2, "STATE-ISN"),
    ("non-proliferation", 2, "STATE-ISN"),
    ("nuclear regulatory", 2, "NRC-EXPORT"),
    ("forced labor", 2, "CBP-UFLPA"),
    ("uflpa", 2, "CBP-UFLPA"),
    # Tier 3 — terrorism lists (also matched by program keywords, see below)
    ("al-qaida", 3, "UN-ALQAIDA-ISIL"),
    ("isil", 3, "UN-ALQAIDA-ISIL"),
    ("terrorist asset", 3, "UK-TAFL"),
    ("eu terrorist", 3, "EU-TERROR"),
    ("uae local", 3, "UAE-LTL"),
    ("local terrorist", 3, "UAE-LTL"),
    ("qatar terror", 3, "QA-TERROR"),
    ("saudi terror", 3, "SA-TERROR"),
    ("bahrain terror", 3, "BH-TERROR"),
    # Tier 4 — law enforcement / wanted persons
    ("europol", 4, "EUROPOL-WANTED"),
    ("fbi", 4, "FBI-WANTED"),
    ("nca", 4, "UK-NCA-WANTED"),
    ("dea", 4, "DEA-FUGITIVE"),
    ("secret service", 4, "USSS-WANTED"),
    # Tier 5 — international debarment
    ("world bank", 5, "WBG-DEBARRED"),
    ("african development bank", 5, "AFDB-DEBARRED"),
    ("asian development bank", 5, "ADB-DEBARRED"),
    ("inter-american development", 5, "IADB-DEBARRED"),
    ("ebrd", 5, "EBRD-DEBARRED"),
    # Tier 6 — financial regulatory enforcement
    ("sec enforcement", 6, "SEC-ENF"),
    ("sec ", 6, "SEC-ENF"),
    ("finra", 6, "FINRA-ENF"),
    ("cftc", 6, "CFTC-ENF"),
    ("occ", 6, "OCC-ENF"),
    ("federal reserve", 6, "FED-ENF"),
    ("fdic", 6, "FDIC-ENF"),
    ("fca warning", 6, "FCA-WARN"),
    ("fca", 6, "FCA-ENF"),
    ("esma", 6, "ESMA-WARN"),
    ("bafin", 6, "BAFIN-WARN"),
    ("consob", 6, "CONSOB-WARN"),
    ("dfsa", 6, "DFSA-ENF"),
    ("fsra", 6, "FSRA-ENF"),
    # Tier 7 — corporate registries
    ("companies house", 7, "UK-CH"),
    ("acra", 7, "SG-ACRA"),
    ("asic", 7, "AU-ASIC"),
    ("national economic register", 7, "UAE-NER"),
    ("ministry of economy", 7, "UAE-MOE"),
    ("companies registry", 7, "HK-CR"),
    ("business registr", 7, "US-SOS"),
    # Tier 10 — crypto / VASP
    ("vara", 10, "VARA-VASP"),
    ("fintrac", 10, "FINTRAC-MSB"),
    ("cryptoasset register", 10, "FCA-CRYPTO"),
    ("austrac", 10, "AUSTRAC-DCE"),
    ("crypto wallet", 10, "OFAC-CRYPTO"),
    ("wallet address", 10, "OFAC-CRYPTO"),
    # Tier 9 — adverse media
    ("news api", 9, "ADVERSE-MEDIA"),
    ("gdelt", 9, "ADVERSE-MEDIA"),
    ("adverse media", 9, "ADVERSE-MEDIA"),
    # Tier 8 — PEP
    ("government directory", 8, "PEP-GOV"),
    ("parliament", 8, "PEP-GOV"),
    ("wikipedia", 8, "PEP-GOV"),
]

# Terrorism-program keywords: a Tier-1 sanctions record whose program is a
# terrorism regime is ALSO exposed via the Tier-3 /terrorists route.
_TERROR_KEYWORDS = ("terror", "al-qaida", "al qaida", "isil", "isis", "daesh", "counter-terror")

# Category → default (tier, code) when no source pattern matches.
_CATEGORY_DEFAULT: dict[str, tuple[int, str]] = {
    "SANCTIONS": (1, "SANCTIONS-OTHER"),
    "CRIMINAL": (4, "LAW-ENFORCEMENT-OTHER"),
    "REGULATORY": (6, "REGULATORY-OTHER"),
    "PEP": (8, "PEP-OTHER"),
    "ADVERSE_MEDIA": (9, "ADVERSE-MEDIA"),
}


def classify_source(source: str | None, category: str | None = None,
                    program: str | None = None) -> tuple[int, str]:
    """Resolve a (tier, code) for a source string, with category as a fallback."""
    hay = (source or "").lower()
    for pat, tier, code in _PATTERNS:
        if pat in hay:
            return tier, code
    return _CATEGORY_DEFAULT.get((category or "").upper(), (1, "UNCLASSIFIED"))


def is_terrorism(source: str | None, program: str | None) -> bool:
    text = f"{source or ''} {program or ''}".lower()
    return any(k in text for k in _TERROR_KEYWORDS)


# --- Commercial API route buckets -------------------------------------------
# Each route screens against a set of tiers (and/or categories). `terror` is a
# special bucket resolved by program keywords in addition to Tier 3.
BUCKETS: dict[str, dict] = {
    "sanctions":          {"tiers": [1, 2], "label": "Sanctions & Export Controls"},
    "terrorists":         {"tiers": [3], "terror": True, "label": "Terrorism Lists"},
    "wanted-persons":     {"tiers": [4], "label": "Law Enforcement / Wanted Persons"},
    "debarments":         {"tiers": [5], "label": "International Debarment Lists"},
    "regulatory-actions": {"tiers": [6], "label": "Financial Regulatory Enforcement"},
    "corporates":         {"tiers": [7], "label": "Corporate Registries"},
    "pep":                {"tiers": [8], "label": "Politically Exposed Persons"},
    "adverse-media":      {"tiers": [9], "label": "Adverse Media"},
    "crypto-vasps":       {"tiers": [10], "label": "Crypto / VASP Sources"},
}
