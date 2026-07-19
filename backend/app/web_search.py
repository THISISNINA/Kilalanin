"""
General web-search layer for the Google Search screening tab.

Queries Google News RSS for the subject (general coverage, not adverse-biased)
and normalizes results to {title, url, snippet, domain, source, published}. When
the network is unavailable the module returns a small, clearly-labelled mock set
so the tab always renders during offline demos.

This is distinct from `news_providers.py`, which is tuned for adverse-media
sourcing (it appends fraud/laundering/sanctions terms to the query).
"""

from __future__ import annotations

import logging
import re
import urllib.parse
import urllib.request
from html import unescape
from xml.etree import ElementTree as ET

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
    """Deterministic placeholder results for offline demos."""
    seeds = [
        ("{n} named in corporate filing review", "Business Wire", "businesswire.com",
         "A routine registry review references {n} in connection with a corporate filing. No adverse findings are asserted in the source."),
        ("Profile: who is {n}?", "Wikipedia", "en.wikipedia.org",
         "Open-encyclopedia background entry for {n}, including career summary and public roles."),
        ("{n} — public records and business associations", "OpenCorporates", "opencorporates.com",
         "Aggregated corporate-registry records mentioning {n} across multiple jurisdictions."),
        ("Local outlet covers community event featuring {n}", "Regional Herald", "regionalherald.example",
         "Human-interest coverage mentioning {n}; not adverse in nature."),
        ("{n} listed in conference speaker directory", "EventHub", "eventhub.example",
         "Directory listing showing {n} as a scheduled speaker at an industry event."),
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
    q = urllib.parse.quote(f'"{name}"')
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
        # Google News RSS links are redirect stubs on news.google.com — surface
        # the actual publisher (from <source>) as the domain label instead.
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
