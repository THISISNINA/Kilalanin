"""
General web-search layer for the Google Search screening tab.

Queries Google News RSS for the subject, biased toward adverse-media coverage
(the same ADVERSE_TERMS bias `news_providers.py` uses for its provider chain)
so the tab surfaces fraud/sanctions/laundering-relevant hits instead of
unrelated bios, directories or human-interest pieces. Results are normalized
to {title, url, snippet, domain, source, published}. When the network is
unavailable the module returns a small, clearly-labelled mock set so the tab
always renders during offline demos.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
import urllib.request
from html import unescape
from xml.etree import ElementTree as ET

from .news_providers import ADVERSE_TERMS

log = logging.getLogger("kilalanin.websearch")

_UA = {"User-Agent": "Mozilla/5.0 (compatible; Kilalanin-Screening/1.0)"}
_RSS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
_TAG_RE = re.compile(r"<[^>]+>")


def _domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:  # noqa: BLE001
        return ""


def _clean(text: str) -> str:
    return unescape(_TAG_RE.sub("", text or "")).strip()


def _mock(name: str, limit: int) -> list[dict]:
    """Deterministic placeholder results for offline demos — adverse-media flavored, matching the live query bias."""
    seeds = [
        ("{n} referenced in regulatory enforcement roundup", "Compliance Wire", "compliancewire.example",
         "A sector enforcement digest references {n} in passing; no direct allegation is made in the source."),
        ("Investigation update mentions {n} among reviewed parties", "Regional Herald", "regionalherald.example",
         "An ongoing fraud investigation report lists {n} among parties reviewed; no finding of wrongdoing is asserted."),
        ("{n} named in sanctions-adjacent corporate filing dispute", "Business Wire", "businesswire.com",
         "A filing dispute referencing sanctions exposure names {n}; the source asserts no wrongdoing."),
        ("Anti-money-laundering audit cites {n} as a reviewed counterparty", "Financial Crime Monitor", "fincrimemonitor.example",
         "A routine AML audit lists {n} among counterparties reviewed for the period; no adverse finding is recorded."),
        ("Corruption-probe coverage briefly names {n}", "Global Compliance Desk", "globalcompliancedesk.example",
         "Coverage of a wider corruption probe briefly names {n} in a list of reviewed entities; no charges are described."),
    ]
    out = []
    for i, (t, src, dom, snip) in enumerate(seeds[:limit]):
        out.append({
            "title": t.format(n=name),
            "url": f"https://{dom}/search?q={urllib.parse.quote(name)}",
            "snippet": snip.format(n=name),
            "domain": dom,
            "source": src,
            "published": "",
            "mock": True,
        })
    return out


def google_search(name: str, *, limit: int = 8, timeout: int = 15) -> dict:
    """Return {query, results[], live}. Falls back to mock results if offline."""
    q = urllib.parse.quote(f'"{name}" {ADVERSE_TERMS}')
    url = _RSS.format(q=q)
    try:
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            root = ET.fromstring(resp.read())
    except Exception as exc:  # noqa: BLE001
        log.info("Web search offline (%s) — serving mock results", exc)
        return {"query": name, "results": _mock(name, limit), "live": False}

    results = []
    for it in root.findall(".//item")[:limit]:
        title = _clean(it.findtext("title") or "")
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        src_el = it.find("{*}source")
        source = (src_el.text.strip() if src_el is not None and src_el.text else _domain(link) or "News")
        dom = _domain(link)
        # Google News RSS links are redirect stubs on news.google.com — surface the actual publisher instead
        if dom in ("", "news.google.com"):
            src_url = src_el.get("url") if src_el is not None else None
            dom = _domain(src_url) if src_url else source
        results.append({
            "title": title,
            "url": link,
            "snippet": _clean(it.findtext("description") or "")[:320] or title,
            "domain": dom,
            "source": source,
            "published": (it.findtext("pubDate") or "").strip(),
            "mock": False,
        })
    if not results:
        return {"query": name, "results": _mock(name, limit), "live": False}
    return {"query": name, "results": results, "live": True}
