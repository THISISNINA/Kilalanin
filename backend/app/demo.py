"""Public demo mode: one shared login, each visitor gets an isolated in-memory SQLite workspace (real DB ATTACHed as `basedb`, tenant tables shadowed empty in `main`) routed via a ContextVar; per-process registry, so this requires a single uvicorn worker."""

from __future__ import annotations

import hashlib
import logging
import secrets
import sqlite3
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import config

log = logging.getLogger("kilalanin.demo")

# Tables recreated (empty) per session; keep in sync with schema.sql when a new tenant-scoped table is added.
# `counters` must be here too: next_case_id()/next_system_id() resolve the bare table name
# through SQLite's schema search path, and without a session-local `main.counters`, writes
# would silently fall through to the ATTACHed `basedb.counters` — leaking a demo session's
# id-sequence increments onto the real on-disk database.
SESSION_TABLES = (
    "companies", "users", "settings", "whitelist", "screenings", "matches",
    "dispositions", "monitoring", "audit_log", "cache_invalidations", "counters",
)

DEMO_DISPLAY_NAME = "Demo Analyst"
DEMO_COMPANY_NAME = "Kilalanin Demo Workspace"

# Set by the HTTP middleware for demo-session requests and propagated into background job workers by jobs.submit(); db.connect() reads it.
_CURRENT_SID: ContextVar[str | None] = ContextVar("kilala_demo_sid", default=None)


class DemoQuotaExceeded(Exception):
    """Raised when a demo session tries to run more screenings than its quota; main.py maps it to HTTP 403."""

    user_facing = True  # message is written for the visitor; jobs.py may show it


class DemoSessionGone(Exception):
    """References a session this process no longer holds; the middleware maps it to 401."""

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
    unlimited: bool = False  # DEMO_UNLIMITED_* identity: no screening cap, no per-IP workspace limit


_SESSIONS: dict[str, _Session] = {}
_REG_LOCK = threading.Lock()
_last_sweep = 0.0

# Caps how many *new* workspaces one IP can mint in a rolling window. Per-session quota alone is
# bypassable in two clicks (log out, log back in for a fresh session) since every login mints a
# brand-new sid with a fresh screening count; this bounds that loop without needing real identity.
_IP_SESSIONS: dict[str, list[float]] = {}


class _ConnProxy:
    """Hands db.cursor()/db.writer() what looks like a fresh connection while borrowing the session's single long-lived one."""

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


def _build_workspace(conn: sqlite3.Connection, company_id: str, email: str) -> None:
    """Attach the real DB, shadow the tenant tables in-memory, seed defaults."""
    conn.execute("ATTACH DATABASE ? AS basedb", (config.DB_PATH,))
    # Clone the LIVE table shapes (post-migration, unlike schema.sql); sql IS NULL filters out implicit sqlite_autoindex entries.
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
    # password_hash '!' can never verify — demo auth happens against the environment credentials in auth.py, never against this row.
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


def _ip_hash(ip: str) -> str:
    return hashlib.sha256(ip.encode()).hexdigest()


def _check_ip_session_limit(ip: str | None) -> None:
    """Rate-limit fresh-workspace creation per IP so closing a session and logging back in
    can't hand out unlimited screenings; the per-session cap alone can't stop that loop."""
    if not ip:
        return
    now = time.time()
    key = _ip_hash(ip)
    with _REG_LOCK:
        events = [t for t in _IP_SESSIONS.get(key, ()) if now - t < config.DEMO_IP_SESSION_WINDOW_SECONDS]
        if len(events) >= config.DEMO_IP_SESSION_LIMIT:
            retry_after = config.DEMO_IP_SESSION_WINDOW_SECONDS - (now - min(events))
            _IP_SESSIONS[key] = events
            raise DemoQuotaExceeded(
                "This network has already started the maximum number of demo workspaces "
                f"for now. Try again in {max(1, int(retry_after // 60))} minute(s)."
            )
        events.append(now)
        _IP_SESSIONS[key] = events


def create_session(ip: str | None = None, unlimited: bool = False) -> dict:
    """Mint an isolated workspace for one demo login; returns identity claims for the token.

    `unlimited` is set only for the DEMO_UNLIMITED_* identity: it skips the per-IP
    workspace-creation limiter (that limiter exists to bound public-account abuse, not this
    one) and the resulting session carries no screening cap (see remaining_screens())."""
    sweep()
    if not unlimited:
        _check_ip_session_limit(ip)
    sid = secrets.token_hex(16)
    company_id = f"DEMO-{sid[:10].upper()}"
    default_email = config.DEMO_UNLIMITED_EMAIL if unlimited else config.DEMO_EMAIL
    email = (default_email or "demo@kilalanin.io").lower().strip()

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        _build_workspace(conn, company_id, email)
    except BaseException:
        conn.close()
        raise

    sess = _Session(sid=sid, company_id=company_id, email=email, conn=conn, unlimited=unlimited)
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
        "unlimited": unlimited,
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
    """Reap workspaces idle past DEMO_SESSION_TTL; piggybacks on login/request traffic."""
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


def _screens_used(sess: _Session) -> int:
    with sess.lock:
        return sess.conn.execute("SELECT COUNT(*) FROM screenings").fetchone()[0]


def remaining_screens() -> int | None:
    """Screenings left in the current demo session; None outside demo context, and also None
    for an unlimited session — both mean "nothing to enforce" to every caller of this function
    (enforce_screen_quota, batch._reject_over_demo_quota), so no separate branch is needed there."""
    sid = _CURRENT_SID.get()
    if sid is None:
        return None
    with _REG_LOCK:
        sess = _SESSIONS.get(sid)
    if sess is None:
        raise DemoSessionGone(sid)
    if sess.unlimited:
        return None
    return max(0, config.DEMO_SCREEN_LIMIT - _screens_used(sess))


def enforce_screen_quota(adding: int = 1) -> None:
    """Gate every persisted screening; no-op outside a demo session."""
    remaining = remaining_screens()
    if remaining is None:
        return
    if adding > remaining:
        raise DemoQuotaExceeded(
            f"Demo limit reached — this session has used its "
            f"{config.DEMO_SCREEN_LIMIT} screenings. Sign up for full, unlimited access."
        )
