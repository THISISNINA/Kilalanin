"""SQLite data-access layer: thin query helpers over sqlite3, WAL mode, one connection per call (FastAPI runs sync endpoints in a threadpool)."""

from __future__ import annotations

import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import cache, config, demo, invalidation
from .audit import GENESIS_HASH, build_entry
from .crypto import DecryptionError, decrypt_field, encrypt_field, recover_legacy_field

_INIT_LOCK = threading.Lock()
# Process-local perf optimization only; correctness comes from BEGIN IMMEDIATE in append_audit(), not this lock.
_LEDGER_LOCK = threading.Lock()

# Only spent once per brand-new database (WAL is persistent thereafter); the retry budget just needs to outlast a sibling worker's conversion.
_WAL_CONVERT_ATTEMPTS = 10


def _ensure_wal(conn: sqlite3.Connection) -> None:
    """Put the database into WAL, tolerating other workers racing to do the same at startup.

    Reading journal_mode never blocks, so it's safe as the fast path; converting needs a brief
    EXCLUSIVE lock that SQLite won't wait for via busy_timeout, so losing the race just means a
    sibling already converted the file - re-read and return rather than hammering the pragma.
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
    # Never degrade silently to rollback-journal mode - WAL is what keeps readers from blocking the writer.
    raise sqlite3.OperationalError(
        f"Could not enable WAL on {config.DB_PATH} after {_WAL_CONVERT_ATTEMPTS} attempts. "
        "Another process is holding the database exclusively, or the file lives on a "
        "filesystem that cannot support WAL (WAL requires local disk - not NFS/SMB)."
    )


def connect() -> sqlite3.Connection:
    """Open a short-lived, per-call connection. WAL requires every connection on the SAME HOST
    (wal-index is shared memory, not network-safe) - many worker PROCESSES are fine, many
    machines are not. A demo-session token transparently routes to that visitor's private
    in-memory workspace instead of this file - see demo.py.
    """
    if demo.active():
        return demo.session_connection()
    conn = sqlite3.connect(
        config.DB_PATH,
        check_same_thread=False,
        timeout=config.SQLITE_BUSY_TIMEOUT_MS / 1000,  # this IS sqlite3_busy_timeout
    )
    conn.row_factory = sqlite3.Row
    # redundant with timeout= above on purpose: survives if the connection is later handed to code that skips the driver default
    conn.execute(f"PRAGMA busy_timeout={config.SQLITE_BUSY_TIMEOUT_MS};")
    _ensure_wal(conn)
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def cursor():
    """Deferred-transaction connection for reads or writes that don't depend on a prior read in
    the same body - use writer() if they do."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()  # explicit for legibility; close() would roll back implicitly anyway
        raise
    finally:
        conn.close()


@contextmanager
def writer():
    """Serialized write transaction (BEGIN IMMEDIATE) for read-then-write sequences - a bare
    SELECT under cursor() takes no lock, so a plain deferred transaction can race another writer
    or deadlock on upgrade (SQLITE_BUSY, which busy_timeout does not cover). Hold this only for
    the read-modify-write itself, never across an LLM call or HTTP fetch.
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
    """Guarantee the reserved sentinel tenant row exists (covers DBs created before the sentinel
    existed; schema.sql seeds it on fresh installs)."""
    conn.execute(
        "INSERT OR IGNORE INTO companies (id, name, code, admin_email, status) "
        "VALUES (?,?,?,NULL,'active')",
        (config.SYSTEM_TENANT_ID, config.SYSTEM_TENANT_NAME, config.SYSTEM_TENANT_CODE),
    )


def _migrate_system_admins(conn) -> int:
    """Move Super Admins off NULL company_id onto the sentinel tenant. Must run before the legacy
    grandfathering below, or a Super Admin left on NULL gets silently adopted into an
    auto-created company."""
    cur = conn.execute(
        "UPDATE users SET company_id=? WHERE is_system_admin=1 AND company_id IS NULL",
        (config.SYSTEM_TENANT_ID,),
    )
    return cur.rowcount or 0


def _migrate_tenancy(conn) -> None:
    """Additive migration + backfill so pre-tenancy databases keep working: each legacy
    `company` label becomes a Company, and the earliest registrant becomes its admin."""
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_company ON users(company_id)")
    # Serves the tenant-scoped case ledger query without a full-table scan per dashboard load.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_screenings_company_created "
        "ON screenings(company_id, created_at)"
    )

    # Sentinel tenant first, then rehome Super Admins - both must precede the legacy sweep below.
    _ensure_system_tenant(conn)
    _migrate_system_admins(conn)

    # is_system_admin=0 guards against a Super Admin ever being grandfathered into a customer tenant.
    legacy = conn.execute(
        "SELECT id, email, display_name, company, created_at FROM users "
        "WHERE company_id IS NULL AND is_system_admin=0 ORDER BY id"
    ).fetchall()
    if not legacy:
        return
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
    """CLAUDE.md §3: fold legacy CRITICAL rows into HIGH and strip CRITICAL from stored
    level_thresholds JSON."""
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
    """CLAUDE.md §4: reopens Cleared/Blocked cases that still have open hits under the current
    derivation (legacy always-flip endpoint artifact)."""
    # A case-level closing disposition only counts as bulk adjudication when it's the LATEST closing action.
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


def _migrate_reencrypt_stale_pii(conn) -> None:
    """Re-encrypt entity PII fields (date_of_birth/passport_no/national_id) that were encrypted
    under the dev-fallback key before this environment had a real KILALA_DATA_KEY set.

    Before this fix, upsert_entity() never refreshed these columns on a re-sync (ON CONFLICT
    DO UPDATE omitted them), so a record ingested once under the fallback key stayed
    permanently undecryptable to a server started with a real key - and the screening path
    used to treat that as a reason to drop the whole candidate from matching (see
    services._candidate_from_row / DecryptionError). This repairs existing rows in place;
    upsert_entity now keeps them current on every future sync.
    """
    rows = conn.execute(
        "SELECT id, date_of_birth, passport_no, national_id FROM entities "
        "WHERE date_of_birth IS NOT NULL OR passport_no IS NOT NULL OR national_id IS NOT NULL"
    ).fetchall()
    fixed = 0
    for r in rows:
        patch = {}
        for col in ("date_of_birth", "passport_no", "national_id"):
            token = r[col]
            if token is None:
                continue
            try:
                decrypt_field(token)  # already readable under the active key - leave it alone
            except DecryptionError:
                plaintext = recover_legacy_field(token)
                if plaintext is not None:
                    patch[col] = encrypt_field(plaintext)
        if patch:
            set_clause = ", ".join(f"{col}=?" for col in patch)
            conn.execute(
                f"UPDATE entities SET {set_clause} WHERE id=?",
                (*patch.values(), r["id"]),
            )
            fixed += 1
    if fixed:
        logging.getLogger("kilalanin.db").warning(
            "Re-encrypted stale-key PII on %d entities (were undecryptable under the active "
            "KILALA_DATA_KEY, recovered via the dev-fallback key).", fixed,
        )


def _migrate_monitoring_tenancy(conn) -> None:
    """Add company_id to monitoring so schedules are tenant-scoped like every other resource -
    previously only a free-text 'owner' display name was stored, which any authenticated user of
    any company could read/pause/trigger by guessing sequential MON-0001 ids (cross-tenant IDOR)."""
    is_new = "company_id" not in _columns(conn, "monitoring")
    if is_new:
        conn.execute("ALTER TABLE monitoring ADD COLUMN company_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_monitoring_company ON monitoring(company_id)")
    if not is_new:
        return
    # Backfill from the linked screening's tenant where one exists...
    conn.execute(
        """UPDATE monitoring SET company_id = (
               SELECT s.company_id FROM screenings s WHERE s.id = monitoring.screening_id
           ) WHERE company_id IS NULL AND screening_id IS NOT NULL"""
    )
    # ...otherwise best-effort match on a uniquely-named owner; ambiguous or unmatched rows stay NULL and become invisible to every tenant (fail closed) rather than visible to all of them.
    conn.execute(
        """UPDATE monitoring SET company_id = (
               SELECT u.company_id FROM users u WHERE u.display_name = monitoring.owner
           ) WHERE company_id IS NULL
             AND (SELECT COUNT(*) FROM users u2 WHERE u2.display_name = monitoring.owner) = 1"""
    )


def _migrate_case_id_counter(conn) -> None:
    """Seed the atomic case-id counter from the highest existing CASE-NNNNNN id, so a database
    upgrading from the old COUNT(*)-based scheme can't mint an id that collides with one already
    on disk. Global (not per-tenant), so it lives under company_id='' in the composite-keyed
    counters table."""
    if conn.execute("SELECT 1 FROM counters WHERE company_id='' AND name='case_id'").fetchone():
        return
    row = conn.execute(
        "SELECT MAX(CAST(SUBSTR(id, 6) AS INTEGER)) AS n FROM screenings WHERE id LIKE 'CASE-%'"
    ).fetchone()
    conn.execute(
        "INSERT INTO counters (company_id, name, value) VALUES ('', 'case_id', ?)",
        (row["n"] or 0,),
    )


def _migrate_counters_composite_key(conn) -> None:
    """counters used to be keyed by name alone (fine when the only row was the global case_id
    sequence); the new per-tenant system_id sequence needs (company_id, name) as a composite key
    so two companies can both hold value=1 under name='system_id' without a primary-key collision.
    SQLite can't ALTER a PRIMARY KEY in place, so this rebuilds the table and re-homes existing
    rows under company_id='' (the prior, implicitly-global scope)."""
    if "company_id" in _columns(conn, "counters"):
        return
    rows = conn.execute("SELECT name, value FROM counters").fetchall()
    conn.execute("ALTER TABLE counters RENAME TO counters_old")
    conn.execute(
        """CREATE TABLE counters (
               company_id TEXT    NOT NULL DEFAULT '',
               name       TEXT    NOT NULL,
               value      INTEGER NOT NULL,
               PRIMARY KEY (company_id, name)
           )"""
    )
    conn.executemany(
        "INSERT INTO counters (company_id, name, value) VALUES ('', ?, ?)",
        [(r["name"], r["value"]) for r in rows],
    )
    conn.execute("DROP TABLE counters_old")


def _migrate_system_id_backfill(conn) -> None:
    """Give every pre-existing screening a per-tenant display id (SYSTEM-NNNNNN) and seed each
    company's counter to match, so a database upgrading to this feature can't mint a system_id
    that collides with one already assigned, and every company's search-by-system-id has the
    column populated from day one."""
    if "system_id" not in _columns(conn, "screenings"):
        conn.execute("ALTER TABLE screenings ADD COLUMN system_id TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_screenings_company_system "
        "ON screenings(company_id, system_id)"
    )
    companies = conn.execute(
        "SELECT DISTINCT IFNULL(company_id, '') AS cid FROM screenings WHERE system_id IS NULL"
    ).fetchall()
    for row in companies:
        cid = row["cid"]
        existing = conn.execute(
            "SELECT value FROM counters WHERE company_id=? AND name='system_id'", (cid,)
        ).fetchone()
        n = existing["value"] if existing else 0
        pending = conn.execute(
            "SELECT id FROM screenings WHERE IFNULL(company_id,'')=? AND system_id IS NULL "
            "ORDER BY created_at, id",
            (cid,),
        ).fetchall()
        for r in pending:
            n += 1
            conn.execute(
                "UPDATE screenings SET system_id=? WHERE id=?", (f"SYSTEM-{n:06d}", r["id"])
            )
        conn.execute(
            "INSERT INTO counters (company_id, name, value) VALUES (?, 'system_id', ?) "
            "ON CONFLICT(company_id, name) DO UPDATE SET value=excluded.value",
            (cid, n),
        )


def init_db() -> None:
    """Create tables and seed default settings if absent."""
    with _INIT_LOCK, cursor() as conn:
        conn.executescript(config.SCHEMA_PATH.read_text())
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        if "record_hash" not in cols:
            conn.execute("ALTER TABLE entities ADD COLUMN record_hash TEXT")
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
        _migrate_reencrypt_stale_pii(conn)
        _migrate_monitoring_tenancy(conn)
        _migrate_counters_composite_key(conn)
        _migrate_case_id_counter(conn)
        _migrate_system_id_backfill(conn)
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
                 category=excluded.category, entity_type=excluded.entity_type, source=excluded.source,
                 primary_name=excluded.primary_name, program=excluded.program,
                 listing_ref=excluded.listing_ref, remarks=excluded.remarks,
                 date_of_birth=excluded.date_of_birth, nationality=excluded.nationality,
                 passport_no=excluded.passport_no, national_id=excluded.national_id,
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


def bulk_upsert_entities(records: list[tuple[dict, list[dict]]]) -> int:
    """Same upsert semantics as upsert_entity(), batched into ONE transaction - used to load the
    bundled sanctions snapshot (tens of thousands of rows) where upsert_entity's per-row
    cursor()/commit would take minutes and blow past a platform's boot health-check window."""
    if not records:
        return 0
    with cursor() as conn:
        for entity, _ in records:
            entity.setdefault("record_hash", None)
            entity.setdefault("source_list_tier", None)
            entity.setdefault("source_list_code", None)
        conn.executemany(
            """INSERT INTO entities
                 (id, category, entity_type, source, primary_name, program, listing_ref,
                  date_of_birth, nationality, passport_no, national_id, remarks,
                  record_hash, source_updated_at, source_list_tier, source_list_code)
               VALUES (:id,:category,:entity_type,:source,:primary_name,:program,:listing_ref,
                       :date_of_birth,:nationality,:passport_no,:national_id,:remarks,
                       :record_hash,:source_updated_at,:source_list_tier,:source_list_code)
               ON CONFLICT(id) DO UPDATE SET
                 category=excluded.category, entity_type=excluded.entity_type, source=excluded.source,
                 primary_name=excluded.primary_name, program=excluded.program,
                 listing_ref=excluded.listing_ref, remarks=excluded.remarks,
                 date_of_birth=excluded.date_of_birth, nationality=excluded.nationality,
                 passport_no=excluded.passport_no, national_id=excluded.national_id,
                 record_hash=excluded.record_hash,
                 source_list_tier=excluded.source_list_tier,
                 source_list_code=excluded.source_list_code,
                 source_updated_at=excluded.source_updated_at, ingested_at=datetime('now')""",
            [e for e, _ in records],
        )
        ids = [(e["id"],) for e, _ in records]
        conn.executemany("DELETE FROM entity_names WHERE entity_id=?", ids)
        name_rows = [
            (e["id"], n["name"], n["name_type"], n["normalized"])
            for e, names in records for n in names
        ]
        conn.executemany(
            "INSERT INTO entity_names (entity_id, name, name_type, normalized) VALUES (?,?,?,?)",
            name_rows,
        )
    return len(records)


def load_candidates(categories: list[str] | None,
                    tiers: list[int] | None = None) -> list[sqlite3.Row]:
    """Load entities (with their names), filtered by category and/or taxonomy tier; pass either,
    both, or neither."""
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
    """Cheap fingerprint of the candidate store for screen-cache keying - changes on any
    ingestion insert/update/delete, so a cached match set can never survive a watchlist
    refresh."""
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
    """Count of entities per (tier, code) - powers the taxonomy dashboard."""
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


def next_case_id() -> str:
    # writer() (BEGIN IMMEDIATE), not cursor(): a COUNT(*)-then-format under a bare deferred transaction is a read-then-write race - two concurrent screenings can compute the same id and the second INSERT then 500s on the screenings.id primary key. The increment is held only for this one short transaction, never across the insert or any LLM call. This is the internal, globally-unique key (FK target for matches/dispositions/audit) - not what's shown to analysts. See next_system_id() for the per-tenant display id.
    with writer() as conn:
        conn.execute(
            "INSERT INTO counters (company_id, name, value) VALUES ('', 'case_id', 1) "
            "ON CONFLICT(company_id, name) DO UPDATE SET value = value + 1"
        )
        n = conn.execute(
            "SELECT value FROM counters WHERE company_id='' AND name='case_id'"
        ).fetchone()["value"]
    return f"CASE-{n:06d}"


def next_system_id(conn: sqlite3.Connection, company_id: str | None) -> str:
    """Per-tenant sequential internal id (SYSTEM-000001) - never surfaced to the UI, search, or
    reports (see routers/screen.py, which pops it before returning any case JSON). It exists only
    so screenings.system_id can be assigned without a cross-tenant collision, scoped by
    (company_id, 'system_id') in counters so two different companies can each land on
    SYSTEM-000001 (the actual cross-tenant-unique key stays screenings.id / next_case_id()).

    Must be called with a connection already inside a writer() transaction (BEGIN IMMEDIATE):
    a bare cursor() read-then-write here would race two concurrent screenings for the same
    tenant, exactly like the old COUNT(*)-based next_case_id() used to.
    """
    key = company_id or ""
    conn.execute(
        "INSERT INTO counters (company_id, name, value) VALUES (?, 'system_id', 1) "
        "ON CONFLICT(company_id, name) DO UPDATE SET value = value + 1",
        (key,),
    )
    n = conn.execute(
        "SELECT value FROM counters WHERE company_id=? AND name='system_id'", (key,)
    ).fetchone()["value"]
    return f"SYSTEM-{n:06d}"


def insert_screening(screening: dict, matches: list[dict]) -> None:
    # §3 write-guard: CRITICAL must never reach storage - fold via the one sanctioned normaliser.
    from .matching.risk import normalize_level

    # writer(), not cursor(): next_system_id() is a read-then-write against the per-tenant counter and must be atomic with this insert, same reasoning as next_case_id() above.
    with writer() as conn:
        screening.setdefault("company_id", None)
        screening.setdefault("client_case_id", None)
        screening["risk_level"] = normalize_level(screening.get("risk_level"))
        screening["system_id"] = next_system_id(conn, screening.get("company_id"))
        conn.execute(
            """INSERT INTO screenings
                 (id, company_id, system_id, client_case_id, inquiry_ref, batch_id, subject_type,
                  subject_name, subject_data, threshold, modules, risk_level, risk_score,
                  hit_count, escalate, status, owner)
               VALUES (:id,:company_id,:system_id,:client_case_id,:inquiry_ref,:batch_id,:subject_type,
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
    # Join back to the watchlist entity so the case view can show why the name matched (DOB/passport/nationality).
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


def search_screenings(company_id: str, query: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """Tenant-locked search across the analyst-facing lookup fields: manual CASE ID, REFERENCE,
    SUBJECT (the internal system_id column is deliberately excluded - it's never surfaced to end
    users at all, see routers/screen.py). company_id is mandatory and ANDed into every branch of
    the OR, so two tenants holding the identical CASE_ID/REFERENCE/SUBJECT text never see each
    other's rows. A missing company_id fails closed to no results rather than ever searching
    cross-tenant."""
    if not company_id:
        return []
    like = f"%{query}%"
    with cursor() as conn:
        rows = conn.execute(
            _LEDGER_SELECT + """ WHERE s.company_id = ? AND (
                s.client_case_id LIKE ? OR
                s.inquiry_ref LIKE ? OR
                s.subject_name LIKE ?
            ) ORDER BY s.created_at DESC LIMIT ? OFFSET ?""",
            (company_id, like, like, like, limit, offset),
        ).fetchall()
    return [_with_match_percent(r) for r in rows]


def update_screening_status(case_id: str, status: str) -> None:
    with cursor() as conn:
        conn.execute("UPDATE screenings SET status=? WHERE id=?", (status, case_id))


# POTENTIAL_MATCH and ESCALATED are interim flags, not closures.
CLOSING_DISPOSITIONS = ("FALSE_POSITIVE", "TRUE_MATCH")

# Only writable when every hit is adjudicated (CLAUDE.md §4).
CLOSED_STATUSES = ("Cleared", "Blocked")


def screening_resolution(screening_id: str) -> dict:
    """CLAUDE.md §4 derivation of how many of a case's matches are adjudicated; a case-level
    closing disposition only counts as bulk-closing when it's the latest closing action."""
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


def insert_monitoring(mon: dict) -> None:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO monitoring
                 (id, company_id, screening_id, subject_name, subject_data, frequency, threshold,
                  active, owner, next_run_at)
               VALUES (:id,:company_id,:screening_id,:subject_name,:subject_data,:frequency,:threshold,
                       :active,:owner,:next_run_at)""",
            mon,
        )


def list_monitoring(company_id: str | None = None) -> list[dict]:
    """Tenant-scoped by default. `company_id=None` returns every schedule platform-wide and must
    only be used by trusted internal callers (e.g. the monitoring scheduler job), never a route
    that returns results straight to a tenant user."""
    with cursor() as conn:
        if company_id:
            rows = conn.execute(
                "SELECT * FROM monitoring WHERE company_id=? ORDER BY next_run_at", (company_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM monitoring ORDER BY next_run_at").fetchall()
    return [dict(r) for r in rows]


def get_monitoring(mon_id: str) -> dict | None:
    with cursor() as conn:
        row = conn.execute("SELECT * FROM monitoring WHERE id=?", (mon_id,)).fetchone()
    return dict(row) if row else None


def set_monitoring_active(mon_id: str, active: bool) -> None:
    with cursor() as conn:
        conn.execute("UPDATE monitoring SET active=? WHERE id=?", (1 if active else 0, mon_id))


def next_monitoring_id() -> str:
    with cursor() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM monitoring").fetchone()["c"]
    return f"MON-{n + 1:04d}"


def append_audit(action: str, actor: str, resource_type: str, resource_id: str, payload: dict) -> dict:
    """Append a hash-chained entry; the tail read and insert must be one atomic step (writer()),
    since both seq and prev_hash derive from the current tail and a plain lock can't serialize
    across uvicorn worker processes."""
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
    """Tenant-scoped ledger read: the hash chain is global, but only entries whose resource
    (case id or user email) belongs to the company are returned."""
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


def sync_status_by_source(active_names: set[str] | list[str] | None = None) -> list[dict]:
    """Latest run per source (status + records + when). `active_names` should be the
    current source names from ingestion.sources - when given, rows for sources that
    have since been removed from that registry (e.g. a discontinued feed) are excluded
    so the health check never shows a stale/historical source as if it were still live."""
    query = """SELECT source, status, records, detail, finished_at FROM ingestion_runs r
               WHERE id = (SELECT MAX(id) FROM ingestion_runs WHERE source = r.source)"""
    params: tuple = ()
    if active_names is not None:
        names = list(active_names)
        if not names:
            return []
        query += f" AND source IN ({','.join('?' for _ in names)})"
        params = tuple(names)
    query += " ORDER BY source"
    with cursor() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_source_sync_meta(source_key: str) -> dict | None:
    """Cached ETag / Last-Modified for a source's last successful download, so the next
    sync can send a conditional GET and skip re-downloading an unchanged file."""
    with cursor() as conn:
        r = conn.execute(
            "SELECT etag, last_modified FROM source_sync_meta WHERE source_key=?",
            (source_key,),
        ).fetchone()
    return dict(r) if r else None


def set_source_sync_meta(source_key: str, *, etag: str | None, last_modified: str | None) -> None:
    if not etag and not last_modified:
        return
    with cursor() as conn:
        conn.execute(
            """INSERT INTO source_sync_meta (source_key, etag, last_modified, updated_at)
               VALUES (?,?,?,datetime('now'))
               ON CONFLICT(source_key) DO UPDATE SET
                 etag=excluded.etag, last_modified=excluded.last_modified, updated_at=excluded.updated_at""",
            (source_key, etag, last_modified),
        )


def recent_activity(company_id: str, limit: int = 25) -> list[dict]:
    """Unified, tenant-scoped, time-ordered feed of screenings, dispositions/escalations and
    user access decisions for the Latest Activity History."""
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


def analytics(since: str | None, company_id: str | None = None) -> dict:
    """Aggregate screening + disposition metrics, optionally since a SQLite datetime string
    and/or scoped to a tenant."""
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


def create_company(name: str, admin_email: str, preferred_id: str | None = None,
                   preferred_code: str | None = None) -> dict:
    """Create a Company tenant with a unique slug id + shared join code; uses writer() because
    the uniqueness loops below are read-then-write (check-then-claim) and would otherwise race
    under concurrent approvals."""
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
    """Suspend or reactivate a tenant (enforced in deps.require_active); invalidates both the
    in-transaction outbox event (for sibling workers) and this process's local cache entry
    after commit."""
    if company_id == config.SYSTEM_TENANT_ID:
        # Suspending the sentinel would lock every Super Admin out with no way back in.
        raise ValueError("The reserved system tenant cannot change status.")
    with writer() as conn:
        conn.execute("UPDATE companies SET status=? WHERE id=?", (status, company_id))
        invalidation.publish(conn, invalidation.TENANT_STATUS, company_id)
        r = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    cache.invalidate_tenant_status(company_id)
    return dict(r) if r else None


def list_companies_with_stats() -> list[dict]:
    """All tenants + status + user counts; deliberately excludes screening/client data to keep
    the super-admin view GDPR/AML privacy-safe."""
    with cursor() as conn:
        # The sentinel tenant is platform plumbing, not a customer - never list it.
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
    """Aggregate platform totals for the System Admin dashboard; company counts exclude the
    sentinel tenant."""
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


def create_system_admin(email: str, display_name: str, password_hash: str) -> dict:
    """Provision a platform Super Admin bound to the sentinel tenant (never NULL); idempotent
    upsert on email."""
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
    """Single-column status read - the cache-miss path for company_status()."""
    with cursor() as conn:
        r = conn.execute(
            "SELECT status FROM companies WHERE id=?", (company_id,)
        ).fetchone()
    return r["status"] if r else None


def company_status(company_id: str) -> str | None:
    """A tenant's platform status ('active' | 'suspended'), cached briefly; runs on every
    authenticated request via require_active, so writes go through set_company_status() to
    invalidate immediately rather than waiting out the TTL."""
    return cache.tenant_status(company_id, _load_company_status)


def get_company_by_code(code: str) -> dict | None:
    """Resolve a tenant by its shared join code (public signup path); the sentinel tenant is
    unjoinable."""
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


def add_google_disposition(screening_id: str, result_url: str, result_title: str | None,
                           disposition: str, justification: str, analyst: str) -> dict:
    """Advisory closure of a Google/open-source search result - never touches
    `dispositions` or case status (see google_dispositions in schema.sql)."""
    with cursor() as conn:
        conn.execute(
            """INSERT INTO google_dispositions
                 (screening_id, result_url, result_title, disposition, justification, analyst)
               VALUES (?,?,?,?,?,?)""",
            (screening_id, result_url, result_title, disposition, justification, analyst),
        )
        r = conn.execute(
            "SELECT * FROM google_dispositions WHERE screening_id=? ORDER BY id DESC LIMIT 1",
            (screening_id,),
        ).fetchone()
    return dict(r)


def list_google_dispositions(screening_id: str) -> list[dict]:
    with cursor() as conn:
        rows = conn.execute(
            "SELECT * FROM google_dispositions WHERE screening_id=? ORDER BY id", (screening_id,)
        ).fetchall()
    return [dict(r) for r in rows]
