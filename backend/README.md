# Kilalanin — Screening API

A decoupled, API-driven AML/CFT screening platform. **All screening data,
matching logic and AI classification live on this backend.** The static
frontend (in the repo root) is a thin client that sends search terms to the API
and renders the returned metrics, compliance narratives and risk levels.

> **Framework tool, not a decision-maker.** The engine provides data and
> recommendations and flags escalation. It **never auto-clears or auto-blocks** —
> final disposition is always a human analyst's determination.

---

## 1. Architecture

```
 Frontend (static site)                     Backend API (this service)
 ─────────────────────                      ──────────────────────────
 login / signup ─┐                          FastAPI  ── routers ──┐
 screening form ─┼── fetch (Bearer JWT) ──▶ /v1/screen            │
 dashboard       │      JSON               /v1/audit, /monitoring │
 (no data/logic  │                         /reports, /settings    │
  stored client- ┘                                                 │
  side)                                     ┌──────────────────────┤
                                            │ Matching engine (Jaro-Winkler /
                                            │   Levenshtein, configurable threshold)
                                            │ Risk engine (CRITICAL..CLEAR)
                                            │ AI narratives (Claude, offline fallback)
                                            │ Ingestion (hourly sanctions cron)
                                            │ Tamper-evident audit ledger (SHA-256 chain)
                                            │ AES-256-GCM field encryption at rest
                                            └── SQLite (→ Postgres) ──────────┘
```

- **In transit:** TLS 1.3 — terminate at a reverse proxy (nginx/Caddy) or run
  `uvicorn ... --ssl-keyfile --ssl-certfile`. See §7.
- **At rest:** AES-256-GCM field encryption for PII identifiers (`app/crypto.py`).

---

## 2. Quick start

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # optional: core runs on stdlib alone
cp .env.example .env                       # optional; sane defaults otherwise

# Option A — demo seed (offline, instant):
python3 -m app.seed
# Option B — REAL data from live official sources into the local cache:
python3 -m app.ingestion.bootstrap         # OFAC, UN, UK, US CSL, FBI, …

uvicorn app.main:app --reload              # API at http://localhost:8000  (docs at /docs)
```

> Verified live: `python3 -m app.ingestion.bootstrap ofac_sdn ofac_consolidated
> un_sc uk_ofsi fbi_wanted` ingested **25,742 real entities** (19,143 OFAC SDN,
> 19,761 UK Sanctions List, 1,002 UN, 442 OFAC Consolidated, 20 FBI) into the
> local cache. Set `KILALA_LIVE_INGESTION=1` to run the daily refresh worker.

Serve the frontend from the repo root (any static server), e.g.:

```bash
cd ..            # repo root
python3 -m http.server 5500
# open http://localhost:5500/frontend/login_signup_page/login_signup.html
```

Sign up → you're redirected to the **Screening Workspace**
(`frontend/screening/index.html`) → run a screening for `Juan Dela Cruz` to see
a live MEDIUM-risk result with a side-by-side comparison and narratives.

### Audit external source links (needs network)

```bash
python3 -m app.ingestion.audit_links            # reachability report for all sources
python3 -m app.ingestion.audit_links --sanctions
```

### Run the tests (no dependencies required)

```bash
python3 tests/test_core.py     # fuzzy matching, threshold engine, risk scoring,
                               # and SHA-256 ledger tamper detection
```

---

## 2b. Deploy (SnapDeploy / any container host)

The app deploys as **one container**: the FastAPI backend serves both the API
(`/v1/*`, `/health`, `/docs`) and the static UI (everything else) on a single
origin — so there's no CORS setup and no API URL to hardcode. The frontend
resolves its API base automatically: `localhost:8000` in local dev (port 5500 /
`file://`), else **same-origin** in production. Verified: `/` redirects to the
login page and `/screening/index.html`, `/shared/api-client.js`, `/v1/*` all
serve from one host.

```bash
./run.sh deploy            # ensures Dockerfile + .dockerignore, prints the checklist
# then, from a git repo linked to SnapDeploy:
git push snapdeploy main   # (or: snapdeploy deploy) — streams the AWS build logs
```

Root **`Dockerfile`** (build context = repo root, `python:3.12-slim`) installs
`backend/requirements.txt`, copies `backend/` + `frontend/`, and runs
`uvicorn app.main:app --port ${PORT:-8000}` (honors the platform-injected `$PORT`).

**Set `KILALA_ENV=production` in production.** With it set, the app *refuses to
start* if any secret below is still on its dev default — it does not merely warn.
The same check gates `seed_system_admin.py`, which exits non-zero rather than
provisioning the platform's most privileged account with a published password.
Without `KILALA_ENV`, the identical findings are logged as warnings so local
development is unaffected.

| Var | Why |
|---|---|
| `KILALA_ENV=production` | enforce the secrets policy (fail closed instead of warn) |
| `KILALA_JWT_SECRET` | strong random secret — else bearer tokens are forgeable |
| `KILALA_DATA_KEY` | base64 32-byte AES key for PII-at-rest — else a dev key is used |
| `KILALA_SYSADMIN_PASSWORD` | strong, unique — the default is public in this repo |
| `ANTHROPIC_API_KEY` | optional — live Claude narratives / media classification |
| `KILALA_BOOTSTRAP=1` | optional — pull real watchlist data on first boot |
| `REDIS_URL` | optional — shared async-job store across instances |
| `KILALA_DB` | point at a mounted volume for durable cases/audit (SQLite in-container is ephemeral on redeploy) |

### Public demo mode (recruiter-safe showcase)

One shared, publicly-advertised login — but every visitor who signs in gets a
**private, in-memory workspace**: concurrent visitors never see each other's
cases or burn each other's screening quota, nothing demo-scoped is ever written
to the persistent database, and logging out (or going idle) resets the
workspace to pristine default seeds. Sign-ups are disabled while demo mode is
on, and the login page displays the demo credentials automatically.

The credentials are read from the environment at runtime — **this repository
contains no secrets**. Demo mode is meant for public hosting, so it enforces
the full production secrets policy at boot: with `KILALA_DEMO_MODE=1` the app
**refuses to start** if `DEMO_EMAIL`/`DEMO_PASSWORD` are missing or if
`KILALA_JWT_SECRET`, `KILALA_SYSADMIN_PASSWORD`, or `KILALA_DATA_KEY` are still
on their repo-published dev defaults.

| Var | Default | Why |
|---|---|---|
| `KILALA_DEMO_MODE=1` | off | enable demo mode (disables `/v1/auth/signup`) |
| `DEMO_EMAIL` | — | the advertised demo login (also accepts `KILALA_DEMO_EMAIL`) |
| `DEMO_PASSWORD` | — | its password (also accepts `KILALA_DEMO_PASSWORD`) |
| `KILALA_DEMO_SCREEN_LIMIT` | `3` | screenings allowed per visitor session |
| `KILALA_DEMO_SESSION_TTL` | `3600` | idle seconds before an abandoned workspace is reaped |
| `KILALA_DEMO_MAX_SESSIONS` | `50` | concurrent-workspace cap (bounds memory) |

Demo workspaces live in process memory, so run demo deployments with a
**single uvicorn worker** (the default here and in the Dockerfile).

### Capacity tuning

Defaults suit a single local box running Ollama. Raise them only alongside the
hardware that has to absorb the work.

| Var | Default | Why |
|---|---|---|
| `KILALA_JOB_WORKERS` | `4` | background worker threads |
| `KILALA_JOB_QUEUE_MAX` | `100` | task backlog cap; past this, submits get `429` |
| `KILALA_AI_CONCURRENCY` | `2` | **concurrent local-LLM generations.** The key knob: Ollama serves one model on one GPU, so over-parallelising slows every request and times out interactive screens |
| `KILALA_AI_QUEUE_TIMEOUT` | `20` | seconds to wait for an AI slot before using the deterministic fallback narrative |
| `KILALA_TENANT_STATUS_TTL` | `30` | tenant suspension cache TTL (suspends invalidate instantly regardless) |
| `KILALA_BATCH_MAX_BYTES` | `10485760` | max upload size (10 MB) |
| `KILALA_BATCH_MAX_ROWS` | `1000` | max rows per roster; oversized files are rejected, never truncated |

To host the UI separately instead of same-origin: set `window.KILALA_API_BASE`
to the API host on each page and add that origin to `KILALA_CORS_ORIGINS`.

## 3. API endpoints

| Method | Path                          | Purpose |
|--------|-------------------------------|---------|
| POST   | `/v1/auth/signup`             | Create analyst account, returns JWT |
| POST   | `/v1/auth/login`              | Authenticate, returns JWT |
| POST   | `/v1/screen`                  | Run a screening synchronously (individual/entity) |
| POST   | `/v1/screen/async`            | Queue a screening → `202` + `task_id` (what the UI uses) |
| POST   | `/v1/screen/batch`            | Screen a small chunk inline (≤200 records) |
| POST   | `/v1/screen/batch/async`      | Queue a whole roster → `202` + `task_id` |
| POST   | `/v1/screen/batch/parse`      | Parse an uploaded CSV/XLSX/XLS roster (10 MB / 1,000 rows) |
| GET    | `/api/v1/tasks/{task_id}`     | Poll any background task: `status`, `detail`, `percent`, `result` |
| GET    | `/v1/screen`                  | List cases (dashboard) |
| GET    | `/v1/screen/{id}`             | Fetch a case + matches + dispositions |
| POST   | `/v1/screen/{id}/status`      | Analyst status change (audited) |
| POST   | `/v1/cases/{id}/disposition`  | False Positive / Potential / True Match + justification |
| POST   | `/v1/cases/{id}/escalate`     | Route to a compliance officer (audited) |
| GET    | `/v1/cases/{id}/dispositions` | Disposition history |
| POST   | `/v1/media`                   | Submit a live adverse-media screen (async job) → `job_id` |
| GET    | `/v1/media/{job_id}`          | Poll the media job → classified news risk cards when done |
| POST   | `/v1/whitelist`               | "Good Guy" whitelist — suppress future alerts |
| GET    | `/v1/whitelist`               | List whitelist entries |
| DELETE | `/v1/whitelist/{id}`          | Remove a whitelist entry |
| GET    | `/v1/audit`                   | Recent ledger entries (or by resource) |
| GET    | `/v1/audit/verify`            | Verify the SHA-256 hash chain integrity |
| POST   | `/v1/audit/note`              | Analyst note (audited) |
| POST   | `/v1/monitoring/schedule`     | Schedule daily/weekly/monthly re-screening |
| GET    | `/v1/monitoring`              | List monitoring schedules |
| POST   | `/v1/monitoring/{id}/run`     | Trigger an immediate re-screen |
| GET    | `/v1/reports/{id}/pdf`        | Regulator-ready PDF report (HTML fallback) |
| GET    | `/v1/analytics?period=…`      | Management KPIs (day/month/year/all) + system health |
| GET    | `/v1/settings`                | Risk appetite + system status |
| PATCH  | `/v1/settings`                | Update thresholds / weights / modules |
| GET    | `/health`, `/docs`            | Health + interactive OpenAPI docs |

All `/v1/*` endpoints except auth require `Authorization: Bearer <token>`.

### Example: POST /v1/screen

```jsonc
// request
{
  "first_name": "Juan", "last_name": "Dela Cruz",
  "nationality": "PH",
  "date_of_birth": {"day": "", "month": "", "year": ""},
  "match_threshold": 0.80            // 0.60 .. 0.95 (clamped)
}
// response
{
  "success": true,
  "case_id": "CASE-000001",
  "risk_level": "MEDIUM", "risk_score": 61,
  "escalate": true,
  "recommendation": "Analyst review required...",
  "rationale": "2 candidate match(es); strongest is a 100% name match...",
  "hit_count": 2,
  "matches": [
    { "matched_name": "Juan Dela Cruz", "category": "SANCTIONS",
      "source": "OFAC SDN", "score": 1.0, "match_percent": 100.0,
      "missing_identifiers": ["date_of_birth", "passport_no", "national_id"],
      "narrative": "Subject 'Juan Dela Cruz' produced a 100% name match ..." }
  ]
}
```

---

## 4. Frontend ↔ backend integration

`shared/api-client.js` is the reusable client (token storage, Bearer auth,
error normalisation). The screening page maps its form to the API contract and
drives the three UI states:

```js
// screening_individual.js (excerpt)
async function runScreening(formData, submitBtn) {
  submitBtn.disabled = true;                 // loading
  renderLoading();
  try {
    const result = await KilalaninAPI.screen(toApiPayload(formData));
    renderResults(result);                   // success: badge, hits, narratives
  } catch (err) {
    renderError(err);                        // error: 401 -> re-auth, else message
  } finally {
    submitBtn.disabled = false;
  }
}
```

**Screening Workspace** (`frontend/screening/`) is the primary multi-mode UI:

- **Individual** — side-by-side subject-vs-watchlist comparison that highlights
  matching fields (green) and missing identifiers (amber), with an AI narrative
  per hit and a threshold slider (0.60–0.95).
- **Corporate** — entity name / country of registration / registry code, plus a
  "strip low-value words (Ltd, Inc, Co)" toggle that maps to the matching
  engine's noise filter.
- **Batch** — drag-and-drop CSV/JSON, client-side chunking to `/v1/screen/batch`
  with a live progress bar, a processed / alerts / clear / escalations summary,
  and a downloadable flagged-review queue.
- **Source lineage** — a "Matched Targets" panel listing every list each matched
  identity appears on (multi-source hits highlighted), over un-blended records.
- **Live adverse-media cards** — rendered under the watchlist hits after an
  on-demand `/v1/media` call: risk level, AI categories, source, URL and summary.
- **Inline disposition controls** — every result card and media card carries
  "Close as False Positive" (prompts a required compliance rationale), "Confirm
  True Match" and "Escalate Case" buttons that write straight to the backend and
  immediately move the Dashboard KPIs (verified: FP counter 0→1 on click).
- **Case workspace drawer** — the same dispositions with mandatory justification,
  "Escalate to Compliance Officer", a Good-Guy whitelist toggle, and a read-only
  **audit-trail view** showing each SHA-256 entry hash and chain-verify status.

**Compliance Dashboard** (`frontend/dashboard/`) — a management overview that
pulls `/v1/analytics`: Day/Month/Year/All-time filter; KPI cards for Total
Screenings (by mode), Alert Generation Rate, False Positives Closed, True
Matches Escalated; a risk-distribution breakdown; and a System Health panel
showing the last successful daily sync, the local entity-cache size, and
per-source sync status. Linked from the workspace top bar.

Other wired pages: `login_signup` (real auth + redirect to the workspace),
`screening_individual` (single-page flow), `dashboard_page` (case list).

---

## 5. Database & hashing schema

Full DDL in [`schema.sql`](schema.sql). Key tables:

- **entities / entity_names** — normalized watchlist store (target 68k+ across
  all sanctions sources); aliases indexed by a pre-normalized column.
- **screenings / matches** — cases and their scored hits + AI narratives.
- **monitoring** — ongoing re-screen schedules.
- **settings** — per-org risk appetite (weights, level cut-offs, enabled modules,
  regulatory scope).
- **audit_log** — the tamper-evident ledger.

**SHA-256 hash chain** (`app/audit/ledger.py`): each row stores

```
entry_hash = SHA-256( prev_hash || canonical_json({seq, action, actor,
                     resource_type, resource_id, recorded_at, payload}) )
```

Because each hash binds the previous one (genesis = 64 zeros), altering or
removing any historical row breaks every subsequent hash. `GET /v1/audit/verify`
recomputes the chain and returns the first break, if any. Verified by the test
suite's tamper case.

---

## 6. Matching & risk engine

`app/matching/` — pure stdlib, unit-tested:

- **fuzzy.py** — `normalise()` (accent/punct/case fold), `jaro_winkler()`,
  `levenshtein_ratio()`, `token_sort_ratio()`, and a composite `similarity()`.
- **engine.py** — `screen(subject, candidates, threshold)`; threshold clamped to
  `[0.60, 0.95]`; scores aliases; computes identifier overlap (matched vs
  missing) to drive homonym escalation.
- **risk.py** — `assess()` → composite 0-100 score and level
  `CRITICAL/HIGH/MEDIUM/LOW/CLEAR`, using configurable category weights and
  confidence factors. Missing strong identifiers (DOB/passport) force the
  escalation path. Emits a recommendation; never auto-clears/auto-blocks.

```
composite = round( (0.7 * peak_contribution + 0.3 * mean_contribution) * 100 )
contribution(match) = score * category_weight * identifier_confidence_factor
```

---

## 7. Regulatory framework & data privacy

- **Encryption at rest** — `app/crypto.py` AES-256-GCM on passport/national-ID/
  DOB fields (needs `cryptography`; loud plaintext fallback in dev). Key from
  `KILALA_DATA_KEY` (KMS-managed in prod).
- **Encryption in transit** — TLS 1.3 at the edge:
  `uvicorn app.main:app --ssl-keyfile key.pem --ssl-certfile cert.pem` or a
  reverse proxy configured for TLS 1.3 only.
- **AML/CFT field mapping** — `settings.regulatory_scope` maps to US BSA/AML,
  EU AMLD 4/5/6, UK MLR, FATF, AU AML/CTF, NZ AML/CFT. Risk appetite (thresholds,
  weights, enabled modules) is customer-configurable via `PATCH /v1/settings`.
- **GDPR posture** — PII isolated + encrypted; the audit ledger records every
  access/action for accountability. (Data-subject workflows are out of scope for
  this reference build.)

---

## 8. Ingestion modules

Screening always runs against the **local database cache** — never against a
live agency site — so a source being down never affects screening. The daily
worker keeps that cache fresh, fault-tolerantly:

```
download → local staging file → parse → validate → dated snapshot → delta-apply
```

**Live parsers implemented & verified against real feeds** (`app/ingestion/parsers.py`):

| Source | Format | Verified from this environment |
|--------|--------|-------------------------------|
| OFAC SDN | CSV | ✅ 19,143 real records |
| OFAC Consolidated | CSV | ✅ 442 |
| UN Security Council | XML | ✅ 1,002 |
| UK Sanctions List (OFSI) | CSV | ✅ 19,761 |
| US Consolidated Screening List | JSON | ✅ parser works (large feed; aggregates BIS/DPL/UVL + re-exports EU/UN/UK) |
| UAE Local Terrorist List (Federal Law No. 7 / 2014) | CSV | ✅ 309 real records (via OpenSanctions' machine-readable mirror of the official list) |
| FBI Most Wanted | JSON | ✅ (paginated API; page ingested) |
| EU direct, CH SECO, FR Trésor, CA SEMA, AU DFAT, NZ MFAT | varies | registered; parser stubs (EU coverage comes via US CSL). A stub logs `partial` and never touches the cache. |

**Fault-tolerance — the cache is never wiped or screening halted:**
- Network error / timeout / HTTP error → logged, **cache preserved**.
- Empty / unparseable download → logged, cache preserved.
- **Suspicious-shrink guard** — a populated source that collapses below `KILALA_SHRINK_GUARD` (default 50%) is refused as a likely truncated download.
- Each source is independently fail-safe, so one failure never aborts the others.

**Delta processing** (`app/ingestion/delta.py`) — every cycle hashes each record
and writes only additions / removals / updates (delistings deleted so they stop
matching). Verified: re-running unchanged OFAC SDN performed **0 writes**
(19,143 unchanged). Counts logged to `ingestion_deltas` + the audit ledger.

**Daily backups** — each successful download is copied to
`data/snapshots/<source>-<YYYYMMDD>.raw` (retention `KILALA_SNAPSHOT_RETENTION`
days), so you always have the last-good raw file per source.

**Multi-source lineage (no de-duplication)** — overlapping records are never
blended. The same person on OFAC, UN and the UAE list stays three distinct rows
(distinct `entities.id`), and the engine returns a match per source. Each screen
result also carries `match_groups`: matches grouped by name so the UI shows
*every list a name appears on* (e.g. `Matched Targets: [UN Security Council,
UAE Local List]`) — Dun & Bradstreet-style lineage over un-merged records.
Verified live: "…AL-NU'AYMI" resolved to both UN SC and the UAE Local List.

**Live adverse media** (`app/media.py`) — runs as a **true background job**
(`app/jobs.py`): `POST /v1/media` submits and returns a `job_id` (202);
`GET /v1/media/{job_id}` polls status + a live `detail` stage until done, so the
request path never blocks and the UI shows real progress. Headlines are
classified in a single batched Claude call (`ai.classify_media_batch`) across the
15+ risk categories, degrading to a deterministic keyword classifier without an
API key. Verified live (Wirecard, Danske Bank → fraud / money-laundering).

**Pluggable news providers** (`app/news_providers.py`) — a provider chain
resolved from `NEWS_PROVIDER`:

| `NEWS_PROVIDER` | Chain | Notes |
|---|---|---|
| `auto` (default) | GDELT → Google News RSS | free tier; GDELT gives direct URLs, retries on 429; RSS surfaces publisher name + homepage |
| `newsapi` | NewsAPI → GDELT → RSS | paid first (needs `NEWS_API_KEY`), direct URLs at scale; free tiers as fallback |
| `bing` | Bing News → GDELT → RSS | paid first (needs `NEWS_API_KEY`) |
| `gdelt` / `rss` | single free source | |

The first provider that returns results wins; a missing paid key is dropped so
the chain always falls through to a working free tier. The provider that served
is returned as `result.provider` and the live stage names which provider is
being queried — the frontend shows `via <provider>` and "…falling back to…".
Add a provider by subclassing `NewsProvider` and registering it in `build_chain()`.

**Horizontally-scalable job store** — `app/jobs.py` uses an in-process memory
backend by default, or **Redis** when `REDIS_URL` is set (and `redis` is
installed), so any instance behind a load balancer can serve the poll. Same
`submit()/get()` surface either way; `GET /v1/settings` reports the active
`job_store` and `news_provider`. (Execution stays on the submitting node — for
fully distributed execution run an RQ/Celery worker behind the same interface.)

**Other modules:** PEP uses `ai.classify_pep`; Regulatory carries the 87+ domain
registry (on-demand classifiers + seed pending live provider-key wiring).

Run the daily worker with `KILALA_LIVE_INGESTION=1`, a one-off pull with
`python3 -m app.ingestion.bootstrap`, and a live link audit with
`python3 -m app.ingestion.audit_links`.

**Good-Guy whitelist** — an analyst can permanently suppress future alerts for a
cleared subject (all lists, or a specific entity). Suppressed matches are
filtered in `services.run_screening` and the suppressed count is surfaced on the
result — nothing is silently hidden from the record.

### What is production-grade vs. reference-stubbed

**Complete, tested & running on real data:** matching engine, threshold logic,
risk scoring, SHA-256 audit ledger + verification, field encryption, DB
schema/layer, all REST endpoints (incl. batch, workflow, analytics), auth,
PDF/HTML reporting, frontend integration, fault-tolerant ingestion + delta +
daily snapshots, **live parsers for OFAC SDN/Consolidated, UN SC, UK Sanctions
List, US CSL, UAE Local List and FBI** (25k+ real entities ingested & screened),
multi-source lineage (no de-dup), and **live adverse-media** (news + AI risk
classification).

**Reference adapters (wire your network/keys):** the remaining EU/CH/FR/CA/AU/NZ
direct-feed parsers, live PEP/adverse-media/regulatory fetching (need provider
API keys), and a production candidate pre-filter/blocking index for scale (a
full 25k scan currently runs in ~1s in Python; add a trigram/FTS index for
larger corpora + lower latency).

---

## 9. Portability to PostgreSQL

The schema is SQLite for zero-config demo. For Postgres: swap
`INTEGER PRIMARY KEY AUTOINCREMENT` → `BIGSERIAL`/`GENERATED ... AS IDENTITY`,
`TEXT` timestamps → `TIMESTAMPTZ`, and add a trigram (`pg_trgm`) or FTS index on
`entity_names.normalized` for the candidate pre-filter. The data-access layer
(`app/db.py`) is the only module to re-point.
