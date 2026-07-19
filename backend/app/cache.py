"""
Short-lived TTL cache for hot, read-mostly lookups.

Today this backs exactly one thing: the tenant suspension check in
deps.require_active, which runs on EVERY authenticated request and was issuing a
SQLite read each time. During a batch screening burst that is thousands of
redundant reads of a row that changes maybe once a month.

Correctness model — why a stale cache is safe here:
  * Writes invalidate. db.set_company_status() drops the key as part of the
    write, so a System Admin's suspend cuts every live session on the next
    request, without waiting out the TTL.
  * The TTL is a backstop, not the mechanism. It only bounds staleness for
    changes made OUTSIDE the API (direct SQL, a restore).
  * It fails toward availability, never toward access: entries are only ever
    written from a successful DB read, and an unknown tenant is not cached, so a
    missing entry means "go ask the database", never "let them in".

Scope: the store is per-PROCESS, and under `uvicorn --workers N` that means N
independent copies. A suspend only drops the key on the worker that served it,
so the other workers are covered by the invalidation bus: db.set_company_status
publishes to invalidation.TENANT_STATUS in the same transaction, and every
worker's listener drops the key within CACHE_POLL_INTERVAL. See invalidation.py.

That bus is an optimization over the TTL, not a dependency of it. If it stops
(disabled, or the listener never started), the worst case is the pre-bus
behaviour — a suspend visible to sibling workers within TENANT_STATUS_TTL.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import config, invalidation


class TTLCache:
    """A small thread-safe TTL cache.

    Deliberately not functools.lru_cache: entries must expire on time AND be
    individually invalidatable on write, which lru_cache cannot express.
    """

    def __init__(self, ttl: float, max_entries: int | None = None) -> None:
        self._ttl = ttl
        self._max = max_entries
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, key: str) -> Any | None:
        """Return the live value, or None if absent/expired."""
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and now < hit[0]:
                self._hits += 1
                return hit[1]
            if hit:
                del self._data[key]  # expired
            self._misses += 1
            return None

    def set(self, key: str, value: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if self._max and key not in self._data and len(self._data) >= self._max:
                # Evict expired entries first; if still full, the soonest-to-expire
                # (i.e. oldest) entry goes. Keeps occupancy bounded without an LRU list.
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


# Tenant status: company_id -> "active" | "suspended"
_tenant_status = TTLCache(ttl=config.TENANT_STATUS_TTL)

# Screening match cache: exact-query fingerprint -> (matches, candidate metadata).
# Backs the 24-hour fast path in services.run_screening. Staleness across
# ingestion refreshes (and across worker processes) is handled by the KEY, which
# embeds db.watchlist_version() — a refreshed watchlist simply never hits the old
# entries, and the TTL ages them out. Only the tenant-agnostic scoring stage is
# cached; whitelist suppression and narratives always run per request.
_screen_matches = TTLCache(ttl=config.SCREEN_CACHE_TTL, max_entries=config.SCREEN_CACHE_MAX)


def register_invalidation_handlers() -> None:
    """Attach this process's caches to the cross-worker invalidation bus.

    A sibling worker's suspend arrives as a key on TENANT_STATUS; dropping it is
    exactly TTLCache.invalidate, so the cache IS the handler. Called on import so
    no worker can forget to subscribe; re-callable because tests reset the bus.
    """
    invalidation.subscribe(invalidation.TENANT_STATUS, _tenant_status.invalidate)


register_invalidation_handlers()


def tenant_status(company_id: str, loader: Callable[[str], str | None]) -> str | None:
    """Cached company status, reading through `loader` on a miss.

    `loader` is injected rather than imported so this module stays free of a
    db.py import — db.py imports cache to invalidate on write, and the reverse
    import would be circular.
    """
    cached = _tenant_status.get(company_id)
    if cached is not None:
        return cached
    status = loader(company_id)
    # Only cache a definite answer. An unknown tenant stays uncached so a
    # freshly-provisioned company is visible immediately.
    if status is not None:
        _tenant_status.set(company_id, status)
    return status


def invalidate_tenant_status(company_id: str) -> None:
    """Drop a tenant's cached status from THIS process — called on every status write.

    Local only. Reaching the other workers is db.set_company_status's job, via
    the outbox event it publishes inside the write transaction; this function is
    deliberately not the place for it, because a caller mid-transaction cannot
    yet know whether the write will commit.
    """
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
