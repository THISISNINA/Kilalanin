# Direct links to official sanction/watchlist sources so an analyst can open the authoritative profile behind a match.

from __future__ import annotations

# matched against a lower-cased `source` string via substring test, longest (most specific) key first
_SOURCE_LINKS = {
    "ofac": "https://sanctionssearch.ofac.treas.gov/",
    "eu consolidated": "https://www.sanctionsmap.eu/#/main",
    "eu ": "https://www.sanctionsmap.eu/#/main",
    "un security council": "https://www.un.org/securitycouncil/sanctions/information",
    "uk ofsi": "https://www.gov.uk/government/publications/financial-sanctions-consolidated-list-of-targets",
    "bis entity list": "https://www.bis.doc.gov/index.php/policy-guidance/lists-of-parties-of-concern/entity-list",
    "us consolidated screening list": "https://www.trade.gov/consolidated-screening-list",
    "canada sema": "https://www.international.gc.ca/world-monde/international_relations-relations_internationales/sanctions/consolidated-consolide.aspx",
    "australia dfat": "https://www.dfat.gov.au/international-relations/security/sanctions/consolidated-list",
    "fbi": "https://www.fbi.gov/wanted",
    "sec": "https://www.sec.gov/litigations/litreleases",
    "fca": "https://www.fca.org.uk/consumers/warning-list-unauthorised-firms",
}


def source_url(source: str | None, listing_ref: str | None = None) -> str | None:
    """Best-effort authoritative link for a watchlist `source`."""
    if not source:
        return None
    s = source.lower()
    # Longest key match wins so "us consolidated screening list" beats "us ".
    for key in sorted(_SOURCE_LINKS, key=len, reverse=True):
        if key in s:
            return _SOURCE_LINKS[key]
    return None
