"""
Public demo mode: one shared login, one isolated in-memory workspace per visitor.

THE PROBLEM THIS SOLVES
There is a single publicly-advertised demo account. When two recruiters log in
at the same time they must not see each other's cases, burn each other's
screening quota, or wipe each other's work — and nothing a visitor does may
pollute the persistent database.

THE DESIGN
Every login to the demo account mints a session id and builds a private
in-memory SQLite workspace for it:

  * The session's connection ATTACHes the real database as `basedb`, and the
    tenant-scoped tables (screenings, matches, dispositions, audit_log, users,
    companies, settings, …) are recreated EMPTY in the in-memory `main` schema.
    SQLite resolves unqualified table names main-first, so every existing db.py
    query transparently reads/writes the session copy of tenant data while
    still reading the shared watchlist tables (entities, entity_names,
    ingestion_runs, …) from the real database. No query in db.py changes.
  * db.connect() consults a ContextVar: requests carrying a demo-session token
    are routed here (the middleware in main.py sets the ContextVar; jobs.py
    propagates it into background task workers), everything else — ingestion,
    schedulers, real tenants — keeps using the persistent database untouched.
  * Logout (or idle expiry / server restart) closes the session's connection
    and the entire workspace evaporates. The next visitor always starts from
    pristine defaults. Nothing demo-scoped ever reaches disk.

Table DDL is cloned live from the real database's sqlite_master (not from
schema.sql) so the session tables always carry the post-migration shape.

CONCURRENCY MODEL
One SQLite connection per session, shared by that visitor's parallel requests
and serialized by an RLock: db.cursor()/db.writer() "close" a proxy that merely
releases the lock. A single visitor's traffic is trivially light, so
serializing it is free — and it sidesteps SQLite shared-cache SQLITE_LOCKED
semantics entirely.

This registry is per-process. Demo mode therefore requires a single uvicorn
worker process (the default in run.sh and the Dockerfile); it is a bounded
showcase, not a scale surface — DEMO_MAX_SESSIONS caps total memory.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import config

log = logging.getLogger("kilalanin.demo")

# Tables recreated (empty) inside each session workspace. Everything NOT listed
# here resolves through to the attached real database read path — keep this
# list in sync with schema.sql when a new tenant-scoped table is added.
SESSION_TABLES = (
    "companies", "users", "settings", "whitelist", "screenings", "matches",
    "dispositions", "monitoring", "audit_log", "cache_invalidations",
)

DEMO_DISPLAY_NAME = "Demo Analyst"
DEMO_COMPANY_NAME = "Kilalanin Demo Workspace"

# Set by the HTTP middleware for requests bearing a demo-session token, and
# propagated into background job workers by jobs.submit(). db.connect() reads it.
_CURRENT_SID: ContextVar[str | None] = ContextVar("kilala_demo_sid", default=None)


class DemoQuotaExceeded(Exception):
    """Raised when a demo session tries to run more screenings than its quota.
    main.py maps it to HTTP 403; on the async task path the message surfaces
    as the task error."""

    user_facing = True  # message is written for the visitor; jobs.py may show it


class DemoSessionGone(Exception):
    """The token references a session this process no longer holds (idle-reaped,
    logged out, or the server restarted). The middleware maps it to 401 so the
    client re-logs into a fresh pristine workspace."""

    user_facing = True

    def __init__(self, sid: str | None = None) -> None:
        super().__init__("Your demo session has expired. "
                         "Please log in again for a fresh workspace.")
        self.sid = sid


@dataclass
class _Session:
    sid: str
    company_id: str
    email: str
    conn: sqlite3.Connection
    lock: threading.RLock = field(default_factory=threading.RLock)
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)


_SESSIONS: dict[str, _Session] = {}
_REG_LOCK = threading.Lock()
_last_sweep = 0.0


class _ConnProxy:
    """Hands db.cursor()/db.writer() what looks like a fresh connection while
    actually borrowing the session's single long-lived one. close() releases
    the borrow instead of closing the connection, and defensively rolls back
    any transaction a buggy caller left open so the next borrower starts clean.
    """

    __slots__ = ("_conn", "_lock", "_released")

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        lock.acquire()
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_lock", lock)
        object.__setattr__(self, "_released", False)

    def close(self) -> None:
        if object.__getattribute__(self, "_released"):
            return
        object.__setattr__(self, "_released", True)
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
        finally:
            self._lock.release()

    def __getattr__(self, name):  # noqa: ANN001, ANN204 — pure delegation
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value) -> None:  # noqa: ANN001
        setattr(object.__getattribute__(self, "_conn"), name, value)


# --- Context routing (used by db.connect / main.py middleware / jobs.py) -----

def current_session_id() -> str | None:
    return _CURRENT_SID.get()


def set_current(sid: str | None):  # noqa: ANN201 — contextvars.Token
    return _CURRENT_SID.set(sid)


def reset_current(token) -> None:  # noqa: ANN001
    _CURRENT_SID.reset(token)


def active() -> bool:
    return _CURRENT_SID.get() is not None


def session_connection() -> sqlite3.Connection:
    """The db.connect() hook: borrow the current request's session connection."""
    sid = _CURRENT_SID.get()
    if sid is None:
        raise RuntimeError("session_connection() called outside a demo session context")
    with _REG_LOCK:
        sess = _SESSIONS.get(sid)
    if sess is None:
        raise DemoSessionGone(sid)
    return _ConnProxy(sess.conn, sess.lock)


# --- Session lifecycle --------------------------------------------------------

def _build_workspace(conn: sqlite3.Connection, company_id: str, email: str) -> None:
    """Attach the real DB, shadow the tenant tables in-memory, seed defaults."""
    conn.execute("ATTACH DATABASE ? AS basedb", (config.DB_PATH,))
    # Clone the LIVE table shapes (post-migration, unlike schema.sql) plus their
    # indexes; sql IS NULL filters out implicit sqlite_autoindex entries.
    ddl = conn.execute(
        """SELECT sql FROM basedb.sqlite_master
            WHERE tbl_name IN ({}) AND sql IS NOT NULL
            ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END""".format(
            ",".join("?" * len(SESSION_TABLES))
        ),
        SESSION_TABLES,
    ).fetchall()
    for (stmt,) in ddl:
        conn.execute(stmt)

    conn.execute(
        "INSERT INTO companies (id, name, code, admin_email, status) VALUES (?,?,?,?, 'active')",
        (company_id, DEMO_COMPANY_NAME, company_id, email),
    )
    # password_hash '!' can never verify — demo auth happens against the
    # environment credentials in auth.py, never against this row.
    conn.execute(
        """INSERT INTO users (email, display_name, company, company_id, status,
                              password_hash, role)
           VALUES (?,?,?,?, 'active', '!', 'admin')""",
        (email, DEMO_DISPLAY_NAME, DEMO_COMPANY_NAME, company_id),
    )
    row = config.default_settings_row()
    conn.execute(
        """INSERT INTO settings
             (org_id, default_threshold, category_weights, level_thresholds,
              enabled_modules, regulatory_scope)
           VALUES (:org_id, :default_threshold, :category_weights,
                   :level_thresholds, :enabled_modules, :regulatory_scope)""",
        row,
    )
    conn.commit()


def create_session() -> dict:
    """Mint an isolated workspace for one demo login. Returns identity claims
    for the token: {sid, company_id, email, display_name, company_name}."""
    sweep()
    sid = secrets.token_hex(16)
    company_id = f"DEMO-{sid[:10].upper()}"
    email = (config.DEMO_EMAIL or "demo@kilalanin.io").lower().strip()

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        _build_workspace(conn, company_id, email)
    except BaseException:
        conn.close()
        raise

    sess = _Session(sid=sid, company_id=company_id, email=email, conn=conn)
    with _REG_LOCK:
        # Bound memory: past the cap, the longest-idle visitor is evicted.
        while len(_SESSIONS) >= config.DEMO_MAX_SESSIONS:
            oldest = min(_SESSIONS.values(), key=lambda s: s.last_seen)
            _SESSIONS.pop(oldest.sid, None)
            _close(oldest, reason="capacity")
        _SESSIONS[sid] = sess
    log.info("Demo session %s… opened (workspace %s, %d live)",
             sid[:8], company_id, len(_SESSIONS))
    return {
        "sid": sid,
        "company_id": company_id,
        "email": email,
        "display_name": DEMO_DISPLAY_NAME,
        "company_name": DEMO_COMPANY_NAME,
    }


def _close(sess: _Session, reason: str) -> None:
    # Take the session lock so we never close under a request mid-query.
    with sess.lock:
        try:
            sess.conn.close()
        except Exception:  # noqa: BLE001
            pass
    log.info("Demo session %s… closed (%s)", sess.sid[:8], reason)


def close_session(sid: str) -> bool:
    """Logout: destroy this visitor's workspace. True if it existed."""
    with _REG_LOCK:
        sess = _SESSIONS.pop(sid, None)
    if sess is None:
        return False
    _close(sess, reason="logout")
    return True


def session_exists(sid: str) -> bool:
    with _REG_LOCK:
        return sid in _SESSIONS


def touch(sid: str) -> None:
    with _REG_LOCK:
        sess = _SESSIONS.get(sid)
        if sess:
            sess.last_seen = time.time()


def sweep(max_every: float = 30.0) -> None:
    """Reap workspaces idle past DEMO_SESSION_TTL (closed tab, walked away).
    Piggybacks on login/request traffic — cheap enough to call opportunistically."""
    global _last_sweep
    now = time.time()
    if now - _last_sweep < max_every:
        return
    _last_sweep = now
    cutoff = now - config.DEMO_SESSION_TTL
    with _REG_LOCK:
        stale = [s for s in _SESSIONS.values() if s.last_seen < cutoff]
        for s in stale:
            _SESSIONS.pop(s.sid, None)
    for s in stale:
        _close(s, reason="idle-expired")


def live_sessions() -> int:
    with _REG_LOCK:
        return len(_SESSIONS)


# --- Screening quota ----------------------------------------------------------

def _screens_used(sess: _Session) -> int:
    with sess.lock:
        return sess.conn.execute("SELECT COUNT(*) FROM screenings").fetchone()[0]


def remaining_screens() -> int | None:
    """Screenings left in the current demo session; None outside demo context."""
    sid = _CURRENT_SID.get()
    if sid is None:
        return None
    with _REG_LOCK:
        sess = _SESSIONS.get(sid)
    if sess is None:
        raise DemoSessionGone(sid)
    return max(0, config.DEMO_SCREEN_LIMIT - _screens_used(sess))


def enforce_screen_quota(adding: int = 1) -> None:
    """Gate every persisted screening. No-op outside a demo session, so real
    tenants and background jobs are untouched."""
    remaining = remaining_screens()
    if remaining is None:
        return
    if adding > remaining:
        raise DemoQuotaExceeded(
            f"Demo limit reached — this session has used its "
            f"{config.DEMO_SCREEN_LIMIT} screenings. Log out and back in to "
            f"start a fresh demo workspace."
        )
