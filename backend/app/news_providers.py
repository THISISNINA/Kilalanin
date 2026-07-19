"""
Pluggable news-provider layer for the adverse-media module.

A provider takes a subject name + limit and returns a list of normalized article
dicts:

    {title, url, source, publisher_url, published, provider}

Providers are tried in a configured chain (`build_chain()`); the first that
returns results wins, and the media orchestrator records which provider served.
Free tiers (GDELT, Google News RSS) are always available; paid tiers (NewsAPI,
Bing News) are enabled by `NEWS_PROVIDER` + `NEWS_API_KEY` and give direct
publisher URLs at scale without the free-tier rate limits.

To add a provider: subclass `NewsProvider`, implement `search()`, and register
it in `build_chain()`.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree as ET

from . import config

log = logging.getLogger("kilalanin.news")

_UA = {"User-Agent": "Mozilla/5.0 (compatible; Kilalanin-Screening/1.0)"}
# Terms that bias the search toward adverse coverage.
ADVERSE_TERMS = 'fraud OR "money laundering" OR sanctions OR corruption OR investigation'


def _get(url: str, timeout: int = 20, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, headers={**_UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


class NewsProvider:
    key = "base"
    label = "Base"          # human label shown in the UI status
    needs_key = False

    def available(self) -> bool:
        return True

    def search(self, name: str, limit: int) -> list[dict]:  # pragma: no cover - abstract
        raise NotImplementedError


# --- Free tier: GDELT (direct publisher URLs, rate-limited) ------------------
class GdeltProvider(NewsProvider):
    key = "gdelt"
    label = "GDELT global crawler"
    _URL = ("https://api.gdeltproject.org/api/v2/doc/doc?query={q}"
            "&mode=artlist&maxrecords={n}&format=json&sort=datedesc")

    def search(self, name: str, limit: int, retries: int = 2) -> list[dict]:
        q = urllib.parse.quote(f'"{name}" ({ADVERSE_TERMS})')
        url = self._URL.format(q=q, n=limit)
        for attempt in range(retries + 1):
            try:
                body = _get(url)
                if not body.strip().startswith(b"{"):
                    return []
                arts = json.loads(body).get("articles", [])
                return [{
                    "title": (a.get("title") or "").strip(),
                    "url": a.get("url") or "",
                    "source": a.get("domain") or "news",
                    "publisher_url": ("https://" + a["domain"]) if a.get("domain") else None,
                    "published": _fmt_date(a.get("seendate")),
                    "provider": self.key,
                } for a in arts if a.get("title")]
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                log.info("GDELT unavailable (%s)", e.code)
                return []
            except Exception as exc:  # noqa: BLE001
                log.info("GDELT error: %s", exc)
                return []
        return []


# --- Free tier: Google News RSS (publisher name + homepage) -----------------
class GoogleRssProvider(NewsProvider):
    key = "rss"
    label = "Google News RSS fallback"
    _URL = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"

    def search(self, name: str, limit: int) -> list[dict]:
        q = urllib.parse.quote(f'"{name}" {ADVERSE_TERMS}')
        try:
            root = ET.fromstring(_get(self._URL.format(q=q)))
        except Exception as exc:  # noqa: BLE001
            log.warning("RSS fetch failed: %s", exc)
            return []
        out = []
        for it in root.findall(".//item")[:limit]:
            src = it.find("{*}source")
            title = (it.findtext("title") or "").strip()
            if not title:
                continue
            out.append({
                "title": title,
                "url": (it.findtext("link") or "").strip(),
                "source": (src.text.strip() if src is not None and src.text else "News"),
                "publisher_url": (src.get("url") if src is not None else None),
                "published": (it.findtext("pubDate") or "").strip(),
                "provider": self.key,
            })
        return out


# --- Paid tier: NewsAPI.org (direct URLs, no rate-limit at scale) ------------
class NewsApiProvider(NewsProvider):
    key = "newsapi"
    label = "NewsAPI (paid)"
    needs_key = True
    _URL = ("https://newsapi.org/v2/everything?q={q}&language=en"
            "&sortBy=publishedAt&pageSize={n}")

    def available(self) -> bool:
        return bool(config.NEWS_API_KEY)

    def search(self, name: str, limit: int) -> list[dict]:
        if not self.available():
            return []
        q = urllib.parse.quote(f'"{name}" AND ({ADVERSE_TERMS})')
        url = self._URL.format(q=q, n=limit)
        try:
            data = json.loads(_get(url, headers={"X-Api-Key": config.NEWS_API_KEY}))
        except Exception as exc:  # noqa: BLE001
            log.warning("NewsAPI error: %s", exc)
            return []
        out = []
        for a in data.get("articles", [])[:limit]:
            if not a.get("title"):
                continue
            src = (a.get("source") or {}).get("name") or "news"
            out.append({
                "title": a["title"].strip(),
                "url": a.get("url") or "",
                "source": src,
                "publisher_url": a.get("url"),
                "published": (a.get("publishedAt") or "")[:10],
                "provider": self.key,
            })
        return out


# --- Paid tier: Bing News Search --------------------------------------------
class BingNewsProvider(NewsProvider):
    key = "bing"
    label = "Bing News (paid)"
    needs_key = True
    _URL = ("https://api.bing.microsoft.com/v7.0/news/search?q={q}"
            "&count={n}&sortBy=Date&mkt=en-US")

    def available(self) -> bool:
        return bool(config.NEWS_API_KEY)

    def search(self, name: str, limit: int) -> list[dict]:
        if not self.available():
            return []
        q = urllib.parse.quote(f'"{name}" ({ADVERSE_TERMS})')
        url = self._URL.format(q=q, n=limit)
        try:
            data = json.loads(_get(url, headers={"Ocp-Apim-Subscription-Key": config.NEWS_API_KEY}))
        except Exception as exc:  # noqa: BLE001
            log.warning("Bing News error: %s", exc)
            return []
        out = []
        for a in data.get("value", [])[:limit]:
            if not a.get("name"):
                continue
            prov = (a.get("provider") or [{}])[0].get("name") or "news"
            out.append({
                "title": a["name"].strip(),
                "url": a.get("url") or "",
                "source": prov,
                "publisher_url": a.get("url"),
                "published": (a.get("datePublished") or "")[:10],
                "provider": self.key,
            })
        return out


_ALL = {p.key: p for p in [GdeltProvider(), GoogleRssProvider(), NewsApiProvider(), BingNewsProvider()]}
_FREE_FALLBACK = ["gdelt", "rss"]


def build_chain() -> list[NewsProvider]:
    """Resolve the provider chain from NEWS_PROVIDER config.

    "auto" -> [gdelt, rss]; "newsapi"/"bing" -> [<paid>, gdelt, rss];
    "gdelt"/"rss" -> single free provider. Unavailable providers (missing key)
    are dropped so the chain always falls through to a working free tier.
    """
    sel = config.NEWS_PROVIDER
    if sel in ("newsapi", "bing"):
        order = [sel, *_FREE_FALLBACK]
    elif sel in ("gdelt", "rss"):
        order = [sel]
    else:  # auto / unknown
        order = _FREE_FALLBACK
    chain = [_ALL[k] for k in order if k in _ALL and _ALL[k].available()]
    return chain or [_ALL["rss"]]


def _fmt_date(s: str | None) -> str:
    if not s or len(s) < 8:
        return ""
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
