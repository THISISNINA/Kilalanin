"""
SQLite data-access layer.

Thin, explicit query helpers over sqlite3 (no ORM) so the audit ledger and the
schema stay transparent. Uses WAL mode and row factories for dict access.
Threading note: FastAPI runs sync endpoints in a threadpool, so we open a
connection per call (check_same_thread=False + short-lived connections).
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import cache, config, demo, invalidation
from .audit import GENESIS_HASH, build_entry

_INIT_LOCK = threading.Lock()
# Reduces contention on audit-ledger appends between threads of THIS process, so
# they queue on a cheap mutex instead of spinning in SQLite's busy handler.
#
# It is NOT what makes the ledger correct — it cannot be, because it is
# process-local and `uvicorn --workers N` puts the sibling appenders in other
# processes entirely. Correctness comes from the BEGIN IMMEDIATE transaction in
# append_audit(); this lock is a performance detail on top of it.
_LEDGER_LOCK = threading.Lock()


# Attempts to convert a database to WAL before giving up. Only ever spent on a
# BRAND-NEW database (the mode is persistent thereafter), and each retry re-reads
# the mode, so the budget just has to outlast a sibling worker's conversion —
# microseconds — not its transaction.
_WAL_CONVERT_ATTEMPTS = 10


def _ensure_wal(conn: sqlite3.Connection) -> None:
    """Put the database into WAL, tolerating other workers doing the same.

    Reading the mode comes first, and that ordering is the whole point. WAL is a
    persistent property of the FILE, so on every boot after the first this is one
    lock-free read that finds 'wal' and returns. The conversion runs exactly once
    in a database's lifetime — but that once is at startup, which is precisely
    when N uvicorn workers are racing each other through init_db().

    Converting needs a brief EXCLUSIVE lock, and SQLite does NOT invoke the busy
    handler to get it: on a locked database this pragma fails in 0.00s no matter
    how large busy_timeout is (measured, not assumed). So the retry has to be
    ours. Reading journal_mode never blocks, which is what makes the fast path
    safe to take first.

    Losing the race is a SUCCESS: the sibling that beat us converted the file,
    which is all we wanted. That is why each retry re-reads the mode instead of
    just hammering the pragma — we are waiting for the conversion to exist, not
    for the lock to free.
    """
    delay = 0.02
    for _ in range(_WAL_CONVERT_ATTEMPTS):
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
            return
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            return
        except sqlite3.OperationalError:
            time.sleep(delay)
            delay = min(delay * 2, 0.25)
    # Never degrade quietly to rollback-journal mode. Every concurrency property
    # this module claims — readers not blocking the writer, batch bursts not
    # stalling the console — is WAL's doing. Silently losing it would surface
    # much later as inexplicable lock contention under load.
    raise sqlite3.OperationalError(
        f"Could not enable WAL on {config.DB_PATH} after {_WAL_CONVERT_ATTEMPTS} attempts. "
        "Another process is holding the database exclusively, or the file lives on a "
        "filesystem that cannot support WAL (WAL requires local disk — not NFS/SMB)."
    )


def connect() -> sqlite3.Connection:
    """Open a configured connection. Short-lived: opened per call, closed by the
    context managers below, so nothing is shared across threads or processes.

    WAL is what lets readers run while a writer holds the lock, which is the
    whole reason a batch burst doesn't stall the console.

    NOTE: WAL requires every connection to live on the SAME HOST — the wal-index
    is shared memory (the -shm file), and it does not work over a network
    filesystem. That is the constraint that keeps this database single-box: many
    worker PROCESSES are fine, many machines are not.

    DEMO SESSIONS: a request carrying a demo-session token (public demo mode)
    is transparently routed to that visitor's private in-memory workspace
    instead of this file — see demo.py. Every query helper below works
    unchanged; tenant tables resolve to the session copy, watchlist tables to
    the attached real database.
    """
    if demo.active():
        return demo.session_connection()
    conn = sqlite3.connect(
        config.DB_PATH,
        check_same_thread=False,
        # The driver's own busy timeout, in seconds — this IS sqlite3_busy_timeout.
        timeout=config.SQLITE_BUSY_TIMEOUT_MS / 1000,
    )
    conn.row_factory = sqlite3.Row
    # Before anything that can contend. Redundant with `timeout=` above, and
    # deliberately so: the PRAGMA is the value that survives if this connection
    # is ever handed to code that didn't set the driver default. Both say the
    # same number; config owns it.
    conn.execute(f"PRAGMA busy_timeout={config.SQLITE_BUSY_TIMEOUT_MS};")
    _ensure_wal(conn)
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def cursor():
    """Read, or a write whose statements don't depend on what they just read.

    Transactions here are DEFERRED (the sqlite3 default): the lock is taken at
    the first write statement, not at BEGIN. For a plain read, or a write built
    from values the caller already had, that is exactly right and cheapest.

    If the body reads a value and then writes something DERIVED from it, this is
    the wrong tool — the read takes no lock and another writer can land in the
    gap. Use writer() for that.
    """
    conn = connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        # close() would roll back implicitly; doing it explicitly keeps the
        # intent legible and holds even if a caller ever hands the conn onward.
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def writer():
    """A serialized write transaction — BEGIN IMMEDIATE, then COMMIT or ROLLBACK.

    Use this for every read-then-write ("read the tail, write the next one"),
    which the deferred transactions in cursor() cannot make safe. Two problems,
    one fix:

    1. THE READ TAKES NO LOCK. Python's sqlite3 only auto-opens a transaction
       ahead of INSERT/UPDATE/DELETE — never for a bare SELECT. So inside
       cursor(), a SELECT runs in autocommit and another process can commit
       between it and the INSERT that depends on it. BEGIN IMMEDIATE claims the
       write lock up front, so the read and the write see one consistent state.

    2. DEFERRED WRITERS DEADLOCK ON UPGRADE. Two deferred transactions can both
       take read locks and then both try to upgrade to write. Neither can win
       while the other holds its read lock, and SQLite returns SQLITE_BUSY
       immediately for that specific case — the busy_timeout does NOT apply to a
       deadlocked upgrade, so a longer timeout cannot save it. Taking the write
       lock at BEGIN means there is no upgrade to deadlock on; the loser simply
       waits its turn, and waiting IS what busy_timeout covers.

    The cost is real and worth naming: this serializes writers. Hold it for the
    read-modify-write and nothing else — never across an LLM call or an HTTP
    fetch.
    """
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(conn, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "company"


def gen_company_code(name: str) -> str:
    """Human-friendly shared join code, e.g. ACME-7K2Q."""
    prefix = re.sub(r"[^A-Z0-9]", "", (name or "ORG").upper())[:4] or "ORG"
    suffix = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
    return f"{prefix}-{suffix}"


def _ensure_system_tenant(conn) -> None:
    """Guarantee the reserved sentinel tenant row exists.

    users.company_id is a foreign key into companies, so a Super Admin can only
    carry the sentinel id if this row is present. schema.sql inserts it on a
    fresh DB; this covers databases created before the sentinel existed.
    """
    conn.execute(
        "INSERT OR IGNORE INTO companies (id, name, code, admin_email, status) "
        "VALUES (?,?,?,NULL,'active')",
        (config.SYSTEM_TENANT_ID, config.SYSTEM_TENANT_NAME, config.SYSTEM_TENANT_CODE),
    )


def _migrate_system_admins(conn) -> int:
    """Move Super Admins off NULL company_id onto the sentinel tenant.

    Ordering is load-bearing: this MUST run before the legacy grandfathering
    below, which claims every `company_id IS NULL` user. A Super Admin left on
    NULL is indistinguishable from a pre-tenancy account there, and would be
    silently adopted into an auto-created company and demoted to its 'admin'.
    """
    cur = conn.execute(
        "UPDATE users SET company_id=? WHERE is_system_admin=1 AND company_id IS NULL",
        (config.SYSTEM_TENANT_ID,),
    )
    return cur.rowcount or 0


def _migrate_tenancy(conn) -> None:
    """Additive migration + backfill so pre-tenancy databases keep working.

    Grandfathers existing accounts: each distinct legacy `company` label becomes
    a Company, the earliest registrant becomes its admin, and everyone is left
    active so no current user is locked out. Screenings are back-tagged with the
    owner's company_id for isolation.
    """
    ucols = _columns(conn, "users")
    if "company_id" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN company_id TEXT")
    if "status" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if "is_system_admin" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN is_system_admin INTEGER NOT NULL DEFAULT 0")
    if "activation_token" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN activation_token TEXT")
    if "status" not in _columns(conn, "companies"):
        conn.execute("ALTER TABLE companies ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    scols = _columns(conn, "screenings")
    if "company_id" not in scols:
        conn.execute("ALTER TABLE screenings ADD COLUMN company_id TEXT")
    if "client_case_id" not in scols:
        conn.execute("ALTER TABLE screenings ADD COLUMN client_case_id TEXT")
    if "company_id" not in _columns(conn, "whitelist"):
        conn.execute("ALTER TABLE whitelist ADD COLUMN company_id TEXT")
    # Indexes now that the columns are guaranteed to exist.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_company ON users(company_id)")
    # Serves the tenant-scoped case ledger (WHERE company_id=? ORDER BY created_at DESC)
    # without a full-table scan per dashboard load.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_screenings_company_created "
        "ON screenings(company_id, created_at)"
    )

    # Sentinel tenant first, then rehome Super Admins onto it — both must happen
    # before the legacy sweep below reads `company_id IS NULL`.
    _ensure_system_tenant(conn)
    _migrate_system_admins(conn)

    # Pre-tenancy accounts only. `is_system_admin=0` is not redundant with the
    # rehoming above: it keeps this query correct even if a Super Admin is
    # somehow re-introduced on NULL, so a platform account can never be
    # grandfathered into a customer tenant.
    legacy = conn.execute(
        "SELECT id, email, display_name, company, created_at FROM users "
        "WHERE company_id IS NULL AND is_system_admin=0 ORDER BY id"
    ).fetchall()
    if not legacy:
        return
    # Group legacy users by their (case-insensitive) company label.
    groups: dict[str, list] = {}
    for u in legacy:
        key = (u["company"] or "Independent").strip().lower()
        groups.setdefault(key, []).append(u)

    for _, members in groups.items():
        label = (members[0]["company"] or "Independent").strip() or "Independent"
        slug = _slugify(label)
        # Ensure a unique company id even if two labels slugify identically.
        base, n = slug, 1
        while conn.execute("SELECT 1 FROM companies WHERE id=?", (slug,)).fetchone():
            n += 1
            slug = f"{base}-{n}"
        admin = members[0]  # earliest registrant
        conn.execute(
            "INSERT INTO companies (id, name, code, admin_email) VALUES (?,?,?,?)",
            (slug, label, gen_company_code(label), admin["email"]),
        )
        for i, u in enumerate(members):
            conn.execute(
                "UPDATE users SET company_id=?, status='active', role=? WHERE id=?",
                (slug, "admin" if i == 0 else u_role_or_analyst(u), u["id"]),
            )
        conn.execute(
            "UPDATE screenings SET company_id=? WHERE company_id IS NULL AND owner IN "
            "(SELECT display_name FROM users WHERE company_id=?)",
            (slug, slug),
        )


def u_role_or_analyst(u) -> str:
    r = u["role"] if "role" in u.keys() else None
    return r or "analyst"


def _migrate_critical_deprecation(conn) -> None:
    """CLAUDE.md §3: the CRITICAL tier is deprecated — exactly three risk tiers
    (LOW / MEDIUM / HIGH) exist. Fold legacy CRITICAL rows into HIGH and strip
    the CRITICAL cut-off from every tenant's stored level_thresholds JSON."""
    conn.execute("UPDATE screenings SET risk_level='HIGH' WHERE risk_level='CRITICAL'")
    for row in conn.execute("SELECT org_id, level_thresholds FROM settings").fetchall():
        try:
            thresholds = json.loads(row["level_thresholds"] or "{}")
        except ValueError:
            continue
        if any(k.upper() == "CRITICAL" for k in thresholds):
            cleaned = {k: v for k, v in thresholds.items() if k.upper() != "CRITICAL"}
            conn.execute(
                "UPDATE settings SET level_thresholds=? WHERE org_id=?",
                (json.dumps(cleaned), row["org_id"]),
            )


def _migrate_premature_closures(conn) -> None:
    """CLAUDE.md §4: closed statuses written by the old always-flip disposition
    endpoint are re-derived. A Cleared/Blocked case with no case-level closing
    disposition and at least one match not covered by its own hit-level closing
    disposition still has open hits — reopen it for analyst review."""
    # A case-level closing disposition is a bulk adjudication only when it is
    # the LATEST closing action (see screening_resolution); an earlier one
    # superseded by hit-level closes is the accidental artifact this migration
    # exists to repair.
    rows = conn.execute(
        """SELECT s.id FROM screenings s
            WHERE s.status IN ('Cleared','Blocked')
              AND s.hit_count > 0
              AND NOT EXISTS (SELECT 1 FROM dispositions d
                               WHERE d.screening_id = s.id
                                 AND d.match_entity_id IS NULL
                                 AND d.disposition IN ('FALSE_POSITIVE','TRUE_MATCH')
                                 AND d.id > COALESCE(
                                     (SELECT MAX(d3.id) FROM dispositions d3
                                       WHERE d3.screening_id = s.id
                                         AND d3.match_entity_id IS NOT NULL
                                         AND d3.disposition IN ('FALSE_POSITIVE','TRUE_MATCH')),
                                     -1))
              AND EXISTS (SELECT 1 FROM matches m
                           WHERE m.screening_id = s.id
                             AND (m.entity_id IS NULL OR m.entity_id = ''
                                  OR m.entity_id NOT IN
                                     (SELECT d2.match_entity_id FROM dispositions d2
                                       WHERE d2.screening_id = s.id
                                         AND d2.match_entity_id IS NOT NULL
                                         AND d2.disposition IN ('FALSE_POSITIVE','TRUE_MATCH'))))"""
    ).fetchall()
    if rows:
        conn.executemany(
            "UPDATE screenings SET status='To Be Reviewed' WHERE id=?",
            [(r["id"],) for r in rows],
        )


def init_db() -> None:
    """Create tables and seed default settings if absent."""
    with _INIT_LOCK, cursor() as conn:
        conn.executescript(config.SCHEMA_PATH.read_text())
        # Lightweight migration for DBs created before record_hash existed.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        if "record_hash" not in cols:
            conn.execute("ALTER TABLE entities ADD COLUMN record_hash TEXT")
        # 10-tier taxonomy columns (additive migration).
        if "source_list_tier" not in cols:
            conn.execute("ALTER TABLE entities ADD COLUMN source_list_tier INTEGER")
        if "source_list_code" not in cols:
            conn.execute("ALTER TABLE entities ADD COLUMN source_list_code TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_tier ON entities(source_list_tier)")
        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(matches)").fetchall()}
        if "source_list_tier" not in mcols:
            conn.execute("ALTER TABLE matches ADD COLUMN source_list_tier INTEGER")
        if "source_list_code" not in mcols:
            conn.execute("ALTER TABLE matches ADD COLUMN source_list_code TEXT")
        _migrate_tenancy(conn)
        _migrate_critical_deprecation(conn)
        _migrate_premature_closures(conn)
        existing = conn.execute("SELECT org_id FROM settings WHERE org_id='default'").fetchone()
        if not existing:
            row = config.default_settings_row()
            conn.execute(
                """INSERT INTO settings
                   (org_id, default_threshold, category_weights, level_thresholds,
                    enabled_modules, regulatory_scope)
                   VALUES (:org_id, :default_threshold, :category_weights,
                           :level_thresholds, :enabled_modules, :regulatory_scope)""",
                row,
            )


# --- Settings ---------------------------------------------------------------

def get_settings(org_id: str = "default") -> dict:
    with cursor() as conn:
        r = conn.execute("SELECT * FROM settings WHERE org_id=?", (org_id,)).fetchone()
    if not r:
        return {}
    d = dict(r)
    for k in ("category_weights", "level_thresholds", "enabled_modules", "regulatory_scope"):
        d[k] = json.loads(d[k])
    return d


def update_settings(org_id: str, patch: dict) -> dict:
    current = get_settings(org_id)
    current.update(patch)
    # Never let a stale client reintroduce the deprecated CRITICAL tier (§3).
    current["level_thresholds"] = {
        k: v for k, v in (current.get("level_thresholds") or {}).items()
        if k.upper() != "CRITICAL"
    }
    with cursor() as conn:
        conn.execute(
            """UPDATE settings SET
                 default_threshold=?, category_weights=?, level_thresholds=?,
                 enabled_modules=?, regulatory_scope=?, updated_at=datetime('now')
               WHERE org_id=?""",
            (
                current["default_threshold"],
                json.dumps(current["category_weights"]),
                json.dumps(current["level_thresholds"]),
                json.dumps(current["enabled_modules"]),
                json.dumps(current["regulatory_scope"]),
                org_id,
            ),
        )
    return get_settings(org_id)


# --- Entities / candidates --------------------------------------------------

def upsert_entity(entity: dict, names: list[dict]) -> None:
    with cursor() as conn:
        entity.setdefault("record_hash", None)
        entity.setdefault("source_list_tier", None)
        entity.setdefault("source_list_code", None)
        conn.execute(
            """INSERT INTO entities
                 (id, category, entity_type, source, primary_name, program, listing_ref,
                  date_of_birth, nationality, passport_no, national_id, remarks,
                  record_hash, source_updated_at, source_list_tier, source_list_code)
               VALUES (:id,:category,:entity_type,:source,:primary_name,:program,:listing_ref,
                       :date_of_birth,:nationality,:passport_no,:national_id,:remarks,
                       :record_hash,:source_updated_at,:source_list_tier,:source_list_code)
               ON CONFLICT(id) DO UPDATE SET
                 category=excluded.category, source=excluded.source,
                 primary_name=excluded.primary_name, program=excluded.program,
                 listing_ref=excluded.listing_ref, remarks=excluded.remarks,
                 record_hash=excluded.record_hash,
                 source_list_tier=excluded.source_list_tier,
                 source_list_code=excluded.source_list_code,
                 source_updated_at=excluded.source_updated_at, ingested_at=datetime('now')""",
            entity,
        )
        conn.execute("DELETE FROM entity_names WHERE entity_id=?", (entity["id"],))
        conn.executemany(
            "INSERT INTO entity_names (entity_id, name, name_type, normalized) VALUES (?,?,?,?)",
            [(entity["id"], n["name"], n["name_type"], n["normalized"]) for n in names],
        )


def load_candidates(categories: list[str] | None,
                    tiers: list[int] | None = None) -> list[sqlite3.Row]:
    """Load entities (with their names), filtered by category and/or taxonomy tier.

    Pass `categories` for the classic module screen, `tiers` for the tier-scoped
    commercial routes (`/api/v1/screen/*`), or both. In production this is
    preceded by a blocking/pre-filter (normalized n-gram / FTS) so we never
    brute-force 68k rows; the demo dataset does a full scan with in-Python
    scoring identical to the unit-tested engine.
    """
    conds, params = [], []
    if categories:
        conds.append(f"category IN ({','.join('?' * len(categories))})")
        params.extend(categories)
    if tiers:
        conds.append(f"source_list_tier IN ({','.join('?' * len(tiers))})")
        params.extend(tiers)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    with cursor() as conn:
        ents = conn.execute(f"SELECT * FROM entities {where}", params).fetchall()
        name_rows = conn.execute(
            f"""SELECT en.entity_id, en.name FROM entity_names en
                JOIN entities e ON e.id = en.entity_id {('WHERE ' + ' AND '.join(c.replace('category', 'e.category').replace('source_list_tier', 'e.source_list_tier') for c in conds)) if conds else ''}""",
            params,
        ).fetchall()
    names: dict[str, list[str]] = {}
    for r in name_rows:
        names.setdefault(r["entity_id"], []).append(r["name"])
    return ents, names


def watchlist_version() -> str:
    """Cheap fingerprint of the candidate store, for screen-cache keying.

    Changes whenever ingestion inserts, updates (upsert bumps ingested_at) or
    deletes a record, so a cached match set can never survive a watchlist
    refresh. A single aggregate over ~68k rows is a few ms — negligible next to
    the full fuzzy scan it lets us skip.
    """
    with cursor() as conn:
        r = conn.execute(
            "SELECT COUNT(*) AS c, COALESCE(MAX(ingested_at), '') AS m FROM entities"
        ).fetchone()
    return f"{r['c']}:{r['m']}"


def backfill_taxonomy() -> int:
    """Populate source_list_tier/code for any entities missing them (idempotent)."""
    from .taxonomy import classify_source

    with cursor() as conn:
        rows = conn.execute(
            "SELECT id, source, category, program FROM entities WHERE source_list_tier IS NULL"
        ).fetchall()
        n = 0
        for r in rows:
            tier, code = classify_source(r["source"], r["category"], r["program"])
            conn.execute(
                "UPDATE entities SET source_list_tier=?, source_list_code=? WHERE id=?",
                (tier, code, r["id"]),
            )
            n += 1
    return n


def tier_inventory() -> list[dict]:
    """Count of entities per (tier, code) — powers the taxonomy dashboard."""
    with cursor() as conn:
        rows = conn.execute(
            """SELECT source_list_tier AS tier, source_list_code AS code, COUNT(*) n
               FROM entities GROUP BY source_list_tier, source_list_code
               ORDER BY source_list_tier, n DESC"""
        ).fetchall()
    return [dict(r) for r in rows]


def entity_count() -> dict:
    with cursor() as conn:
        rows = conn.execute(
            "SELECT category, COUNT(*) c FROM entities GROUP BY category"
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) c FROM entities").fetchone()["c"]
    return {"total": total, "by_category": {r["category"]: r["c"] for r in rows}}


# --- Screenings / matches ---------------------------------------------------

def next_case_id() -> str:
    with cursor() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM screenings").fetchone()["c"]
    return f"CASE-{n + 1:06d}"


def insert_screening(screening: dict, matches: list[dict]) -> None:
    # §3 write-guard: the deprecated CRITICAL tier must never reach storage,
    # whatever the caller — fold it (and any unknown value) via the one
    # sanctioned normaliser.
    from .matching.risk import normalize_level

    with cursor() as conn:
        screening.setdefault("company_id", None)
        screening.setdefault("client_case_id", None)
        screening["risk_level"] = normalize_level(screening.get("risk_level"))
        conn.execute(
            """INSERT INTO screenings
                 (id, company_id, client_case_id, inquiry_ref, batch_id, subject_type,
                  subject_name, subject_data, threshold, modules, risk_level, risk_score,
                  hit_count, escalate, status, owner)
               VALUES (:id,:company_id,:client_case_id,:inquiry_ref,:batch_id,:subject_type,
                       :subject_name,:subject_data,:threshold,:modules,:risk_level,:risk_score,
                       :hit_count,:escalate,:status,:owner)""",
            screening,
        )
        conn.executemany(
            """INSERT INTO matches
                 (screening_id, entity_id, matched_name, category, source, program,
                  listing_ref, score, matched_identifiers, missing_identifiers,
                  source_list_tier, source_list_code, narrative)
               VALUES (:screening_id,:entity_id,:matched_name,:category,:source,:program,
                       :listing_ref,:score,:matched_identifiers,:missing_identifiers,
                       :source_list_tier,:source_list_code,:narrative)""",
            matches,
        )


def get_screening(case_id: str) -> dict | None:
    # Join each match back to its watchlist entity so the case view can show the
    # record's own identifiers (DOB/passport/nationality) — the transparency
    # metadata explaining why the name matched.
    from .crypto import decrypt_field
    from .source_links import source_url
    from .taxonomy import TIERS

    with cursor() as conn:
        s = conn.execute("SELECT * FROM screenings WHERE id=?", (case_id,)).fetchone()
        if not s:
            return None
        ms = conn.execute(
            """SELECT m.*, e.date_of_birth AS e_dob, e.nationality AS e_nat,
                      e.passport_no AS e_pass, e.national_id AS e_nid, e.entity_type AS e_type
               FROM matches m LEFT JOIN entities e ON e.id = m.entity_id
               WHERE m.screening_id=?""",
            (case_id,),
        ).fetchall()
    d = dict(s)
    matches = []
    top = 0.0
    for m in ms:
        md = dict(m)
        md["match_percent"] = round((md.get("score") or 0.0) * 100, 1)
        top = max(top, md.get("score") or 0.0)
        md["cand_date_of_birth"] = decrypt_field(md.pop("e_dob", None))
        md["cand_nationality"] = md.pop("e_nat", None)
        md["cand_passport_no"] = decrypt_field(md.pop("e_pass", None))
        md["cand_national_id"] = decrypt_field(md.pop("e_nid", None))
        md.pop("e_type", None)
        md["source_url"] = source_url(md.get("source"), md.get("listing_ref"))
        md["tier_label"] = TIERS.get(md.get("source_list_tier") or 0, "")
        matches.append(md)
    d["matches"] = matches
    d["match_percent"] = round(top * 100, 1)
    return d


_LEDGER_SELECT = (
    "SELECT s.*, "
    "  (SELECT MAX(m.score) FROM matches m WHERE m.screening_id = s.id) AS top_score "
    "FROM screenings s"
)


def _with_match_percent(row: sqlite3.Row) -> dict:
    d = dict(row)
    top = d.pop("top_score", None)
    d["match_percent"] = round((top or 0.0) * 100, 1)
    return d


def list_screenings(limit: int = 50, offset: int = 0,
                    company_id: str | None = None) -> list[dict]:
    with cursor() as conn:
        if company_id:
            rows = conn.execute(
                _LEDGER_SELECT + " WHERE s.company_id=? "
                "ORDER BY s.created_at DESC LIMIT ? OFFSET ?",
                (company_id, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                _LEDGER_SELECT + " ORDER BY s.created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
    return [_with_match_percent(r) for r in rows]


def update_screening_status(case_id: str, status: str) -> None:
    with cursor() as conn:
        conn.execute("UPDATE screenings SET status=? WHERE id=?", (status, case_id))


# Dispositions that adjudicate-and-close a hit. POTENTIAL_MATCH and ESCALATED
# are interim flags, not closures.
CLOSING_DISPOSITIONS = ("FALSE_POSITIVE", "TRUE_MATCH")

# Statuses that mean "the case is closed" — only writable when every hit is
# adjudicated (CLAUDE.md §4).
CLOSED_STATUSES = ("Cleared", "Blocked")


def screening_resolution(screening_id: str) -> dict:
    """CLAUDE.md §4 derivation: how many of a case's matches are explicitly
    adjudicated. A case-level closing disposition (match_entity_id NULL) is a
    bulk adjudication of every hit — but only when it is the LATEST closing
    action: hit-level adjudications recorded after it prove the case was still
    being worked, so coverage is then derived per hit. A match counts as
    closed only when its entity_id carries its own closing disposition; a
    match with no entity_id can never be closed implicitly."""
    with cursor() as conn:
        match_ids = [r["entity_id"] for r in conn.execute(
            "SELECT entity_id FROM matches WHERE screening_id=?", (screening_id,)
        ).fetchall()]
        disps = conn.execute(
            "SELECT match_entity_id, disposition FROM dispositions"
            " WHERE screening_id=? ORDER BY id",
            (screening_id,),
        ).fetchall()
    closing = [d for d in disps if d["disposition"] in CLOSING_DISPOSITIONS]
    bulk_closed = bool(closing) and closing[-1]["match_entity_id"] is None
    closed_ids = {d["match_entity_id"] for d in closing if d["match_entity_id"]}
    total = len(match_ids)
    open_matches = 0 if bulk_closed else sum(
        1 for eid in match_ids if not eid or eid not in closed_ids
    )
    return {
        "total_matches": total,
        "open_matches": open_matches,
        "adjudicated_matches": total - open_matches,
        "any_true_match": any(d["disposition"] == "TRUE_MATCH" for d in closing),
    }


# --- Monitoring -------------------------------------------------------------

def insert_monitoring(mon: dict) -> None:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO monitoring
                 (id, screening_id, subject_name, subject_data, frequency, threshold,
                  active, owner, next_run_at)
               VALUES (:id,:screening_id,:subject_name,:subject_data,:frequency,:threshold,
                       :active,:owner,:next_run_at)""",
            mon,
        )


def list_monitoring(owner: str | None = None) -> list[dict]:
    with cursor() as conn:
        if owner:
            rows = conn.execute(
                "SELECT * FROM monitoring WHERE owner=? ORDER BY next_run_at", (owner,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM monitoring ORDER BY next_run_at").fetchall()
    return [dict(r) for r in rows]


def set_monitoring_active(mon_id: str, active: bool) -> None:
    with cursor() as conn:
        conn.execute("UPDATE monitoring SET active=? WHERE id=?", (1 if active else 0, mon_id))


def next_monitoring_id() -> str:
    with cursor() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM monitoring").fetchone()["c"]
    return f"MON-{n + 1:04d}"


# --- Audit ledger -----------------------------------------------------------

def append_audit(action: str, actor: str, resource_type: str, resource_id: str, payload: dict) -> dict:
    """Append a hash-chained entry, serialized against every other appender.

    The tail read and the insert are ONE atomic step, and must be: both the new
    entry's `seq` and its `prev_hash` are derived from the current tail, so
    anything that commits in between makes the entry we just built wrong.

    This ran under `cursor()` before, which could not hold that. The SELECT took
    no lock (sqlite3 opens no transaction for a bare SELECT), leaving the
    _LEDGER_LOCK — a plain threading.Lock — as the only thing serializing
    appends. That is enough for one process and nothing more: under
    `uvicorn --workers N`, two workers both read tail seq=N, both build entry
    N+1, and the second INSERT hits `seq INTEGER PRIMARY KEY` and raises
    IntegrityError. The primary key does keep the chain from forking, so this
    fails loudly rather than corrupting — but it fails on a compliance write,
    which is not a trade worth taking when BEGIN IMMEDIATE simply removes it.
    """
    with _LEDGER_LOCK, writer() as conn:
        last = conn.execute(
            "SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        seq = (last["seq"] + 1) if last else 1
        prev = last["entry_hash"] if last else GENESIS_HASH
        entry = build_entry(
            seq=seq, action=action, actor=actor, resource_type=resource_type,
            resource_id=resource_id, payload=payload, prev_hash=prev,
        )
        conn.execute(
            """INSERT INTO audit_log
                 (seq, action, actor, resource_type, resource_id, payload,
                  recorded_at, prev_hash, entry_hash)
               VALUES (:seq,:action,:actor,:resource_type,:resource_id,:payload,
                       :recorded_at,:prev_hash,:entry_hash)""",
            entry.to_row(),
        )
    return entry.to_row()


def read_audit(limit: int = 100, resource_id: str | None = None) -> list[dict]:
    with cursor() as conn:
        if resource_id:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE resource_id=? ORDER BY seq", (resource_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY seq DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


def read_audit_for_company(company_id: str, limit: int = 100,
                           resource_id: str | None = None) -> list[dict]:
    """Tenant-scoped ledger read.

    The hash chain itself is global (integrity is verified across all entries),
    but this only RETURNS entries whose resource belongs to the company: its
    screenings (case ids) or its users (emails). A resource_id filter is honored
    only if that resource is in-scope, so one tenant can never read another's
    case audit slice.
    """
    with cursor() as conn:
        case_ids = {r["id"] for r in conn.execute(
            "SELECT id FROM screenings WHERE company_id=?", (company_id,)).fetchall()}
        emails = {r["email"] for r in conn.execute(
            "SELECT email FROM users WHERE company_id=?", (company_id,)).fetchall()}
        scope = case_ids | emails | {company_id}
        if resource_id is not None:
            if resource_id not in scope:
                return []
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE resource_id=? ORDER BY seq", (resource_id,)
            ).fetchall()
            return [dict(r) for r in rows]
        if not scope:
            return []
        placeholders = ",".join("?" * len(scope))
        rows = conn.execute(
            f"SELECT * FROM audit_log WHERE resource_id IN ({placeholders}) "
            "ORDER BY seq DESC LIMIT ?",
            (*scope, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def read_full_chain() -> list[dict]:
    with cursor() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY seq").fetchall()
    return [dict(r) for r in rows]


# --- Ingestion bookkeeping --------------------------------------------------

def record_ingestion(source: str, status: str, records: int, detail: str,
                     started_at: str, finished_at: str) -> None:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO ingestion_runs (source, status, records, detail, started_at, finished_at)
               VALUES (?,?,?,?,?,?)""",
            (source, status, records, detail, started_at, finished_at),
        )


def last_successful_sync() -> str | None:
    """Timestamp of the most recent successful source refresh (health KPI)."""
    with cursor() as conn:
        r = conn.execute(
            "SELECT MAX(finished_at) m FROM ingestion_runs WHERE status='ok'"
        ).fetchone()
    return r["m"] if r else None


def sync_status_by_source() -> list[dict]:
    """Latest run per source (status + records + when)."""
    with cursor() as conn:
        rows = conn.execute(
            """SELECT source, status, records, detail, finished_at FROM ingestion_runs r
               WHERE id = (SELECT MAX(id) FROM ingestion_runs WHERE source = r.source)
               ORDER BY source"""
        ).fetchall()
    return [dict(r) for r in rows]


# --- Live activity feed ------------------------------------------------------

def recent_activity(company_id: str, limit: int = 25) -> list[dict]:
    """Unified, tenant-scoped stream of recent operational events.

    Merges screenings, dispositions/escalations and user access decisions into
    one time-ordered feed so the console can render the Latest Activity History.
    All timestamps are UTC 'YYYY-MM-DD HH:MM:SS' strings (lexicographically
    sortable). Structured so the client composes the sentence + relative time.
    """
    events: list[dict] = []
    with cursor() as conn:
        for r in conn.execute(
            _LEDGER_SELECT + " WHERE s.company_id=? ORDER BY s.created_at DESC LIMIT ?",
            (company_id, limit),
        ).fetchall():
            d = _with_match_percent(r)
            events.append({
                "kind": "screen", "actor": d["owner"], "subject": d["subject_name"],
                "case_id": d["id"], "match_percent": d["match_percent"],
                "hit_count": d["hit_count"], "ts": d["created_at"],
            })
        for r in conn.execute(
            """SELECT d.disposition, d.analyst, d.created_at, s.subject_name, s.id AS case_id
               FROM dispositions d JOIN screenings s ON s.id = d.screening_id
               WHERE s.company_id=? ORDER BY d.created_at DESC LIMIT ?""",
            (company_id, limit),
        ).fetchall():
            events.append({
                "kind": "escalation" if r["disposition"] == "ESCALATED" else "disposition",
                "actor": r["analyst"], "subject": r["subject_name"], "case_id": r["case_id"],
                "disposition": r["disposition"], "ts": r["created_at"],
            })
        for r in conn.execute(
            """SELECT a.action, a.actor, a.resource_id, a.recorded_at
               FROM audit_log a JOIN users u ON u.email = a.resource_id
               WHERE u.company_id=? AND a.action IN ('USER_APPROVE','USER_DECLINE','SIGNUP_PENDING')
               ORDER BY a.seq DESC LIMIT ?""",
            (company_id, limit),
        ).fetchall():
            events.append({
                "kind": {"USER_APPROVE": "user_approved", "USER_DECLINE": "user_declined",
                         "SIGNUP_PENDING": "user_pending"}[r["action"]],
                "actor": r["actor"], "subject": r["resource_id"], "ts": r["recorded_at"],
            })
    events.sort(key=lambda e: e["ts"], reverse=True)
    return events[:limit]


# --- Analytics --------------------------------------------------------------

def analytics(since: str | None, company_id: str | None = None) -> dict:
    """Aggregate screening + disposition metrics, optionally since a datetime.

    `since` is a SQLite datetime string ('YYYY-MM-DD HH:MM:SS') or None for
    all-time. Buckets screenings into individual / corporate / batch. When
    `company_id` is given, metrics are isolated to that tenant.
    """
    conds, params = [], []
    if since:
        conds.append("created_at >= ?")
        params.append(since)
    if company_id:
        conds.append("company_id = ?")
        params.append(company_id)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    params = tuple(params)
    with cursor() as conn:
        totals = conn.execute(
            f"""SELECT
                  COUNT(*) total,
                  SUM(CASE WHEN hit_count > 0 THEN 1 ELSE 0 END) alerts,
                  SUM(CASE WHEN batch_id IS NOT NULL THEN 1 ELSE 0 END) batch,
                  SUM(CASE WHEN batch_id IS NULL AND subject_type='individual' THEN 1 ELSE 0 END) individual,
                  SUM(CASE WHEN batch_id IS NULL AND subject_type='entity' THEN 1 ELSE 0 END) corporate,
                  SUM(CASE WHEN escalate=1 THEN 1 ELSE 0 END) recommended_escalations
                FROM screenings {where}""",
            params,
        ).fetchone()

        # Dispositions inherit tenant scope via their parent screening.
        dconds, dparams = [], []
        if since:
            dconds.append("d.created_at >= ?")
            dparams.append(since)
        if company_id:
            dconds.append("d.screening_id IN (SELECT id FROM screenings WHERE company_id = ?)")
            dparams.append(company_id)
        dwhere = ("WHERE " + " AND ".join(dconds)) if dconds else ""
        disp = conn.execute(
            f"""SELECT disposition, COUNT(*) c FROM dispositions d {dwhere}
                GROUP BY disposition""",
            tuple(dparams),
        ).fetchall()

        # risk-level distribution for the same window
        risk = conn.execute(
            f"SELECT risk_level, COUNT(*) c FROM screenings {where} GROUP BY risk_level",
            params,
        ).fetchall()

    by_disp = {r["disposition"]: r["c"] for r in disp}
    total = totals["total"] or 0
    alerts = totals["alerts"] or 0
    return {
        "total_screenings": total,
        "by_mode": {
            "individual": totals["individual"] or 0,
            "corporate": totals["corporate"] or 0,
            "batch": totals["batch"] or 0,
        },
        "alerts": alerts,
        "alert_rate": round(alerts / total * 100, 1) if total else 0.0,
        "false_positives_closed": by_disp.get("FALSE_POSITIVE", 0),
        "potential_matches": by_disp.get("POTENTIAL_MATCH", 0),
        "true_matches": by_disp.get("TRUE_MATCH", 0),
        "escalated": by_disp.get("ESCALATED", 0),
        "recommended_escalations": totals["recommended_escalations"] or 0,
        "risk_distribution": {r["risk_level"]: r["c"] for r in risk},
    }


# --- Companies (tenants) -----------------------------------------------------

def create_company(name: str, admin_email: str, preferred_id: str | None = None,
                   preferred_code: str | None = None) -> dict:
    """Create a Company tenant with a unique slug id + shared join code.

    `preferred_id` / `preferred_code` let the System Admin honour a requester's
    desired company id/code; if either collides it falls back to a generated,
    guaranteed-unique value so provisioning never fails.

    writer(), because the uniqueness loops below are read-then-write: they prove
    a slug/code is free and then claim it. Under cursor() those SELECTs took no
    lock, so two admins approving similarly-named tenants at once could both
    clear the loop on the same slug and race to INSERT it — the PRIMARY KEY
    turns that into a failed provision. BEGIN IMMEDIATE makes "check then claim"
    indivisible, which is the only thing that made the loops meaningful.
    """
    slug = _slugify(preferred_id or name)
    with writer() as conn:
        base, n = slug, 1
        while conn.execute("SELECT 1 FROM companies WHERE id=?", (slug,)).fetchone():
            n += 1
            slug = f"{base}-{n}"
        code = (preferred_code or "").strip().upper() or gen_company_code(name)
        while conn.execute("SELECT 1 FROM companies WHERE code=?", (code,)).fetchone():
            code = gen_company_code(name)
        conn.execute(
            "INSERT INTO companies (id, name, code, admin_email) VALUES (?,?,?,?)",
            (slug, name, code, admin_email),
        )
        r = conn.execute("SELECT * FROM companies WHERE id=?", (slug,)).fetchone()
    return dict(r)


def set_company_status(company_id: str, status: str) -> dict | None:
    """Suspend or reactivate a whole tenant. Suspending immediately blocks access
    for every user matching that company_id (enforced in deps.require_active).

    Invalidates the tenant-status cache here rather than in the router, so the
    cutoff is immediate for EVERY caller of this function — no path can change a
    status and leave a stale 'active' cached behind it.

    Two invalidations, because there are two audiences:
      * the outbox row, published INSIDE this transaction, reaches the sibling
        worker processes (see invalidation.py). It is in-transaction on purpose
        — a suspend that committed without its event would leave every other
        worker serving the tenant for a full TTL, and an event that committed
        without its suspend would be a lie.
      * the local drop after commit covers THIS process, which never reads its
        own outbox row. Ordered after the commit so a rolled-back suspend cannot
        evict a still-correct entry.
    """
    if company_id == config.SYSTEM_TENANT_ID:
        # Suspending the sentinel would lock every Super Admin out of the console
        # with no in-app way back in.
        raise ValueError("The reserved system tenant cannot change status.")
    with writer() as conn:
        conn.execute("UPDATE companies SET status=? WHERE id=?", (status, company_id))
        invalidation.publish(conn, invalidation.TENANT_STATUS, company_id)
        r = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    cache.invalidate_tenant_status(company_id)
    return dict(r) if r else None


def list_companies_with_stats() -> list[dict]:
    """All tenants + their status + active/total user counts (platform metadata).

    Deliberately returns NO screening/client data — only tenant management fields
    a System Admin needs, keeping the super-admin view GDPR/AML privacy-safe.
    """
    with cursor() as conn:
        # The sentinel tenant is platform plumbing, not a customer — never list it.
        rows = conn.execute(
            """SELECT c.id, c.name, c.code, c.admin_email, c.status, c.created_at,
                      (SELECT COUNT(*) FROM users u
                         WHERE u.company_id = c.id AND u.status='active') AS active_users,
                      (SELECT COUNT(*) FROM users u WHERE u.company_id = c.id) AS total_users,
                      (SELECT COUNT(*) FROM screenings s WHERE s.company_id = c.id) AS screening_count
               FROM companies c WHERE c.id <> ? ORDER BY c.created_at DESC""",
            (config.SYSTEM_TENANT_ID,),
        ).fetchall()
    return [dict(r) for r in rows]


def platform_metrics() -> dict:
    """Aggregate, non-sensitive platform totals for the System Admin dashboard.

    Every company count excludes the sentinel tenant so the console reports real
    customers only.
    """
    sys_id = (config.SYSTEM_TENANT_ID,)
    with cursor() as conn:
        companies = conn.execute(
            "SELECT COUNT(*) c FROM companies WHERE id <> ?", sys_id).fetchone()["c"]
        active_co = conn.execute(
            "SELECT COUNT(*) c FROM companies WHERE status='active' AND id <> ?",
            sys_id).fetchone()["c"]
        suspended_co = conn.execute(
            "SELECT COUNT(*) c FROM companies WHERE status='suspended' AND id <> ?",
            sys_id).fetchone()["c"]
        screenings = conn.execute("SELECT COUNT(*) c FROM screenings").fetchone()["c"]
        users = conn.execute(
            "SELECT COUNT(*) c FROM users WHERE is_system_admin=0").fetchone()["c"]
        pending_requests = conn.execute(
            "SELECT COUNT(*) c FROM tenant_requests WHERE status='pending'").fetchone()["c"]
    return {
        "total_companies": companies,
        "active_companies": active_co,
        "suspended_companies": suspended_co,
        "total_screenings": screenings,
        "total_users": users,
        "pending_requests": pending_requests,
    }


# --- Tenant access requests (System Admin onboarding pipeline) ---------------

def create_tenant_request(requested_name: str, contact_email: str,
                          requested_code: str | None = None,
                          note: str | None = None) -> dict:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO tenant_requests (requested_name, contact_email, requested_code, note)
               VALUES (?,?,?,?)""",
            (requested_name, contact_email, requested_code, note),
        )
        r = conn.execute(
            "SELECT * FROM tenant_requests ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(r)


def list_tenant_requests(status: str | None = None) -> list[dict]:
    with cursor() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM tenant_requests WHERE status=? ORDER BY created_at DESC",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tenant_requests ORDER BY "
                "CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
    return [dict(r) for r in rows]


def get_tenant_request(request_id: int) -> dict | None:
    with cursor() as conn:
        r = conn.execute(
            "SELECT * FROM tenant_requests WHERE id=?", (request_id,)
        ).fetchone()
    return dict(r) if r else None


def set_tenant_request_status(request_id: int, status: str,
                              company_id: str | None = None,
                              decided_by: str | None = None) -> dict | None:
    with cursor() as conn:
        conn.execute(
            """UPDATE tenant_requests
               SET status=?, company_id=COALESCE(?, company_id),
                   decided_by=?, decided_at=datetime('now')
               WHERE id=?""",
            (status, company_id, decided_by, request_id),
        )
        r = conn.execute(
            "SELECT * FROM tenant_requests WHERE id=?", (request_id,)
        ).fetchone()
    return dict(r) if r else None


# --- System (Super) Admin accounts ------------------------------------------

def create_system_admin(email: str, display_name: str, password_hash: str) -> dict:
    """Provision a platform Super Admin: bound to the reserved sentinel tenant
    (config.SYSTEM_TENANT_ID, never NULL), flagged is_system_admin=1, role
    'system_admin'. Idempotent-friendly upsert on email."""
    with cursor() as conn:
        _ensure_system_tenant(conn)  # FK target must exist before we reference it
        existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if existing:
            conn.execute(
                """UPDATE users SET is_system_admin=1, role='system_admin',
                       company_id=?, status='active', password_hash=?, display_name=?
                   WHERE email=?""",
                (config.SYSTEM_TENANT_ID, password_hash, display_name, email),
            )
        else:
            conn.execute(
                """INSERT INTO users (email, display_name, company, company_id, status,
                                      password_hash, role, is_system_admin)
                   VALUES (?,?,?,?,?,?,?,1)""",
                (email, display_name, config.SYSTEM_TENANT_NAME, config.SYSTEM_TENANT_ID,
                 "active", password_hash, "system_admin"),
            )
        r = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    return dict(r)


def system_admin_exists() -> bool:
    with cursor() as conn:
        r = conn.execute("SELECT 1 FROM users WHERE is_system_admin=1 LIMIT 1").fetchone()
    return r is not None


def set_activation_token(email: str, token: str | None) -> None:
    with cursor() as conn:
        conn.execute("UPDATE users SET activation_token=? WHERE email=?", (token, email))


def get_user_by_activation_token(token: str) -> dict | None:
    with cursor() as conn:
        r = conn.execute(
            "SELECT * FROM users WHERE activation_token=?", (token,)
        ).fetchone()
    return dict(r) if r else None


def set_password(email: str, password_hash: str) -> None:
    with cursor() as conn:
        conn.execute("UPDATE users SET password_hash=? WHERE email=?", (password_hash, email))


def get_company(company_id: str) -> dict | None:
    with cursor() as conn:
        r = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    return dict(r) if r else None


def _load_company_status(company_id: str) -> str | None:
    """Single-column status read — the cache-miss path for company_status()."""
    with cursor() as conn:
        r = conn.execute(
            "SELECT status FROM companies WHERE id=?", (company_id,)
        ).fetchone()
    return r["status"] if r else None


def company_status(company_id: str) -> str | None:
    """A tenant's platform status ('active' | 'suspended'), cached briefly.

    This is the hot path: it runs on every authenticated request via
    require_active. Returns None for an unknown tenant. Writes go through
    set_company_status(), which invalidates the key, so a suspend is effective
    immediately rather than after the TTL.
    """
    return cache.tenant_status(company_id, _load_company_status)


def get_company_by_code(code: str) -> dict | None:
    """Resolve a tenant by its shared join code (public signup path).

    The reserved sentinel tenant is unjoinable: its code must never enrol a
    public registrant into the platform's own tenant.
    """
    with cursor() as conn:
        r = conn.execute(
            "SELECT * FROM companies WHERE (code=? COLLATE NOCASE) AND id <> ?",
            (code.strip(), config.SYSTEM_TENANT_ID),
        ).fetchone()
    return dict(r) if r else None


def find_company_by_name(name: str) -> dict | None:
    with cursor() as conn:
        r = conn.execute(
            "SELECT * FROM companies WHERE name=? COLLATE NOCASE ORDER BY created_at LIMIT 1",
            (name.strip(),),
        ).fetchone()
    return dict(r) if r else None


# --- Users ------------------------------------------------------------------

def create_user(email: str, display_name: str, company: str, password_hash: str,
                role: str = "analyst", company_id: str | None = None,
                status: str = "active", activation_token: str | None = None) -> dict:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO users (email, display_name, company, company_id, status,
                                  password_hash, role, activation_token)
               VALUES (?,?,?,?,?,?,?,?)""",
            (email, display_name, company, company_id, status, password_hash, role,
             activation_token),
        )
        r = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    return dict(r)


def get_user(email: str) -> dict | None:
    with cursor() as conn:
        r = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    return dict(r) if r else None


def get_user_by_id(user_id: int) -> dict | None:
    with cursor() as conn:
        r = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def list_company_users(company_id: str, status: str | None = None) -> list[dict]:
    with cursor() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM users WHERE company_id=? AND status=? ORDER BY created_at",
                (company_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM users WHERE company_id=? ORDER BY "
                "CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at",
                (company_id,),
            ).fetchall()
    return [dict(r) for r in rows]


def set_user_status(user_id: int, status: str) -> dict | None:
    with cursor() as conn:
        conn.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
        r = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(r) if r else None


# --- Delta processing -------------------------------------------------------

def source_hashes(source: str) -> dict[str, str]:
    """Return {entity_id: record_hash} currently stored for a source."""
    with cursor() as conn:
        rows = conn.execute(
            "SELECT id, record_hash FROM entities WHERE source=?", (source,)
        ).fetchall()
    return {r["id"]: r["record_hash"] for r in rows}


def delete_entities(entity_ids: list[str]) -> None:
    if not entity_ids:
        return
    with cursor() as conn:
        conn.executemany("DELETE FROM entities WHERE id=?", [(i,) for i in entity_ids])


def record_delta(source: str, added: int, removed: int, updated: int, unchanged: int) -> None:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO ingestion_deltas (source, added, removed, updated, unchanged)
               VALUES (?,?,?,?,?)""",
            (source, added, removed, updated, unchanged),
        )


def recent_deltas(limit: int = 50) -> list[dict]:
    with cursor() as conn:
        rows = conn.execute(
            "SELECT * FROM ingestion_deltas ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# --- Whitelist ("Good Guy" suppression) -------------------------------------

def add_whitelist(subject_key: str, subject_label: str, entity_id: str | None,
                  reason: str, created_by: str, company_id: str | None = None) -> dict:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO whitelist (company_id, subject_key, subject_label, entity_id, reason, created_by)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(subject_key, entity_id) DO UPDATE SET reason=excluded.reason,
                 created_by=excluded.created_by, created_at=datetime('now')""",
            (company_id, subject_key, subject_label, entity_id, reason, created_by),
        )
        r = conn.execute(
            "SELECT * FROM whitelist WHERE subject_key=? AND IFNULL(entity_id,'')=IFNULL(?, '')",
            (subject_key, entity_id),
        ).fetchone()
    return dict(r)


def list_whitelist(company_id: str | None = None) -> list[dict]:
    with cursor() as conn:
        if company_id:
            rows = conn.execute(
                "SELECT * FROM whitelist WHERE company_id=? ORDER BY created_at DESC",
                (company_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM whitelist ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def get_whitelist_entry(wl_id: int) -> dict | None:
    with cursor() as conn:
        r = conn.execute("SELECT * FROM whitelist WHERE id=?", (wl_id,)).fetchone()
    return dict(r) if r else None


def whitelist_for_subject(subject_key: str) -> dict:
    """Return {'all': bool, 'entities': set[str]} suppression for a subject key."""
    with cursor() as conn:
        rows = conn.execute(
            "SELECT entity_id FROM whitelist WHERE subject_key=?", (subject_key,)
        ).fetchall()
    suppress_all = any(r["entity_id"] is None for r in rows)
    entities = {r["entity_id"] for r in rows if r["entity_id"] is not None}
    return {"all": suppress_all, "entities": entities}


def delete_whitelist(wl_id: int) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM whitelist WHERE id=?", (wl_id,))


# --- Dispositions -----------------------------------------------------------

def add_disposition(screening_id: str, match_entity_id: str | None, disposition: str,
                    justification: str, analyst: str) -> dict:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO dispositions
                 (screening_id, match_entity_id, disposition, justification, analyst)
               VALUES (?,?,?,?,?)""",
            (screening_id, match_entity_id, disposition, justification, analyst),
        )
        r = conn.execute(
            "SELECT * FROM dispositions WHERE screening_id=? ORDER BY id DESC LIMIT 1",
            (screening_id,),
        ).fetchone()
    return dict(r)


def list_dispositions(screening_id: str) -> list[dict]:
    with cursor() as conn:
        rows = conn.execute(
            "SELECT * FROM dispositions WHERE screening_id=? ORDER BY id", (screening_id,)
        ).fetchall()
    return [dict(r) for r in rows]
