"""Registry of the government/IGO sanctions sources the API orchestrates; URLs are the real public endpoints, polled hourly when KILALA_LIVE_INGESTION=1 (offline, the seed loader provides a representative sample). PEP, CRIMINAL, ADVERSE_MEDIA and REGULATORY are handled on-demand at screen time, not bulk-downloaded here."""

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


# `fmt` maps to a parser in parsers.REGISTRY; a source whose fmt has no registered parser is treated as registered-but-unimplemented (logged "partial", cache untouched).
SANCTIONS_SOURCES: list[Source] = [
    # OFAC migrated its bulk exports to the sanctionslistservice host in 2024; legacy treasury.gov/ofac/downloads/*.csv paths still mirror it.
    Source("ofac_sdn", "OFAC SDN", "SANCTIONS",
           "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV", "sdn_csv", "US"),
    Source("ofac_consolidated", "OFAC Consolidated", "SANCTIONS",
           "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/CONS_PRIM.CSV", "cons_csv", "US"),
    Source("un_sc", "UN Security Council", "SANCTIONS",
           "https://scsanctions.un.org/resources/xml/en/consolidated.xml", "un_xml", "UN"),
    Source("uk_ofsi", "UK Sanctions List (OFSI)", "SANCTIONS",
           "https://ofsistorage.blob.core.windows.net/publishlive/2022format/ConList.csv", "ofsi_csv", "GB"),
    # US CSL aggregates BIS Entity List, Denied Persons, Unverified List AND re-exports EU/UN/UK/OFAC — broad coverage in one reachable feed.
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
    # NZ Police retired the stable un-dated CSV in favour of a dated .xlsx (filename changes
    # on every republish, e.g. "designated-entities-14-july-2026.xlsx") with no stable-URL
    # alias — this needs bumping to the current filename from
    # https://police.govt.nz/about-us/publication/designated-terrorist-entities when sync
    # starts 404ing again.
    Source("nz_mfat", "New Zealand MFAT", "SANCTIONS",
           "https://www.police.govt.nz/sites/default/files/publications/designated-entities-14-july-2026.xlsx",
           "nz_xlsx", "NZ"),
    # UAE Local Terrorist List (Federal Law No. 7 of 2014), via OpenSanctions' machine-readable mirror of the official Executive Office list.
    Source("uae_local", "UAE Local List", "SANCTIONS",
           "https://data.opensanctions.org/datasets/latest/ae_local_terrorists/targets.simple.csv", "uae_local", "AE"),
]

CRIMINAL_SOURCES: list[Source] = [
    Source("fbi_wanted", "FBI Most Wanted", "CRIMINAL",
           "https://api.fbi.gov/wanted/v1/list", "fbi_json", "US"),
]

BULK_SOURCES: list[Source] = SANCTIONS_SOURCES + CRIMINAL_SOURCES

US_CSL_SUBLISTS = ["Entity List", "Denied Persons List", "Unverified List"]

REGULATOR_DOMAINS = [
    "finra.org", "sec.gov", "fca.org.uk", "asic.gov.au", "justice.gov", "oig.hhs.gov",
    "sam.gov", "worldbank.org", "cftc.gov", "occ.gov", "federalreserve.gov", "fdic.gov",
    "esma.europa.eu", "bafin.de", "amf-france.org", "consob.it", "cnmv.es", "finma.ch",
    "mas.gov.sg", "sfc.hk", "jfsa.go.jp", "fsc.gov.tw", "sebi.gov.in", "fsca.co.za",
    "cvm.gov.br", "osfi-bsif.gc.ca", "fintrac-canafe.gc.ca", "austrac.gov.au", "dfsa.ae",
    # ...70+ additional regulator domains across EU, Asia, MEA, Americas
]

NEWS_PROVIDERS = ["newsapi.org", "gdeltproject.org", "gnews.io"]

ADVERSE_MEDIA_CATEGORIES = [
    "financial_crime", "fraud", "money_laundering", "terrorism", "terrorist_financing",
    "corruption", "bribery", "tax_evasion", "sanctions_evasion", "organized_crime",
    "trafficking", "cybercrime", "market_abuse", "environmental_crime", "regulatory_breach",
    "violent_crime",
]
