"""Cross-process cache invalidation via a SQLite outbox table — not Redis, since every worker already shares this single-host durable database; an AUTOINCREMENT id cursor (not a timestamp) avoids dropping same-second events, and a missed event is survivable because it's layered on cache.py's TTL, never a correctness dependency."""

from __future__ import annotations

import logging
import os
import threading
from typing import Callable

from . import config

log = logging.getLogger("kilalanin.invalidation")

TENANT_STATUS = "tenant_status"

# Diagnostics only — events are NOT filtered by origin; applying your own published event is a no-op on an already-dropped key.
ORIGIN = str(os.getpid())

_handlers: dict[str, list[Callable[[str], None]]] = {}
_state_lock = threading.Lock()
_cursor = 0
_thread: threading.Thread | None = None
_stop = threading.Event()


def publish(conn, channel: str, key: str) -> None:
    """Queue an invalidation for every OTHER worker, on the caller's connection so the event commits in the same transaction as the write it describes."""
    conn.execute(
        "INSERT INTO cache_invalidations (channel, key, origin) VALUES (?,?,?)",
        (channel, key, ORIGIN),
    )


def subscribe(channel: str, handler: Callable[[str], None]) -> None:
    """Register `handler(key)` to run when another worker invalidates `key`. Handlers must be idempotent and cheap."""
    with _state_lock:
        _handlers.setdefault(channel, []).append(handler)


def resync(conn) -> int:
    """Fast-forward this worker's cursor to the tail without dispatching (a fresh worker's cache is empty, so there's nothing to invalidate)."""
    global _cursor
    row = conn.execute("SELECT MAX(id) AS tail FROM cache_invalidations").fetchone()
    with _state_lock:
        _cursor = (row["tail"] or 0) if row else 0
        return _cursor


def poll_once(conn) -> int:
    """Dispatch every event newer than the cursor. Returns how many ran. Separated from the polling thread so tests can drive it directly."""
    global _cursor
    with _state_lock:
        start = _cursor
        handlers = {ch: list(hs) for ch, hs in _handlers.items()}

    rows = conn.execute(
        "SELECT id, channel, key FROM cache_invalidations WHERE id > ? ORDER BY id",
        (start,),
    ).fetchall()

    seen = start
    n = 0
    for r in rows:
        for handler in handlers.get(r["channel"], ()):
            try:
                handler(r["key"])
            except Exception:
                # One bad handler must not stall the cursor — everything behind it would stop being delivered.
                log.exception(
                    "invalidation handler failed (channel=%s key=%s)", r["channel"], r["key"]
                )
        seen = r["id"]
        n += 1

    with _state_lock:
        _cursor = max(_cursor, seen)  # only ever move forward — a concurrent resync() may have jumped ahead
    return n


def prune(conn, retention_seconds: int) -> int:
    """Delete events past the retention window. Safe: a worker stalled longer than that has a cache whose entries all expired already."""
    cur = conn.execute(
        "DELETE FROM cache_invalidations WHERE created_at < datetime('now', ?)",
        (f"-{int(retention_seconds)} seconds",),
    )
    conn.commit()
    return cur.rowcount or 0


def _listen(connect_factory: Callable[[], object], interval: float, retention: int) -> None:
    last_prune = 0.0
    ticks = 0
    # wait() returns True the moment stop() fires, so shutdown is immediate rather than up to `interval` late.
    while not _stop.wait(interval):
        ticks += 1
        try:
            conn = connect_factory()
            try:
                poll_once(conn)
                # Every worker reaps (redundant but self-healing — no leader election); spaced at half the retention window.
                if ticks * interval - last_prune >= retention / 2:
                    prune(conn, retention)
                    last_prune = ticks * interval
            finally:
                conn.close()
        except Exception:
            # Never let the loop die: a silent exit degrades the tenant cutoff back to the bare TTL with nothing logged.
            log.exception("cache invalidation poll failed — retrying next tick")


def start(connect_factory: Callable[[], object]) -> bool:
    """Begin listening for sibling workers' invalidations. Idempotent. `connect_factory` is injected (db.connect) so this module never imports db."""
    global _thread
    if not config.CACHE_SYNC_ENABLED:
        log.info("Cache sync disabled — invalidation bounded by TTL (%.0fs)",
                 config.TENANT_STATUS_TTL)
        return False
    with _state_lock:
        if _thread is not None and _thread.is_alive():
            return False
    conn = connect_factory()
    try:
        tail = resync(conn)
    finally:
        conn.close()
    _stop.clear()
    thread = threading.Thread(
        target=_listen,
        args=(connect_factory, config.CACHE_POLL_INTERVAL, config.CACHE_EVENT_RETENTION_SECONDS),
        name="cache-invalidation",
        daemon=True,  # must never hold up interpreter shutdown
    )
    with _state_lock:
        _thread = thread
    thread.start()
    log.info("Cache invalidation listener started (pid=%s, poll=%.1fs, cursor=%d)",
             ORIGIN, config.CACHE_POLL_INTERVAL, tail)
    return True


def stop(timeout: float = 2.0) -> None:
    """Stop the listener. Safe to call when it was never started."""
    global _thread
    _stop.set()
    with _state_lock:
        thread = _thread
        _thread = None
    if thread is not None:
        thread.join(timeout=timeout)


def reset_for_tests() -> None:
    """Drop all listener state — handlers, cursor, thread."""
    global _cursor
    stop()
    with _state_lock:
        _handlers.clear()
        _cursor = 0
    _stop.clear()
