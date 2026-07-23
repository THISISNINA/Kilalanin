# Kilalanin

A local compliance screening tool built for fast risk assessment, identity verification, and data management. It streamlines client onboarding by flagging potential compliance red flags instantly.

Kilalanin runs **AML / KYC / KYB** checks against **Watchlists & Sanctions**, **Press Releases**, and **Adverse Media** — entirely on your own machine. One command boots the API and the UI on a single port, with no cloud dependency required.

> **A framework tool, not a decision-maker.** The engine provides data, scores, and recommendations, and flags cases for escalation. It never auto-clears or auto-blocks final disposition is always a human analyst's determination.

---

## Highlights

- **Screening engine** — 9 REST routes under `/api/v1/screen/*` backed by a 10-tier source taxonomy. Token-aware matching (Jaro-Winkler / Levenshtein / token-sort) with Exact and Fuzzy modes, parallel watchlist matching, and a 24-hour match cache. A screening with no hits resolves to **Clear**.
- **Real sanctions data** — fault-tolerant daily ingestion with verified live parsers for OFAC SDN & Consolidated, UN Security Council, UK Sanctions List (OFSI), US CSL, UAE Local List, and FBI Most Wanted (25k+ real entities ingested). Delta-applied updates, dated snapshots, and a suspicious-shrink guard mean the local cache is never wiped and screening never blocks on a source being down.
- **Local AI** — Ollama (llama3.1) is the primary engine for narratives and adverse-media classification, with a deterministic offline fallback. AI output streams into the UI via task partials; concurrency is bounded so the GPU is never over-parallelised.
- **Case management** — a strict six-step lifecycle (screening → investigation → hit adjudication → remediation → approval → monitoring) enforced by a state machine: a case can only close once **every** hit in **every** category has been explicitly adjudicated, and the API rejects any attempt to close early.
- **MLRO review queue** — escalating a case routes it to a dedicated queue (a live sidebar badge counts cases pending review) with the analyst's own escalation rationale surfaced next to the audit trail, and a supervisory decision bar — Approve / True Match, Discount / Close, or Send Back to Analyst — kept separate from routine hit-level dispositions.
- **Risk model** — exactly three tiers (**Low / Medium / High**) decided by an override matrix combining match confidence and source severity, so a 100% OFAC match can never resolve to Medium. Match % (confidence) and risk level (severity) are deliberately separate concepts.
- **Multi-tenancy** — company-tenant model with gatekept signup, a Super Admin console for tenant provisioning, and immediate lockout when a company is suspended.
- **Audit & privacy** — tamper-evident SHA-256 hash-chain audit ledger with an integrity-verification endpoint, and AES-256-GCM field encryption for PII at rest.
- **Reporting** — regulator-ready PDF case reports plus bulk ZIP export, management analytics, and CSV/XLSX batch screening.
- **Public demo mode** — a recruiter-safe showcase: one shared login where every visitor gets an isolated in-memory workspace that never touches disk and resets on logout.

---

## Quick start

Requires Python 3.10+ (3.12 recommended).

```bash
git clone https://github.com/THISISNINA/Kilalanin.git
cd Kilalanin
./run.sh
```

`run.sh` creates a virtualenv, installs dependencies, seeds the local screening cache, and boots everything on **one origin**:

- **App & UI** → http://localhost:8000 (opens the login page automatically on macOS)
- **OpenAPI docs** → http://localhost:8000/docs

Live watchlist ingestion (the daily refresh worker) is on by default; set `KILALA_LIVE_INGESTION=0` for a fully offline run. To pull real watchlist data immediately instead of waiting for the worker:

```bash
cd backend && python3 -m app.ingestion.bootstrap   # OFAC, UN, UK OFSI, US CSL, FBI, …
```

Run the test suite (stdlib only, no extra dependencies):

```bash
cd backend
python3 tests/test_core.py            # matching, risk scoring, ledger tamper detection
python3 tests/test_state_machine.py   # case-closure state machine
```

---

## Architecture

```
                    ┌──────────────────────────────────────────────┐
  Browser (SPA)     │        FastAPI — single origin :8000         │
 ───────────────    │                                              │
 dashboard console ─┼─▶ /api/v1/screen/*   screening + case mgmt   │
 system admin       │   /v1/audit          SHA-256 chain ledger    │
 login / signup     │   /v1/media          adverse-media jobs      │
 (static files      │   /v1/reports        PDF / bundle export     │
  served by the     │   /api/v1/system/*   super-admin tenancy     │
  same server)      │                                              │
                    │   Matching engine ── Risk override matrix    │
                    │   Ollama (llama3.1) ── offline fallback      │
                    │   Bounded task pool ── AI semaphore          │
                    │   Daily ingestion ── delta apply + snapshots │
                    │                                              │
                    │   SQLite (WAL) + AES-256-GCM field crypto    │
                    └──────────────────────────────────────────────┘
```

- **Backend:** Python / FastAPI in [backend/app/](backend/app/), serving both the API and the static frontend on port 8000 (single-port architecture — no CORS setup, no API URL to hardcode).
- **Database:** SQLite in WAL mode. Single-host by design: scale with uvicorn worker *processes*; cross-process cache invalidation uses an outbox table.
- **Frontend:** Static SPA — [frontend/dashboard_page/](frontend/dashboard_page/) is the canonical analyst console; [frontend/system_admin_page/](frontend/system_admin_page/) is the platform Super Admin console.
- **Portability:** the data-access layer ([backend/app/db.py](backend/app/db.py)) is the only module to re-point for a PostgreSQL migration.

Full backend documentation — every endpoint, the ingestion pipeline, the hashing schema, capacity tuning, and the production-vs-reference-stub breakdown — lives in [backend/README.md](backend/README.md).

---

## Case lifecycle

Every case moves through this lifecycle, strictly in order:

```
Screening / Intake → Initial Investigation → Hit Adjudication
    → Risk Remediation → Final Approval / Closure → Monitoring
```

Two invariants are enforced in code (see `backend/tests/test_state_machine.py`):

1. **All hits must be adjudicated before closure.** If even a single hit remains open in any category — Watchlists, Sanctions, Press Releases, or Adverse Media — the case stays Open/In Progress. The API rejects premature closure with a `409` naming the open-hit count; closure is always *derived* from hit states, never written independently.
2. **Monitoring is always last.** A case enters ongoing monitoring only after investigation, remediation, and final approval are complete.

Each hit adjudication is an explicit, audited user action recorded in the case activity feed.

---

## Deployment

The app ships as **one container**: the image serves the API and the bundled UI on a single origin.

```bash
./run.sh deploy    # generates Dockerfile + .dockerignore, prints the env checklist
```

Set `KILALA_ENV=production` in production — the app then *refuses to start* if any secret (`KILALA_JWT_SECRET`, `KILALA_DATA_KEY`, `KILALA_SYSADMIN_PASSWORD`) is still on a dev default. Demo mode (`KILALA_DEMO_MODE=1`) enforces the same policy and additionally requires `DEMO_EMAIL` / `DEMO_PASSWORD` from the environment — this repository contains no secrets.

Every configuration variable is documented (with no real values) in [backend/.env.example](backend/.env.example); the deployment checklist, capacity-tuning knobs, and demo-mode settings are covered in [backend/README.md](backend/README.md).

---

## Repository layout

```
backend/
  app/              FastAPI application
    routers/        REST endpoints (screening, workflow, audit, system, …)
    matching/       fuzzy matching + risk override matrix
    ingestion/      sanctions parsers, daily refresh worker, delta apply
    ai/             local Ollama engine + Claude adapter (optional)
    audit/          SHA-256 hash-chain ledger
  tests/            stdlib-only regression suites
  schema.sql        full DDL
frontend/
  dashboard_page/   canonical analyst console (SPA)
  system_admin_page/  platform Super Admin console
  login_signup_page/  auth pages
docs/               enterprise feature specification
run.sh              dev launcher / deploy prep
Dockerfile          single-container production image
```
