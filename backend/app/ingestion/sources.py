"""
Registry of the government / IGO sanctions sources the API orchestrates.

Each entry describes where the list is published and how it is normalized. URLs
are the real, public endpoints; the scheduler downloads them hourly when live
ingestion is enabled (KILALA_LIVE_INGESTION=1). Offline, the seed loader
provides a representative sample so every module is exercisable end-to-end.

The target corpus is 68,000+ entities aggregated across all SANCTIONS sources.
PEP, CRIMINAL, ADVERSE_MEDIA and REGULATORY are handled on-demand at screen
time (real-time AI detection / API lookups), not bulk-downloaded here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Source:
    key: str
    name: str
    category: str          # SANCTIONS
    url: str
    fmt: str               # sdn_csv | eu_xml | un_xml | generic_csv | consolidated_json
    jurisdiction: str


# --- SANCTIONS: scheduled bulk sources --------------------------------------
# `fmt` maps to a parser in parsers.REGISTRY. Sources whose fmt is not in the
# registry are treated as registered-but-unimplemented (the fail-safe ingest
# logs them as "partial" and never touches the cache).
SANCTIONS_SOURCES: list[Source] = [
    # OFAC migrated its bulk exports to the sanctionslistservice host in 2024;
    # the legacy treasury.gov/ofac/downloads/*.csv paths still mirror it.
    Source("ofac_sdn", "OFAC SDN", "SANCTIONS",
           "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV", "sdn_csv", "US"),
    Source("ofac_consolidated", "OFAC Consolidated", "SANCTIONS",
           "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/CONS_PRIM.CSV", "cons_csv", "US"),
    Source("un_sc", "UN Security Council", "SANCTIONS",
           "https://scsanctions.un.org/resources/xml/en/consolidated.xml", "un_xml", "UN"),
    Source("uk_ofsi", "UK Sanctions List (OFSI)", "SANCTIONS",
           "https://ofsistorage.blob.core.windows.net/publishlive/2022format/ConList.csv", "ofsi_csv", "GB"),
    # US CSL aggregates BIS Entity List, Denied Persons, Unverified List AND
    # re-exports EU / UN / UK / OFAC — broad coverage in one reachable feed.
    Source("us_csl", "US Consolidated Screening List", "SANCTIONS",
           "https://data.trade.gov/downloadable_consolidated_screening_list/v1/consolidated.json", "csl_json", "US"),
    # EU direct feed is token-gated (403 for anonymous); coverage comes via CSL.
    Source("eu_consolidated", "EU Consolidated", "SANCTIONS",
           "https://webgate.ec.europa.eu/fsd/fsf/public/files/csvFullSanctionsList_1_1/content", "eu_xml", "EU"),
    Source("ch_seco", "Switzerland SECO", "SANCTIONS",
           "https://www.sesam.search.admin.ch/sesam-search-web/pages/downloadXmlGesamtliste.xhtml?lang=en", "seco_xml", "CH"),
    Source("fr_tresor", "France Tresor", "SANCTIONS",
           "https://gels-avoirs.dgtresor.gouv.fr/ApiPublic/api/v1/publication/derniere-publication-fichier-json", "fr_json", "FR"),
    Source("ca_sema", "Canada SEMA", "SANCTIONS",
           "https://www.international.gc.ca/world-monde/assets/office_docs/international_relations-relations_internationales/sanctions/sema-lmes.xml", "sema_xml", "CA"),
    Source("au_dfat", "Australia DFAT", "SANCTIONS",
           "https://www.dfat.gov.au/sites/default/files/regulation8_consolidated.xlsx", "dfat_xlsx", "AU"),
    Source("nz_mfat", "New Zealand MFAT", "SANCTIONS",
           "https://www.police.govt.nz/sites/default/files/publications/designated-entities-consolidated-list.csv", "nz_csv", "NZ"),
    # UAE Local Terrorist List (Federal Law No. 7 of 2014), via OpenSanctions'
    # machine-readable mirror of the official Executive Office list.
    Source("uae_local", "UAE Local List", "SANCTIONS",
           "https://data.opensanctions.org/datasets/latest/ae_local_terrorists/targets.simple.csv", "uae_local", "AE"),
]

# Criminal lists are bulk-refreshed into the same local cache (category CRIMINAL).
CRIMINAL_SOURCES: list[Source] = [
    Source("fbi_wanted", "FBI Most Wanted", "CRIMINAL",
           "https://api.fbi.gov/wanted/v1/list", "fbi_json", "US"),
]

# Everything the daily worker attempts to refresh into the local cache.
BULK_SOURCES: list[Source] = SANCTIONS_SOURCES + CRIMINAL_SOURCES

# US Consolidated Screening List sub-lists split out on ingest.
US_CSL_SUBLISTS = ["Entity List", "Denied Persons List", "Unverified List"]

# 87+ regulator domains for targeted regulatory-watchlist search workers.
REGULATOR_DOMAINS = [
    "finra.org", "sec.gov", "fca.org.uk", "asic.gov.au", "justice.gov", "oig.hhs.gov",
    "sam.gov", "worldbank.org", "cftc.gov", "occ.gov", "federalreserve.gov", "fdic.gov",
    "esma.europa.eu", "bafin.de", "amf-france.org", "consob.it", "cnmv.es", "finma.ch",
    "mas.gov.sg", "sfc.hk", "jfsa.go.jp", "fsc.gov.tw", "sebi.gov.in", "fsca.co.za",
    "cvm.gov.br", "osfi-bsif.gc.ca", "fintrac-canafe.gc.ca", "austrac.gov.au", "dfsa.ae",
    # ...70+ additional regulator domains across EU, Asia, MEA, Americas
]

# News API providers for adverse-media search (keys supplied via env).
NEWS_PROVIDERS = ["newsapi.org", "gdeltproject.org", "gnews.io"]

# Adverse-media AI risk taxonomy (15+ categories).
ADVERSE_MEDIA_CATEGORIES = [
    "financial_crime", "fraud", "money_laundering", "terrorism", "terrorist_financing",
    "corruption", "bribery", "tax_evasion", "sanctions_evasion", "organized_crime",
    "trafficking", "cybercrime", "market_abuse", "environmental_crime", "regulatory_breach",
    "violent_crime",
]
