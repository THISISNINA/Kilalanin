# Kilalanin

A personal project: a local compliance screening tool for AML / KYC / KYB checks. It screens names against watchlists and sanctions lists, press releases, and adverse media, and pushes any hits through a case management workflow.

This is not audited or deployed anywhere. I built it to work through what a real screening and case management console looks like end to end, not as a production compliance product. Treat it as a portfolio project, not something to run a regulated program on.

> The engine surfaces data, scores, and recommendations, and flags cases for escalation. It does not auto-clear or auto-block anyone. Final disposition is always made by a human analyst.

---

## What it does

- **Screening:** 9 REST routes under `/api/v1/screen/*` backed by a 10-tier source taxonomy. Token-aware matching (Jaro-Winkler / Levenshtein / token-sort) with Exact and Fuzzy modes, parallel watchlist matching, and a 24-hour match cache. A screening with no hits resolves to Clear.
- **Sanctions data:** daily ingestion with parsers for OFAC SDN & Consolidated, UN Security Council, UK Sanctions List (OFSI), US CSL, UAE Local List, and FBI Most Wanted. Updates are applied as deltas against dated snapshots, with a guard against a source suddenly returning far fewer records than before.
- **AI:** the engine is selectable (`KILALA_AI_ENGINE`). Groq is the hosted engine currently configured for narratives and adverse-media classification; Ollama (llama3.1) is available for a fully offline run; Claude is a third option; a deterministic offline fallback kicks in if nothing is reachable. AI output streams into the UI as it's generated, and concurrency is bounded so calls don't pile up.
- **Case management:** a six-step lifecycle (screening, investigation, hit adjudication, remediation, approval, monitoring) enforced by a state machine. A case can only close once every hit in every category has been explicitly adjudicated; the API rejects attempts to close early.
- **MLRO review queue:** escalating a case routes it to a review queue, with the analyst's escalation notes shown next to the audit trail and a separate decision bar (Approve / True Match, Discount / Close, Send Back to Analyst) for the reviewer.
- **Risk model:** three tiers only, Low, Medium, High. Decided by an override matrix combining match confidence and source severity, so a 100% OFAC match can't resolve to Medium. Match % (confidence) and risk level (severity) are kept as separate concepts.
- **Multi-tenancy:** a company-tenant model with gatekept signup, a Super Admin console for approving tenant requests, and immediate lockout when a company is suspended.
- **Audit & privacy:** a hash-chain audit ledger (SHA-256) with an integrity-check endpoint, and AES-256-GCM field encryption for stored PII.
- **Reporting:** PDF case reports, bulk ZIP export, basic management analytics, and CSV/XLSX batch screening.
- **Public demo mode:** a shared login where each visitor gets an isolated in-memory workspace that never touches disk and resets on logout, so it's safe to leave open for anyone to try.

---

## Quick start

Requires Python 3.10+ (3.12 recommended).

```bash
git clone https://github.com/THISISNINA/Kilalanin.git
cd Kilalanin
./run.sh
```

`run.sh` creates a virtualenv, installs dependencies, seeds the local screening cache, and boots everything on one origin:

- **App & UI** → http://localhost:8000 (opens the login page automatically on macOS)
- **OpenAPI docs** → http://localhost:8000/docs

Live watchlist ingestion (the daily refresh worker) is on by default; set `KILALA_LIVE_INGESTION=0` for a fully offline run. To pull watchlist data immediately instead of waiting for the worker:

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
  Browser (SPA)     │        FastAPI, single origin :8000          │
 ───────────────    │                                              │
 dashboard console ─┼─▶ /api/v1/screen/*   screening + case mgmt   │
 system admin       │   /v1/audit          SHA-256 chain ledger    │
 login / signup     │   /v1/media          adverse-media jobs      │
 (static files      │   /v1/reports        PDF / bundle export     │
  served by the     │   /api/v1/system/*   super-admin tenancy     │
  same server)      │                                              │
                    │   Matching engine, risk override matrix      │
                    │   Groq (hosted) + Ollama (offline), fallback │
                    │   Bounded task pool, AI semaphore             │
                    │   Daily ingestion, delta apply + snapshots   │
                    │                                              │
                    │   SQLite (WAL) + AES-256-GCM field crypto    │
                    └──────────────────────────────────────────────┘
```

- **Backend:** Python / FastAPI in [backend/app/](backend/app/), serving both the API and the static frontend on port 8000 (single-port, so there's no CORS setup and no separate API URL to configure).
- **Database:** SQLite in WAL mode. Designed for a single host: it scales with uvicorn worker processes, not multiple machines, and cross-process cache invalidation goes through an outbox table.
- **Frontend:** a static SPA. [frontend/dashboard_page/](frontend/dashboard_page/) is the analyst console; [frontend/system_admin_page/](frontend/system_admin_page/) is the Super Admin console.
- **Portability:** the data-access layer ([backend/app/db.py](backend/app/db.py)) is the only module that would need to change for a PostgreSQL migration.

More detail on every endpoint, the ingestion pipeline, the hashing scheme, and capacity tuning is in [backend/README.md](backend/README.md).

---

## Case lifecycle

Every case moves through this lifecycle, in order:

```
Screening / Intake → Initial Investigation → Hit Adjudication
    → Risk Remediation → Final Approval / Closure → Monitoring
```

Two rules are enforced in code (see `backend/tests/test_state_machine.py`):

1. **All hits must be adjudicated before closure.** If even one hit is still open in any category (Watchlists, Sanctions, Press Releases, Adverse Media), the case stays Open or In Progress. The API rejects premature closure with a `409` naming the open-hit count; closure is always derived from hit states, never written independently.
2. **Monitoring is always last.** A case moves into ongoing monitoring only after investigation, remediation, and final approval are complete.

Each hit adjudication is a manual action, recorded in the case activity feed.

---

## Deployment

The app packages as one container: the image serves the API and the bundled UI on a single origin.

```bash
./run.sh deploy    # generates Dockerfile + .dockerignore, prints the env checklist
```

Set `KILALA_ENV=production` and the app refuses to start if any secret (`KILALA_JWT_SECRET`, `KILALA_DATA_KEY`, `KILALA_SYSADMIN_PASSWORD`) is still on a dev default. Demo mode (`KILALA_DEMO_MODE=1`) follows the same rule and also requires `DEMO_EMAIL` / `DEMO_PASSWORD` from the environment. This repository contains no secrets.

Every configuration variable is documented (with no real values) in [backend/.env.example](backend/.env.example); the full deployment checklist and capacity-tuning notes are in [backend/README.md](backend/README.md).

---

## Repository layout

```
backend/
  app/              FastAPI application
    routers/        REST endpoints (screening, workflow, audit, system, …)
    matching/       fuzzy matching + risk override matrix
    ingestion/      sanctions parsers, daily refresh worker, delta apply
    ai/             Groq/Claude adapters + local Ollama engine (offline)
    audit/          SHA-256 hash-chain ledger
  tests/            stdlib-only regression suites
  schema.sql        full DDL
frontend/
  dashboard_page/   analyst console (SPA)
  system_admin_page/  Super Admin console
  login_signup_page/  auth pages
docs/               planning notes on feature scope
run.sh              dev launcher / deploy prep
Dockerfile          single-container production image
```
