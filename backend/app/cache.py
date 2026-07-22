# Short-lived TTL cache for hot reads; writes invalidate immediately, the TTL is only a backstop for out-of-API changes.

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import config, invalidation


class TTLCache:
    # Not functools.lru_cache: entries must expire on time AND be individually invalidatable on write.

    def __init__(self, ttl: float, max_entries: int | None = None) -> None:
        self._ttl = ttl
        self._max = max_entries
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and now < hit[0]:
                self._hits += 1
                return hit[1]
            if hit:
                del self._data[key]
            self._misses += 1
            return None

    def set(self, key: str, value: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if self._max and key not in self._data and len(self._data) >= self._max:
                # evict expired entries first, then the soonest-to-expire, to bound occupancy without an LRU list
                for k in [k for k, (exp, _) in self._data.items() if exp <= now]:
                    del self._data[k]
                while len(self._data) >= self._max:
                    del self._data[min(self._data, key=lambda k: self._data[k][0])]
            self._data[key] = (now + self._ttl, value)

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            total = self._hits + self._misses
            return {
                "entries": len(self._data),
                "hits": self._hits,
                "misses": self._misses,
                "hit_rate": round(self._hits / total, 3) if total else 0.0,
                "ttl_seconds": self._ttl,
            }


# company_id -> "active" | "suspended"
_tenant_status = TTLCache(ttl=config.TENANT_STATUS_TTL)

# exact-query fingerprint -> (matches, candidate metadata); key embeds db.watchlist_version() so a refresh never hits stale entries
_screen_matches = TTLCache(ttl=config.SCREEN_CACHE_TTL, max_entries=config.SCREEN_CACHE_MAX)


def register_invalidation_handlers() -> None:
    # called on import so no worker can forget to subscribe; re-callable because tests reset the bus
    invalidation.subscribe(invalidation.TENANT_STATUS, _tenant_status.invalidate)


register_invalidation_handlers()


def tenant_status(company_id: str, loader: Callable[[str], str | None]) -> str | None:
    # loader is injected (not imported) so this module stays free of db.py, which imports cache — avoids a circular import
    cached = _tenant_status.get(company_id)
    if cached is not None:
        return cached
    status = loader(company_id)
    if status is not None:
        _tenant_status.set(company_id, status)
    return status


def invalidate_tenant_status(company_id: str) -> None:
    # local only; reaching other workers is db.set_company_status's job via the outbox event inside its write transaction
    _tenant_status.invalidate(company_id)


def tenant_status_stats() -> dict:
    return _tenant_status.stats()


def screen_matches_get(key: str) -> Any | None:
    """Cached match set for an exact screening fingerprint, or None."""
    if config.SCREEN_CACHE_TTL <= 0:
        return None
    return _screen_matches.get(key)


def screen_matches_set(key: str, value: Any) -> None:
    if config.SCREEN_CACHE_TTL <= 0:
        return
    _screen_matches.set(key, value)


def screen_matches_stats() -> dict:
    return _screen_matches.stats()


def clear_all() -> None:
    """Reset every cache. For tests and for a full config reload."""
    _tenant_status.clear()
    _screen_matches.clear()
