"""
Cross-process cache invalidation over a SQLite outbox.

THE PROBLEM
-----------
cache.py is per-PROCESS. Under `uvicorn --workers 4`, a System Admin suspending
a tenant is handled by exactly one worker: that worker drops its cached status
immediately, and the other three keep answering require_active() from their own
memory until their TTL decays. For up to TENANT_STATUS_TTL seconds, a suspended
tenant keeps screening on 3 of 4 workers, and which one you hit is down to the
load balancer. This module closes that window to ~CACHE_POLL_INTERVAL.

WHY A TABLE AND NOT REDIS
-------------------------
Redis pub/sub is the reflexive answer and would work, but it buys nothing here
and costs a network dependency on the request path. This deployment is many
processes on ONE host — forced, because SQLite's WAL keeps its index in shared
memory and cannot span machines (see db.connect). Every worker therefore already
has the database open, already shares its page cache, and is already durable and
transactional. That is a message bus we are paying for regardless.

It also fixes a delivery gap that Redis pub/sub has and this does not: pub/sub is
fire-and-forget, so a worker that is restarting, GC-paused, or briefly
disconnected misses the message with no way to notice. A worker reading a table
by cursor cannot miss one — the row is still there when it gets back. Reach for
Redis when this stops being one host, at which point SQLite has to go too and
this module's interface (publish / subscribe) is what survives the swap.

DELIVERY MODEL
--------------
  * publish() writes a row on the CALLER'S connection, so the event commits in
    the same transaction as the write it describes. No event without the write,
    no write without the event.
  * Each worker keeps a cursor: the highest event id it has processed. A poll is
    one indexed range scan, `WHERE id > cursor`.
  * Cursors are per-process and in-memory. A restarted worker resyncs to the
    tail rather than replaying history — its cache is empty at that point, so
    there is nothing for old events to invalidate.

WHY A CURSOR ON `id` AND NOT ON `created_at`
--------------------------------------------
A timestamp marker is the obvious design and it drops events. SQLite's
datetime('now') has ONE-SECOND granularity, so two suspends in the same second
share a timestamp: a worker that processes the first and stores that timestamp
as its marker will never see the second under `created_at > marker`. Widening to
`>=` just reprocesses events forever instead. The AUTOINCREMENT id has neither
problem — it is unique, monotonic, and never reused (see schema.sql).

The id cursor is sound for a second reason worth stating: SQLite permits exactly
ONE writer at a time, so ids are assigned and committed in the same order. The
classic outbox gap — event 6 visible while event 5 is still uncommitted, so a
reader that jumps its cursor to 6 loses 5 forever — cannot occur here. On a
database with concurrent writers (Postgres), it very much can, and this cursor
would need rethinking.

WHY LOSING AN EVENT IS SURVIVABLE
---------------------------------
This is an optimization layered on cache.py's TTL, never a correctness
dependency. The worst case for any missed event is the staleness we already
shipped: TENANT_STATUS_TTL. That is what makes the reaper safe — pruning rows
older than CACHE_EVENT_RETENTION_SECONDS (600s) can only ever discard events
whose keys expired on their own ten minutes earlier.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Callable

from . import config

log = logging.getLogger("kilalanin.invalidation")

# Channels — one per logical cache. A channel's key is whatever its handlers
# expect; for TENANT_STATUS that is a company_id.
TENANT_STATUS = "tenant_status"

# Identifies the publishing worker in the outbox. Diagnostics only: events are
# NOT filtered by origin. Applying an event you published yourself is a no-op on
# an already-dropped key, and "apply everything" is a much easier rule to keep
# correct than "apply everything except mine".
ORIGIN = str(os.getpid())

_handlers: dict[str, list[Callable[[str], None]]] = {}
_state_lock = threading.Lock()
_cursor = 0
_thread: threading.Thread | None = None
_stop = threading.Event()


# --- Publish / subscribe -----------------------------------------------------

def publish(conn, channel: str, key: str) -> None:
    """Queue an invalidation for every OTHER worker, on the caller's connection.

    Takes `conn` rather than opening its own precisely so the event lands in the
    caller's transaction — that is the whole outbox guarantee, and it also keeps
    this module free of a db.py import (db imports cache, cache imports this).

    Does not touch the local cache: the caller is mid-transaction and the write
    may still roll back. Callers drop their own key after commit.
    """
    conn.execute(
        "INSERT INTO cache_invalidations (channel, key, origin) VALUES (?,?,?)",
        (channel, key, ORIGIN),
    )


def subscribe(channel: str, handler: Callable[[str], None]) -> None:
    """Register `handler(key)` to run when another worker invalidates `key`.

    Handlers must be idempotent and cheap — they run on the listener thread, one
    after another. Dropping a cache entry is both.
    """
    with _state_lock:
        _handlers.setdefault(channel, []).append(handler)


# --- Consume -----------------------------------------------------------------

def resync(conn) -> int:
    """Fast-forward this worker's cursor to the tail without dispatching.

    Called at startup: a fresh worker has an empty cache, so replaying history
    would be pure work to invalidate keys it does not have.
    """
    global _cursor
    row = conn.execute("SELECT MAX(id) AS tail FROM cache_invalidations").fetchone()
    with _state_lock:
        _cursor = (row["tail"] or 0) if row else 0
        return _cursor


def poll_once(conn) -> int:
    """Dispatch every event newer than the cursor. Returns how many ran.

    Separated from the polling thread so it can be driven directly — the tests
    step nodes one poll at a time instead of sleeping on wall-clock intervals.
    """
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
                # One bad handler must not stall the cursor: everything behind
                # this event would stop being delivered, and the failure mode of
                # a *missed* invalidation is serving suspended tenants.
                log.exception(
                    "invalidation handler failed (channel=%s key=%s)", r["channel"], r["key"]
                )
        seen = r["id"]
        n += 1

    with _state_lock:
        # Only ever move forward. A concurrent resync() may have jumped ahead.
        _cursor = max(_cursor, seen)
    return n


def prune(conn, retention_seconds: int) -> int:
    """Delete events past the retention window. Returns rows removed.

    Safe because of the TTL backstop: a worker that has been stalled longer than
    the retention window has a cache whose entries all expired long ago, so the
    events it misses had nothing left to invalidate.
    """
    cur = conn.execute(
        "DELETE FROM cache_invalidations WHERE created_at < datetime('now', ?)",
        (f"-{int(retention_seconds)} seconds",),
    )
    conn.commit()
    return cur.rowcount or 0


# --- Listener thread ---------------------------------------------------------

def _listen(connect_factory: Callable[[], object], interval: float, retention: int) -> None:
    last_prune = 0.0
    ticks = 0
    # wait() returns True the moment stop() fires, so shutdown is immediate
    # rather than up to `interval` late.
    while not _stop.wait(interval):
        ticks += 1
        try:
            conn = connect_factory()
            try:
                poll_once(conn)
                # Every worker reaps, which is redundant but self-healing: no
                # leader election, and no unbounded growth if one worker dies.
                # Spaced at half the retention window so the redundant DELETEs
                # stay far apart in time.
                if ticks * interval - last_prune >= retention / 2:
                    prune(conn, retention)
                    last_prune = ticks * interval
            finally:
                conn.close()
        except Exception:
            # Never let the loop die: a listener that exits silently degrades the
            # tenant cutoff back to the TTL with nothing in the logs to say so.
            log.exception("cache invalidation poll failed — retrying next tick")


def start(connect_factory: Callable[[], object]) -> bool:
    """Begin listening for sibling workers' invalidations. Returns True if started.

    `connect_factory` is injected (it is db.connect) so this module never imports
    db — see publish(). Idempotent: a second call is a no-op.
    """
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
