-- ============================================================================
-- Kilalanin screening backend — database schema
-- ----------------------------------------------------------------------------
-- Written for SQLite (zero-config demo) but portable to PostgreSQL: replace
-- INTEGER PRIMARY KEY AUTOINCREMENT with BIGSERIAL/IDENTITY, and TEXT
-- timestamps with TIMESTAMPTZ. Field names map to global AML/CFT data models
-- (US BSA/AML, EU AMLD 4/5/6, UK MLR, FATF, AU AML/CTF, NZ AML/CFT).
--
-- PII identifier columns (passport_no, national_id, date_of_birth) are stored
-- via the AES-256-GCM field encryption in app/crypto.py — see enc: prefix.
-- ============================================================================

-- Company tenants -------------------------------------------------------------
-- Every user and every screening asset is isolated to its Company. The join
-- `code` is the shared onboarding key coworkers enter at signup; the first
-- account to register a company becomes its master administrator.
CREATE TABLE IF NOT EXISTS companies (
    id            TEXT    PRIMARY KEY,          -- slug, e.g. acme-corp
    name          TEXT    NOT NULL,
    code          TEXT    NOT NULL UNIQUE,      -- shared join code (e.g. ACME-4Q7K)
    admin_email   TEXT,                         -- master administrator (first registrant)
    status        TEXT    NOT NULL DEFAULT 'active',  -- active | suspended (platform-level)
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_companies_code ON companies(code);

-- Reserved sentinel tenant for platform Super Admins ---------------------------
-- Super Admins are NOT tenant-less: they belong to a reserved company (id
-- 'SYSTEM_0000_GLOBAL_ADMIN') so that users.company_id is NEVER NULL and tenant
-- filters are always plain equality — no NULL three-valued logic, no "unowned"
-- rows to leak. See config.SYSTEM_TENANT_ID.
--
-- The row exists only to satisfy the users.company_id -> companies(id) foreign
-- key. It is NOT a customer: it is excluded from every tenant listing and
-- platform metric, its join code is unusable at signup, and no screening data is
-- ever written against it.
--
-- NOTE: the row is seeded from db._ensure_system_tenant(), NOT here. This file is
-- executescript'd at the very start of init_db(), before the additive column
-- migrations run — on a pre-tenancy database `companies` still lacks `status` at
-- that point, so an INSERT naming that column would abort startup.

-- Tenant onboarding requests -------------------------------------------------
-- A prospective business submits "Request Company Access" from the public page;
-- a System (Super) Admin reviews the queue and provisions the tenant + its first
-- Company Admin. No screening data is involved — this is pure platform metadata.
CREATE TABLE IF NOT EXISTS tenant_requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    requested_name TEXT    NOT NULL,             -- prospective company name
    contact_email  TEXT    NOT NULL,             -- becomes the Company Admin's email
    requested_code TEXT,                         -- optional preferred company id/code
    note           TEXT,                         -- optional free-text from the requester
    status         TEXT    NOT NULL DEFAULT 'pending',  -- pending | approved | rejected
    company_id     TEXT,                         -- set when approved & provisioned
    decided_by     TEXT,                         -- system-admin email that actioned it
    decided_at     TEXT,
    created_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tenant_requests_status ON tenant_requests(status);

-- Users / analysts -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT    NOT NULL UNIQUE,
    display_name  TEXT    NOT NULL,
    company       TEXT,                         -- legacy free-text label (kept for display)
    company_id    TEXT    REFERENCES companies(id) ON DELETE CASCADE,
    status        TEXT    NOT NULL DEFAULT 'active',  -- pending | active | declined
    password_hash TEXT    NOT NULL,          -- scrypt(salt, password)
    role          TEXT    NOT NULL DEFAULT 'analyst',  -- analyst | mlro | admin | system_admin
    -- 1 = platform Super Admin. Such a user is bound to the reserved sentinel
    -- tenant 'SYSTEM_0000_GLOBAL_ADMIN' (never NULL) — see config.SYSTEM_TENANT_ID.
    is_system_admin INTEGER NOT NULL DEFAULT 0,
    activation_token TEXT,                    -- one-time token for invited Company Admins to set a password
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
-- NOTE: idx_users_company is created in db._migrate_tenancy() AFTER the
-- company_id column is guaranteed to exist (pre-tenancy DBs lack it, and
-- CREATE TABLE IF NOT EXISTS won't add it).

-- Per-org configuration: risk appetite, thresholds, enabled modules ----------
CREATE TABLE IF NOT EXISTS settings (
    org_id             TEXT    PRIMARY KEY DEFAULT 'default',
    default_threshold  REAL    NOT NULL DEFAULT 0.80,     -- 0.60 .. 0.95
    category_weights   TEXT    NOT NULL,                  -- JSON {SANCTIONS:1.0,...}
    level_thresholds   TEXT    NOT NULL,                  -- JSON {CRITICAL:85,...}
    enabled_modules    TEXT    NOT NULL,                  -- JSON list of module keys
    regulatory_scope   TEXT    NOT NULL,                  -- JSON list e.g. ["US_BSA","EU_AMLD","UK_MLR"]
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Normalized watchlist entities (68k+ target across all sanctions sources) ---
CREATE TABLE IF NOT EXISTS entities (
    id            TEXT    PRIMARY KEY,          -- e.g. OFAC-SDN-12345
    category      TEXT    NOT NULL,             -- SANCTIONS | PEP | CRIMINAL | ADVERSE_MEDIA | REGULATORY
    entity_type   TEXT    NOT NULL DEFAULT 'individual', -- individual | entity | vessel | aircraft
    source        TEXT    NOT NULL,             -- OFAC SDN, EU Consolidated, UN SC, UK OFSI, ...
    primary_name  TEXT    NOT NULL,
    program       TEXT,                         -- sanctions program / list detail
    listing_ref   TEXT,                         -- source reference / notice id
    -- Encrypted identifier fields (nullable; many list entries omit them):
    date_of_birth TEXT,
    nationality   TEXT,
    passport_no   TEXT,
    national_id   TEXT,
    remarks       TEXT,
    record_hash   TEXT,                         -- SHA-256 of the source record, for delta processing
    source_updated_at TEXT,                     -- when the source last published this record
    -- 10-tier public-source taxonomy (see app/taxonomy.py):
    source_list_tier INTEGER,                   -- 1..10 logical tier
    source_list_code TEXT,                      -- e.g. OFAC-SDN, UNSC, BIS-EL, VARA-VASP
    ingested_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_entities_category ON entities(category);
CREATE INDEX IF NOT EXISTS idx_entities_source   ON entities(source);
CREATE INDEX IF NOT EXISTS idx_entities_primary_name ON entities(primary_name);
-- idx_entities_tier is created in db.init_db() AFTER the additive column
-- migration guarantees source_list_tier exists (pre-taxonomy DBs lack it).

-- Alternate spellings / aliases / AKAs, one row each -------------------------
CREATE TABLE IF NOT EXISTS entity_names (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id     TEXT    NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL,
    name_type     TEXT    NOT NULL DEFAULT 'aka', -- primary | aka | weak_alias | low_quality
    normalized    TEXT    NOT NULL                -- pre-normalized for fast candidate pre-filtering
);
CREATE INDEX IF NOT EXISTS idx_entity_names_norm ON entity_names(normalized);
CREATE INDEX IF NOT EXISTS idx_entity_names_eid  ON entity_names(entity_id);
CREATE INDEX IF NOT EXISTS idx_entity_names_name ON entity_names(name);

-- Ingestion run bookkeeping (cron jobs) --------------------------------------
CREATE TABLE IF NOT EXISTS ingestion_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,
    status        TEXT    NOT NULL,              -- ok | error | partial
    records       INTEGER NOT NULL DEFAULT 0,
    detail        TEXT,
    started_at    TEXT    NOT NULL,
    finished_at   TEXT
);

-- Conditional-GET cache (ETag / Last-Modified) per source, so a host whose file
-- hasn't changed since our last successful sync only has to answer a cheap 304
-- instead of re-serving the whole feed every cycle.
CREATE TABLE IF NOT EXISTS source_sync_meta (
    source_key    TEXT PRIMARY KEY,
    etag          TEXT,
    last_modified TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Delta processing ledger: per-run add/remove/update counts (hourly refresh) --
CREATE TABLE IF NOT EXISTS ingestion_deltas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,
    added         INTEGER NOT NULL DEFAULT 0,
    removed       INTEGER NOT NULL DEFAULT 0,
    updated       INTEGER NOT NULL DEFAULT 0,
    unchanged     INTEGER NOT NULL DEFAULT 0,
    run_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- "Good Guy" whitelist: permanently suppress future alerts for a cleared party.
-- A NULL entity_id suppresses ALL matches for the subject key; a specific
-- entity_id suppresses only that watchlist entity for that subject.
CREATE TABLE IF NOT EXISTS whitelist (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id    TEXT,                          -- tenant scope (subject_key is also company-namespaced)
    subject_key   TEXT    NOT NULL,             -- company-namespaced: "<company_id>|<normalized subject (+dob)>"
    subject_label TEXT    NOT NULL,             -- human-readable subject as entered
    entity_id     TEXT,                         -- NULL = suppress all; else specific entity
    reason        TEXT    NOT NULL,
    created_by    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(subject_key, entity_id)             -- per-company because subject_key carries company_id
);
CREATE INDEX IF NOT EXISTS idx_whitelist_subject ON whitelist(subject_key);

-- Atomic id sequences. A plain "SELECT COUNT(*) FROM screenings" then format is a
-- read-then-write race under concurrent screenings (two callers can compute the same
-- next id); this table lets db.next_case_id() / db.next_system_id() increment-and-read
-- in one BEGIN IMMEDIATE transaction instead.
-- Keyed by (company_id, name) rather than name alone so a per-tenant sequence (system_id)
-- and a global sequence (case_id, which lives under company_id='') can coexist without
-- two tenants' counters colliding on the primary key.
CREATE TABLE IF NOT EXISTS counters (
    company_id    TEXT    NOT NULL DEFAULT '',
    name          TEXT    NOT NULL,
    value         INTEGER NOT NULL,
    PRIMARY KEY (company_id, name)
);

-- Screening cases (one per POST /v1/screen) ----------------------------------
CREATE TABLE IF NOT EXISTS screenings (
    id            TEXT    PRIMARY KEY,          -- CASE-000841: internal cross-tenant key (FK target for matches/dispositions/audit); never shown to users
    company_id    TEXT,                         -- tenant isolation (FK-style; backfilled from owner)
    system_id     TEXT,                         -- SYSTEM-000001: per-tenant sequential internal id (db.next_system_id); NOT surfaced in the UI, search, or reports — kept only so no cross-tenant PK collision is possible
    client_case_id TEXT,                        -- analyst-entered custom Case ID (mandatory in UI)
    inquiry_ref   TEXT,                         -- analyst-entered Reference / Report ID
    batch_id      TEXT,
    subject_type  TEXT    NOT NULL,             -- individual | entity
    subject_name  TEXT    NOT NULL,
    subject_data  TEXT    NOT NULL,             -- JSON of the submitted payload (PII fields encrypted)
    threshold     REAL    NOT NULL,
    modules       TEXT    NOT NULL,             -- JSON list of screened modules
    risk_level    TEXT    NOT NULL,             -- HIGH | MEDIUM | LOW | CLEAR (CRITICAL deprecated -> HIGH)
    risk_score    INTEGER NOT NULL,
    hit_count     INTEGER NOT NULL DEFAULT 0,
    escalate      INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT 'To Be Reviewed', -- To Be Reviewed | Hit | No Match Found | Cleared | Blocked
    owner         TEXT    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_screenings_owner ON screenings(owner);
-- NOTE: idx_screenings_company_created is created in db._migrate_tenancy() AFTER
-- the company_id column is guaranteed to exist (pre-tenancy DBs lack it).
-- NOTE: idx_screenings_company_system is created in db._migrate_system_id_backfill()
-- AFTER the system_id column is guaranteed to exist (pre-feature DBs lack it). system_id
-- itself is internal-only (see the column comment above) and is not part of the
-- analyst-facing search (db.search_screenings searches client_case_id/inquiry_ref/subject_name).

-- Analyst dispositions on a case / alert (routing workflow) ------------------
CREATE TABLE IF NOT EXISTS dispositions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    screening_id  TEXT    NOT NULL REFERENCES screenings(id) ON DELETE CASCADE,
    match_entity_id TEXT,                        -- NULL = case-level disposition
    disposition   TEXT    NOT NULL,             -- FALSE_POSITIVE | POTENTIAL_MATCH | TRUE_MATCH | ESCALATED
    justification TEXT    NOT NULL,
    analyst       TEXT    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_dispositions_screening ON dispositions(screening_id);

-- Analyst dispositions on Google/open-source search results (advisory only —
-- kept separate from `dispositions` so closing a Google result never feeds
-- into the §4 hit-adjudication state machine / case status derivation).
CREATE TABLE IF NOT EXISTS google_dispositions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    screening_id  TEXT    NOT NULL REFERENCES screenings(id) ON DELETE CASCADE,
    result_url    TEXT    NOT NULL,
    result_title  TEXT,
    disposition   TEXT    NOT NULL,             -- FALSE_POSITIVE | TRUE_MATCH | PARTIAL_MATCH
    justification TEXT    NOT NULL,
    analyst       TEXT    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_google_dispositions_screening ON google_dispositions(screening_id);

-- Individual matches attached to a screening ---------------------------------
CREATE TABLE IF NOT EXISTS matches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    screening_id  TEXT    NOT NULL REFERENCES screenings(id) ON DELETE CASCADE,
    entity_id     TEXT,
    matched_name  TEXT    NOT NULL,
    category      TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    program       TEXT,
    listing_ref   TEXT,
    score         REAL    NOT NULL,             -- 0..1 fuzzy similarity
    matched_identifiers TEXT,                   -- JSON list
    missing_identifiers TEXT,                   -- JSON list
    source_list_tier INTEGER,                   -- which taxonomy tier this hit came from
    source_list_code TEXT,                      -- which specific list/database triggered
    narrative     TEXT                          -- AI compliance narrative
);
CREATE INDEX IF NOT EXISTS idx_matches_screening ON matches(screening_id);

-- Ongoing monitoring schedules -----------------------------------------------
CREATE TABLE IF NOT EXISTS monitoring (
    id            TEXT    PRIMARY KEY,          -- MON-0001
    company_id    TEXT,                         -- tenant isolation (backfilled in db._migrate_monitoring_tenancy())
    screening_id  TEXT    REFERENCES screenings(id) ON DELETE SET NULL,
    subject_name  TEXT    NOT NULL,
    subject_data  TEXT    NOT NULL,             -- JSON re-screen payload
    frequency     TEXT    NOT NULL,             -- daily | weekly | monthly
    threshold     REAL    NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    owner         TEXT    NOT NULL,
    next_run_at   TEXT    NOT NULL,
    last_run_at   TEXT,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
-- NOTE: idx_monitoring_company is created in db._migrate_monitoring_tenancy() AFTER
-- the company_id column is guaranteed to exist (pre-tenancy DBs lack it).

-- Tamper-evident audit ledger (SHA-256 hash chain) ---------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    seq           INTEGER PRIMARY KEY,          -- monotonically increasing sequence
    action        TEXT    NOT NULL,             -- SCREEN_PERFORMED | ANALYST_NOTE | STATUS_CHANGE | OVERRIDE | SETTINGS_CHANGE | LOGIN
    actor         TEXT    NOT NULL,
    resource_type TEXT    NOT NULL,
    resource_id   TEXT    NOT NULL,
    payload       TEXT    NOT NULL,             -- canonical JSON of the hashed material
    recorded_at   TEXT    NOT NULL,
    prev_hash     TEXT    NOT NULL,             -- SHA-256 hex of previous entry (genesis = 64 zeros)
    entry_hash    TEXT    NOT NULL              -- SHA-256(prev_hash || canonical(payload))
);

-- Cross-process cache invalidation outbox --------------------------------------
-- Workers hold their own in-memory caches (see cache.py). A write on worker 2
-- appends a row here inside the SAME transaction as the write itself; every
-- other worker sweeps this table and drops the key locally. See invalidation.py.
--
-- `id` is AUTOINCREMENT, and that keyword is load-bearing rather than habit. A
-- plain INTEGER PRIMARY KEY is a rowid alias, and SQLite REUSES the largest
-- rowid after the row holding it is deleted. Since the reaper deletes old rows
-- from the tail of this table, a reused id could land at or below a worker's
-- cursor, and that worker would never see the event. AUTOINCREMENT is what
-- makes the id strictly monotonic and never reused, so a cursor is sound.
CREATE TABLE IF NOT EXISTS cache_invalidations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel    TEXT NOT NULL,                          -- logical cache, e.g. 'tenant_status'
    key        TEXT NOT NULL,                          -- entry to drop, e.g. a company_id
    origin     TEXT NOT NULL,                          -- publishing pid — observability only
    created_at TEXT NOT NULL DEFAULT (datetime('now')) -- reaper input; NOT the read cursor
);
-- The reaper's predicate. Readers seek by `id`, which is the rowid and needs no
-- index of its own.
CREATE INDEX IF NOT EXISTS idx_cache_invalidations_created ON cache_invalidations(created_at);
