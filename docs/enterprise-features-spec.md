# Kilalanin - Enterprise Feature Specification
### World-Check / LexisNexis-grade roadmap: schema + UI configuration drafts

Status: **DRAFT for review** · Author: engineering · Date: 2026-07-16

This document drafts the database schema and UI configuration for the four
enterprise enhancements (spec §6). Everything below follows the platform's
existing conventions:

* SQLite, single host, WAL - scale by uvicorn worker **processes**, never
  multiple machines. All new tables get an `AUTOINCREMENT` integer PK or a
  generated TEXT id consistent with `backend/schema.sql`.
* Tenant isolation via `company_id` FK on every analyst-facing row (the
  `SYSTEM_0000_GLOBAL_ADMIN` sentinel applies - no NULL `company_id`).
* PII columns encrypted with `crypto.encrypt_field` (as `entities` does today).
* Every analyst action appended to the hash-chained `audit_log`.
* Cross-process cache invalidation through the `cache_invalidations` outbox.

---

## 1. Adverse Media / Negative-News Filtering

Kilalanin already has the ingredients: `web_search.py` + `news_providers.py`
fetch open-source results, the local Llama 3.1 engine (`ai/local_llm.py`)
classifies text offline, and `sources.ADVERSE_MEDIA_CATEGORIES` defines a
16-category risk taxonomy. What is missing is **persistence + structured
categorization** so flagged articles become case evidence.

### Schema

```sql
-- One row per article surfaced for a screening subject.
CREATE TABLE IF NOT EXISTS adverse_media_hits (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  screening_id  TEXT NOT NULL REFERENCES screenings(id),
  company_id    TEXT NOT NULL REFERENCES companies(id),
  url           TEXT NOT NULL,
  domain        TEXT,
  title         TEXT NOT NULL,
  snippet       TEXT,
  published_at  TEXT,                      -- ISO date from the provider
  provider      TEXT NOT NULL,             -- newsapi | gdelt | gnews | google
  -- AI classification (local LLM; engine + version recorded for auditability)
  risk_category TEXT,                      -- one of sources.ADVERSE_MEDIA_CATEGORIES
                                           -- (financial_crime, corruption, narcotics → trafficking, …)
  relevance     REAL,                      -- 0..1: is this the same person/entity?
  sentiment     TEXT CHECK (sentiment IN ('adverse','neutral','positive')),
  ai_engine     TEXT,                      -- e.g. 'local:llama3.1'
  ai_rationale  TEXT,                      -- one-line "why categorized so"
  -- Analyst adjudication (mirrors the Google-tab flag toggle, now persisted)
  flagged       INTEGER NOT NULL DEFAULT 0,
  flagged_by    TEXT,
  flagged_at    TEXT,
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_am_screening ON adverse_media_hits(screening_id);
CREATE INDEX IF NOT EXISTS idx_am_category  ON adverse_media_hits(company_id, risk_category);
```

### Pipeline

`POST /v1/screen` (async task) → after watchlist matching, a bounded
sub-task queries the news providers → each result goes through one local-LLM
call: *"Is this article about {subject}? Which risk category? Adverse?"* →
rows inserted with `relevance` + `risk_category`. The AI semaphore in
`jobs.py` already bounds concurrent LLM calls - reuse it.

### UI configuration

* **Case deep-dive → Google Search tab** grows a category chip per row
  (`Financial Crime`, `Corruption`, `Narcotics/Trafficking`, `Regulatory
  Action`, …) and the flag toggle now persists via
  `POST /v1/screen/{id}/media/{hit_id}/flag`.
* **Screening Configuration** panel: per-workspace multi-select of the
  categories that count toward risk (stored in `settings.category_weights`
  as `ADVERSE_MEDIA:<category>` sub-weights).
* Flagged hits feed the risk engine as `ADVERSE_MEDIA` MatchResults so the
  composite score reflects confirmed negative news.

---

## 2. PEP Classification Tiers

The 10-tier source taxonomy has one PEP bucket (Tier 8). Enterprise-grade
screening needs **structured PEP levels** on the entity itself.

### Schema

```sql
-- Extend the watchlist store (ALTER TABLE + backfill migration, following
-- the source_list_tier/backfill_taxonomy() precedent in db.py):
ALTER TABLE entities ADD COLUMN pep_tier INTEGER;        -- 1 | 2 | 3 | NULL
ALTER TABLE entities ADD COLUMN pep_role TEXT;           -- 'Head of State', 'Senator', …
ALTER TABLE entities ADD COLUMN pep_country TEXT;        -- jurisdiction of function
ALTER TABLE entities ADD COLUMN pep_since TEXT;          -- date function assumed
ALTER TABLE entities ADD COLUMN pep_until TEXT;          -- NULL while in office

-- Tier definitions are code, not data (mirrors taxonomy.TIERS):
--   Tier 1: Heads of State/Government, Cabinet, party leadership, SOE chiefs
--   Tier 2: Senior judiciary, military brass, ambassadors, central bankers
--   Tier 3: Regional/local government, municipal officials
--   (+ RCA: relatives & close associates - carried as pep_role='RCA of <name>')
```

### Risk-engine hook

`risk.OVERRIDE_FLOOR` already floors PEP hits from high-priority lists at
HIGH. Extend the override matrix with the PEP tier:

| Condition                                   | Floor    |
|---------------------------------------------|----------|
| score ≥ 0.95 ∧ pep_tier = 1                 | CRITICAL |
| score ≥ 0.95 ∧ pep_tier = 2                 | HIGH     |
| score ≥ 0.95 ∧ pep_tier = 3                 | MEDIUM   |

### UI configuration

* Match rows show a `PEP T1 · Head of State` badge next to the existing
  `T8` taxonomy badge.
* Case-ledger filter bar gains a "PEP Tier" select (`All / T1 / T2 / T3 / RCA`).
* Screening Configuration: risk-appetite sliders per PEP tier (persisted in
  `settings`), satisfying the "inject your own risk appetite" requirement.

---

## 3. Ultimate Beneficial Owner (UBO) Graph Mapping

New capability: corporate hierarchy + ownership edges, with sanction
propagation (>25% ownership by a sanctioned party ⇒ flag the entity - the
OFAC "50 Percent Rule" generalized to the EU 25% UBO threshold).

### Schema

```sql
-- Corporate parties we know about (screened entities or registry imports).
CREATE TABLE IF NOT EXISTS ubo_parties (
  id           TEXT PRIMARY KEY,            -- UBO-xxxxxxxx
  company_id   TEXT NOT NULL REFERENCES companies(id),
  name         TEXT NOT NULL,
  party_type   TEXT NOT NULL CHECK (party_type IN ('individual','entity')),
  registry_ref TEXT,                        -- companies-house / ACRA / SEC id
  country      TEXT,
  watchlist_entity_id TEXT REFERENCES entities(id),  -- resolved sanctions link
  created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Directed ownership/control edges: owner → owned.
CREATE TABLE IF NOT EXISTS ubo_edges (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id   TEXT NOT NULL REFERENCES companies(id),
  owner_id     TEXT NOT NULL REFERENCES ubo_parties(id),
  owned_id     TEXT NOT NULL REFERENCES ubo_parties(id),
  pct          REAL,                        -- ownership %, NULL = unknown
  relation     TEXT NOT NULL DEFAULT 'shareholder',
               -- shareholder | director | trustee | nominee | psc
  source       TEXT,                        -- registry / analyst / document ref
  verified_by  TEXT,                        -- analyst attestation
  as_of        TEXT,                        -- date the % was observed
  UNIQUE (owner_id, owned_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_ubo_owned ON ubo_edges(owned_id);
```

Graph traversal is a recursive CTE (cycle-safe, depth-capped at 6),
multiplying `pct` down the chain; any path whose cumulative ownership ≥ 25%
terminating at a party with `watchlist_entity_id NOT NULL` marks the root
entity **UBO-SANCTIONED** and injects a `SANCTIONS`-category MatchResult
(so the override matrix and composite score apply automatically).

### UI configuration

* Corporate case deep-dive gains a **"Ownership Graph"** tab beside
  Google/AI Search: an SVG tree (no external libs - same self-contained
  constraint as the rest of the SPA), nodes colored by status
  (sanctioned = red ring, PEP = amber ring), edge labels showing `%`.
* Node click → side card with the party's screening shortcut ("Screen this
  shareholder") which pre-fills the Screening Tool form.
* Threshold configurable per workspace (default 25%) in Screening
  Configuration.

---

## 4. Audit Trail & Logs → embedded in the PDF report

Already in place: the hash-chained `audit_log` (SCREEN_PERFORMED,
DISPOSITION, ESCALATION, STATUS_CHANGE, MONITOR_*, WHITELIST_ADD…), the
per-case timeline in the case deep-dive, and mandatory justifications on
every disposition. Two gaps to close:

1. **Match-level dismissal reasons** - `dispositions.match_entity_id`
   exists; ensure the *justification text* is always match-scoped ("dismissed
   match 3 as False Positive due to birthdate mismatch") and surfaced in
   the timeline (done in the case view today; keep it mandatory in bulk
   Close Selected/Close All).
2. **PDF embedding** - `reports/pdf.py` gains a final section:

```
CASE AUDIT TRAIL (tamper-evident, SHA-256 hash-chained)
#  seq  timestamp (UTC)      actor        action                justification
1  14   2026-07-16 03:12:09  N. Nailon    Screening performed   -
2  15   2026-07-16 03:14:31  N. Nailon    Match dismissed (FP)  birthdate mismatch (1965 vs 1978)
3  16   2026-07-16 03:15:02  N. Nailon    Case escalated        MLRO review - 100% OFAC SDN hit
Chain head: 4f2a…e9  ·  verified at export time (audit.verify_chain)
```

   The exporter re-runs `verify_chain` before rendering and prints the
   verification verdict + chain head hash in the footer, so a printed report
   is self-authenticating against the ledger.

No schema change needed beyond an optional export log:

```sql
CREATE TABLE IF NOT EXISTS report_exports (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  screening_id TEXT NOT NULL REFERENCES screenings(id),
  company_id   TEXT NOT NULL REFERENCES companies(id),
  exported_by  TEXT NOT NULL,
  kind         TEXT NOT NULL,              -- case_pdf | bundle_zip | register_csv
  chain_head   TEXT NOT NULL,              -- audit chain hash at export time
  exported_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
```

---

## Rollout order (suggested)

| Phase | Feature | Why first |
|-------|---------|-----------|
| 1 | Audit-trail PDF embedding | Pure additive; biggest credibility win per line of code |
| 2 | Adverse-media persistence + categories | Providers/LLM/taxonomy already exist; mostly plumbing |
| 3 | PEP tiers | Needs data enrichment of PEP sources + migration/backfill |
| 4 | UBO graph | New data model + new UI surface; largest scope |

All migrations follow the established pattern in `db.init_db()` /
`_migrate_tenancy()`: additive `ALTER TABLE` guarded by `_columns()`, applied
before FK-dependent inserts, safe to re-run.
