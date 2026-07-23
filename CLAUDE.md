# CLAUDE.md - Kilalanin Project Specification

> **Single source of truth** for project context, architecture, and business rules.
> Any new AI/chat session must read this file first and treat every rule below as authoritative.
> Where this file conflicts with older code, comments, or documentation, **this file wins**.

---

## 1. PROJECT OVERVIEW & CONTEXT

| Item | Value |
|---|---|
| **Project Name** | Kilalanin |
| **Purpose** | Local software compliance screening tool for **AML / KYC / KYB** checks against **Watchlists & Sanctions**, **Press Releases**, and **Adverse Media** |
| **Deployment model** | Single-host, single-port local application (no cloud dependency required) |
| **Run command** | See below |

```bash
cd /Users/ninabiancanailon/Documents/KilalaNin
./run.sh          # dev mode: boots API + static UI on port 8000
./run.sh deploy   # SnapDeploy prep
```

### 1.1 Tech Stack & Layout

- **Backend:** Python / FastAPI in [backend/app/](backend/app/), serving both the API and the static frontend on **port 8000** (single-port architecture - never reintroduce a second port).
- **Database:** SQLite (WAL mode) at [backend/kilalanin.db](backend/kilalanin.db). **Single-host constraint:** scale via uvicorn worker *processes* only, never multiple machines (WAL cannot span hosts). Cross-process cache invalidation uses the `cache_invalidations` outbox table with an AUTOINCREMENT id cursor.
- **Frontend:** Static SPA. [frontend/dashboard_page/](frontend/dashboard_page/) is the **canonical redesigned console**; other frontend folders (`dashboard/`, `screening*/`) are legacy/auxiliary - do not resurrect them.
- **AI engine:** Local **Ollama (llama3.1)** is the primary AI engine, with **Claude** and **Groq** (free-tier, OpenAI-compatible) as optional hosted engines selectable via `KILALA_AI_ENGINE` (`local` | `claude` | `groq` | `offline`), and a deterministic offline fallback when no engine is reachable. Every engine failure - including a Groq HTTP 429 - is caught per-call and falls through to the next configured engine, then to the offline fallback; nothing ever raises past `ai/claude.py`. LLM output streams via task partials. AI calls are bounded by a semaphore inside a bounded task pool.
- **Tenancy:** Company-tenant model with gatekept signup. `NULL company_id` is eliminated - platform-level records use the `SYSTEM_0000_GLOBAL_ADMIN` sentinel tenant. Super Admins (`is_system_admin`) manage tenant requests via `/api/v1/system/*` and the [frontend/system_admin_page/](frontend/system_admin_page/) console. Suspending a company blocks all its users immediately.
- **Screening API:** 9 routes under `/api/v1/screen/*` backed by a 10-tier source taxonomy. Matching is token-aware with Exact/Fuzzy modes, parallel watchlist matching, and a 24-hour match cache keyed by `watchlist_version`.
- **Public demo mode (`KILALA_DEMO_MODE=1`):** one shared login (credentials from `DEMO_EMAIL`/`DEMO_PASSWORD` env vars - never hardcoded; fails closed if unset) where **each visitor gets an isolated in-memory SQLite workspace** ([backend/app/demo.py](backend/app/demo.py)): `db.connect()` routes demo-session requests there via a ContextVar set by middleware (propagated into job workers by `jobs.submit`), tenant tables shadow the attached real DB, and nothing demo-scoped ever touches disk. Sign-ups return 403; 3 screenings per session (enforced in `run_screening`); logout/idle-TTL destroys the workspace → next login is pristine. Demo tokens live in browser `sessionStorage` (tab-scoped). Requires a single uvicorn worker.

---

## 2. WORKFLOW ARCHITECTURE (CASE MANAGEMENT)

A case moves through the following lifecycle, **strictly in this order**:

```
1. Screening / Intake        → subject screened; hits generated across all categories
2. Initial Investigation     → analyst reviews each hit (Watchlists, Sanctions,
                               Press Releases, Adverse Media)
3. Hit Adjudication          → every individual hit is explicitly resolved
                               (see Section 4 - Hit Resolution)
4. Risk Remediation          → EDD, documentation, escalations as required
5. Final Approval / Closure  → reviewer sign-off; case reaches a closed state
6. Monitoring                → ongoing/periodic re-screening
```

### ⚠️ HARD RULE - Monitoring is ALWAYS last

The **Monitoring** phase must **always be the absolute last step** of the case management lifecycle. A case may enter Monitoring **only after**:

1. The initial investigation is complete,
2. Risk remediation is complete, **and**
3. Final approval has been granted.

No code path, UI action, or API endpoint may place a case into Monitoring while any earlier lifecycle step is unfinished. The ledger monitoring toggle applies only to cases that have fully completed steps 1–5.

---

## 3. RISK RATINGS & SCORING RULES

### 3.1 Allowed Risk Tiers - exactly three

| Tier | Meaning |
|---|---|
| **Low** | Minimal/no compliance concern; typically no hits or all hits cleared |
| **Medium** | Partial-confidence matches or lower-severity sources; review required |
| **High** | Strong matches against high-severity sources (e.g., OFAC/sanctions) |

### 3.2 Strict Rule - "Critical" is deprecated

> **The "Critical" tier is completely deprecated and removed.** It must not exist in any database model, enum, schema, API response, or UI element. If any reference to "Critical" is found in the codebase, it is a bug - remove it and map the value to **High**.
>
> *Enforcement (2026-07-18):* the risk engine emits only the three tiers; the override matrix floors a ≥95% designated-list match at **High**; a startup migration (`_migrate_critical_deprecation` in `db.py`) rewrites legacy `CRITICAL` rows/settings to `HIGH`; and `normalize_level()` (backend) / `normRisk()` (frontend) are the *only* sanctioned places the string "CRITICAL" may appear - they exist solely to fold stray legacy values into High.

### 3.3 Scoring behavior

- The UI displays **Match %** (match confidence); `risk_level` remains a separate **severity** concept - do not conflate the two.
- Risk tier is decided by the **override matrix** combining match confidence **and** source severity (e.g., a 100% OFAC match must never resolve to Medium).
- Matching is **token-aware** to prevent false positives; a screening with **no hits resolves to Clear**.

---

## 4. HIT RESOLUTION & STATE MACHINE LOGIC

Strict state-machine rules govern case closure to **prevent premature status updates**.

### 4.1 Closure rule - ALL hits must be adjudicated

A case or profile status may **only** transition to **"Closed - False Positive"** (or *any* closed state) when **ALL individual hits across ALL categories** have been **explicitly adjudicated and closed by the user**:

- Watchlists
- Sanctions
- Press Releases
- Adverse Media

### 4.2 Open-hit invariant

> If **even a single hit** remains open/active in any category, the overall system state for that **name variation** must remain **"Open"** or **"In Progress"**. No bulk action, timeout, or convenience shortcut may override this.

### 4.3 Enforcement (2026-07-18)

- `db.screening_resolution()` is the single source of truth for "how many hits are open"; the disposition endpoint (`workflow.py`) **derives** the case status from it - a hit-level disposition can only close the case when zero matches remain open (any TRUE_MATCH ⇒ `Blocked`, else `Cleared`).
- A **case-level** disposition (`match_entity_id = NULL`) is a bulk adjudication of every hit, but **only when it is the latest closing action** - hit-level closes recorded after it supersede it (this distinguishes a legitimate "close remaining" finish from the historical accidental-bulk artifact).
- The manual status route (`POST /v1/screen/{id}/status`) **rejects** (`409`, naming the open-hit count) any closed status while hits remain open.
- Frontend `caseOpenMatches()` mirrors the derivation; `renderCaseDetail` never trusts a stored closed status when open hits are derivable, and `applyCaseStatus()` re-syncs the hero badge/disposition panel in place after hit closes (scroll preserved).
- Boot migration `_migrate_premature_closures` (db.py) reopens legacy prematurely-closed rows to `To Be Reviewed`.
- Regression suite: `backend/tests/test_state_machine.py`.

### 4.4 Implementation guidance

- Closure must be **derived** from hit states (computed check: "are all hits closed?"), never set independently by a top-level status write.
- The API must **reject** (not silently correct) any request that attempts to close a case while open hits exist, returning a validation error listing the open hits.
- Each hit adjudication is an explicit user action and should be recorded in the case activity feed for audit.
- Per **name variation**: when a subject is screened under multiple name variants, each variant's state is evaluated independently against its own hit set.

---

## 5. UI/UX STANDARDS (RISK SUMMARY TABLE)

Modern front-end layout standard for the **RISK Summary** dashboard component (canonical SPA: [frontend/dashboard_page/](frontend/dashboard_page/)):

> **Implementation:** the per-case RISK Summary lives in the Case Management deep-dive (`riskSummaryTable()` in `dashboard.js`, styles under `.rs-*` in `dashboard.css`). Rows are **name variations** (as-screened form plus abbreviated/expanded entity suffixes or reordered individual names); columns are **Watchlists & Sanctions** (taxonomy tiers 1–5, 7–8, 10), **Press Releases** (tier 6 / REGULATORY), **Adverse Media** (tier 9), and **Search Date**. Badges are hit- and adjudication-aware: green `✓ No Results`, green `✓ N Cleared` once every hit in that cell is adjudicated, amber `N Open Hits`, red when an open hit is ≥ the direct-match cutoff. Rows expand (animated 0fr→1fr grid transition, `inert` while collapsed, reduced-motion safe) to per-variation hit details with jump-links that flash the target accordion row. Hit attribution is typo-tolerant (bounded Levenshtein), diacritic-/punctuation-insensitive, and canonicalizes corporate suffixes ("L.L.C." ≡ "Limited Liability Company"), tie-breaking on the raw spelling. **§4 bookkeeping is by match index, not entity id** - every hit (even one with no `entity_id`) is tracked, so a green badge can never appear while any hit in the bucket is unadjudicated; sync fails toward "open" if a row can't be found.

### 5.1 Table headers

- Soft, **light gray/slate backgrounds** for table headers (e.g., Tailwind `bg-slate-100` / `bg-gray-50`).
- **High-contrast dark text** on headers (e.g., `text-slate-800`), never low-contrast gray-on-gray.

### 5.2 Status indicators - badge pills, not plain text

- All status indicators must render as **modern CSS/Tailwind badge pills** - rounded, tinted backgrounds with matching text color.
- Examples:
  - `✓ Clear` → rounded **green** badge (e.g., `rounded-full bg-green-100 text-green-800 px-2.5 py-0.5`)
  - `✓ No Results` → rounded **green** badge, same treatment
- Plain text or bare checkmarks for status are **not permitted**.

### 5.3 Interactive rows

- Every row in the RISK Summary table is **clickable in its entirety** and expands details below.
- Rows must have:
  - A **hover background tint** transition (e.g., `hover:bg-slate-50 transition-colors`),
  - A **pointer cursor** (`cursor-pointer`),
  - so users can tell the whole row is interactive without hunting for a link.

### 5.4 General visual language

- Consistent with the existing console design: compact accordion match cards, quick summary bar, slim loader, and the cream/ink/slate report palette used in PDF exports.
- Sidebar label is **SCREENING TOOL** (not "DEMO").

---

*Last updated: 2026-07-18. Keep this file current - update it in the same change set as any modification to lifecycle rules, risk tiers, or closure logic.*
