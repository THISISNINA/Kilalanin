"""
Runtime configuration. All tunables are environment-driven so the same image
runs across dev / staging / prod without code changes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("KILALA_DB", str(BASE_DIR / "kilalanin.db"))
SCHEMA_PATH = BASE_DIR / "schema.sql"

# Deployment environment. "production" makes the boot sequence fail closed on
# insecure defaults (see main.lifespan / assert_secure_config) instead of just
# logging a warning.
ENV = os.environ.get("KILALA_ENV", "development").lower()
IS_PRODUCTION = ENV in ("production", "prod")

# ── Tenancy ─────────────────────────────────────────────────────────────────
# Every user row carries a non-NULL company_id. Platform Super Admins are bound
# to this reserved sentinel tenant rather than NULL.
#
# Why not NULL: SQL's three-valued logic makes NULL tenant keys silently unsafe.
# `company_id = :cid` never matches a NULL row, but `company_id IS NULL` matches
# EVERY global row, so one mistaken filter leaks platform-wide data — and a
# guard like `if row.company_id and row.company_id != user.company_id` (a real
# pattern this codebase used) treats a NULL-tenant row as visible to everyone.
# A sentinel makes tenant identity total: every row has an owner, every
# comparison is a plain string equality, and there is no "unowned" bucket to
# accidentally expose.
#
# The sentinel is a REAL row in `companies` because users.company_id is a
# foreign key. It is filtered out of every tenant-facing listing and metric —
# see db.list_companies_with_stats / db.platform_metrics.
SYSTEM_TENANT_ID = "SYSTEM_0000_GLOBAL_ADMIN"
SYSTEM_TENANT_NAME = "Kilalanin Platform (System Administration)"
SYSTEM_TENANT_CODE = "SYSTEM-0000"

# Local staging cache + dated daily backup snapshots of raw source files.
# Static frontend directory. When present, the API also serves the UI so the
# whole app deploys as a single container (same-origin, no CORS). Defaults to
# the sibling `frontend/` dir (works in dev and in the container image).
FRONTEND_DIR = Path(os.environ.get("KILALA_FRONTEND_DIR", str(BASE_DIR.parent / "frontend")))

DATA_DIR = Path(os.environ.get("KILALA_DATA_DIR", str(BASE_DIR / "data")))
STAGING_DIR = DATA_DIR / "staging"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
SNAPSHOT_RETENTION = int(os.environ.get("KILALA_SNAPSHOT_RETENTION", "7"))  # keep N days
# Fail-safe: refuse to apply a refresh that shrinks a populated source below
# this fraction of its current size (guards against truncated downloads).
SUSPICIOUS_SHRINK_RATIO = float(os.environ.get("KILALA_SHRINK_GUARD", "0.5"))

# Auth
# The known-insecure development defaults. Named constants (not inline literals)
# so the boot-time guard and the seed script check the exact same values.
DEV_JWT_SECRET = "dev-insecure-jwt-secret-change-me"
DEV_SYSADMIN_PASSWORD = "ChangeMe-Sys-123!"

JWT_SECRET = os.environ.get("KILALA_JWT_SECRET", DEV_JWT_SECRET)
JWT_TTL_SECONDS = int(os.environ.get("KILALA_JWT_TTL", "28800"))  # 8h

# Platform Super Admin bootstrap. When these are set and no system admin exists
# yet, one is created on startup so the /system-admin console is reachable on a
# fresh deployment. In the demo a default is provisioned if none is configured.
# NOTE: use a real TLD — pydantic EmailStr rejects reserved TLDs like .local,
# which would otherwise 422 the login for the bootstrapped account.
SYSTEM_ADMIN_EMAIL = os.environ.get("KILALA_SYSADMIN_EMAIL", "sysadmin@kilalanin.io")
SYSTEM_ADMIN_PASSWORD = os.environ.get("KILALA_SYSADMIN_PASSWORD", DEV_SYSADMIN_PASSWORD)
SYSTEM_ADMIN_NAME = os.environ.get("KILALA_SYSADMIN_NAME", "System Administrator")
# Minimum length demanded of a production System Admin password.
SYSADMIN_PASSWORD_MIN_LENGTH = int(os.environ.get("KILALA_SYSADMIN_PW_MIN", "12"))

# ── Public demo mode ────────────────────────────────────────────────────────
# One shared, publicly-advertised account for recruiters/visitors. Every login
# to it gets its OWN isolated in-memory workspace (see demo.py): concurrent
# visitors never see each other's cases, nothing is written to the persistent
# database, and logout / idle expiry resets the workspace to pristine seeds.
#
# The credentials are NEVER hardcoded — they come from the environment, so the
# public repository carries no secrets. Demo mode stays off unless explicitly
# enabled, and enabling it without credentials disables the demo login (fails
# closed) rather than falling back to a guessable default.
DEMO_MODE = os.environ.get("KILALA_DEMO_MODE", "0") == "1"
DEMO_EMAIL = os.environ.get("DEMO_EMAIL") or os.environ.get("KILALA_DEMO_EMAIL")
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD") or os.environ.get("KILALA_DEMO_PASSWORD")
# Screenings allowed per demo session (each visitor gets their own counter).
DEMO_SCREEN_LIMIT = int(os.environ.get("KILALA_DEMO_SCREEN_LIMIT", "3"))
# Idle seconds before an abandoned demo session (closed tab, walked away) is
# reaped and its in-memory workspace discarded.
DEMO_SESSION_TTL = int(os.environ.get("KILALA_DEMO_SESSION_TTL", "3600"))
# Hard cap on concurrent demo workspaces — bounds memory on a public host.
DEMO_MAX_SESSIONS = int(os.environ.get("KILALA_DEMO_MAX_SESSIONS", "50"))

# CORS — the static frontend is served from file:// or a simple http server.
CORS_ORIGINS = os.environ.get(
    "KILALA_CORS_ORIGINS",
    "http://localhost:5500,http://127.0.0.1:5500,http://localhost:8000,null",
).split(",")

# AI engine selection.
#   "local" (default) → local Ollama first, then Claude (if key), then the
#                       deterministic Local Rules Engine fallback.
#   "claude"          → Claude first, then local, then fallback.
#   "offline"         → never call an LLM; always use the polished fallback.
AI_ENGINE = os.environ.get("KILALA_AI_ENGINE", "local").lower()

# Local AI (Ollama, 100% free, runs on-device). Ollama exposes an
# OpenAI-compatible endpoint at http://localhost:11434/v1 — we talk to it with
# the OpenAI SDK using a throwaway key. When Ollama isn't running the call times
# out fast and we fall back to the Local Rules Engine narrative.
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")
OLLAMA_API_KEY = os.environ.get("OLLAMA_API_KEY", "ollama")  # mock key; Ollama ignores it
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", "45"))  # seconds

# Anthropic / Claude (optional secondary engine)
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.environ.get("KILALA_CLAUDE_MODEL", "claude-opus-4-8")

# Adverse-media news provider. "auto" (default) = free chain GDELT -> RSS.
# "newsapi" / "bing" put a paid provider first (needs NEWS_API_KEY), with the
# free providers kept as fallbacks. "gdelt" / "rss" force a single free source.
NEWS_PROVIDER = os.environ.get("NEWS_PROVIDER", "auto").lower()
NEWS_API_KEY = os.environ.get("NEWS_API_KEY")

# Optional Redis backend for the async job store (horizontal scaling). When
# unset, an in-process memory store is used.
REDIS_URL = os.environ.get("REDIS_URL")
JOB_TTL_SECONDS = int(os.environ.get("KILALA_JOB_TTL", "900"))

# ── Background task queue ───────────────────────────────────────────────────
# Tasks run on a BOUNDED pool. The bound is the whole point: an unbounded
# thread-per-job model lets one tenant's 1,000-row batch spawn 1,000 workers,
# peg the CPU, and starve every other tenant's single screen. A fixed pool plus
# a bounded backlog turns overload into an explicit 429 instead of a meltdown.
JOB_WORKERS = int(os.environ.get("KILALA_JOB_WORKERS", "4"))
JOB_QUEUE_MAX = int(os.environ.get("KILALA_JOB_QUEUE_MAX", "100"))

# Hard ceiling on CONCURRENT local-LLM generations. Ollama serves one model on
# one machine; issuing more parallel generations than it can hold in VRAM makes
# every request slower and pushes interactive screens past their timeout. This
# is enforced in ai/local_llm.py around the single chat() chokepoint, so it caps
# AI load no matter which router or worker originates the call.
AI_MAX_CONCURRENCY = int(os.environ.get("KILALA_AI_CONCURRENCY", "2"))
# How long a caller waits for an AI slot before giving up and using the
# deterministic Local Rules Engine narrative instead of blocking a worker.
AI_QUEUE_TIMEOUT = float(os.environ.get("KILALA_AI_QUEUE_TIMEOUT", "20"))

# ── Matching parallelism ────────────────────────────────────────────────────
# The engine fans candidate scoring out across watchlist sources on a shared
# thread pool instead of walking every enabled list sequentially. Small runs
# stay single-threaded — below the floor the fan-out overhead exceeds the win.
MATCH_WORKERS = int(os.environ.get("KILALA_MATCH_WORKERS", str(min(8, os.cpu_count() or 2))))
MATCH_PARALLEL_MIN_CANDIDATES = int(os.environ.get("KILALA_MATCH_PARALLEL_MIN", "1500"))

# ── Screening match cache ───────────────────────────────────────────────────
# Fuzzy matching scores the full candidate set per screen; an identical query
# re-run within this window reuses the previous match set instead of rescoring.
# Staleness is prevented by keying on db.watchlist_version(), not by this TTL —
# the TTL only bounds memory occupancy. Per-tenant whitelist suppression and
# narrative drafting always run fresh; only the tenant-agnostic scoring stage
# is cached. Set to 0 to disable.
SCREEN_CACHE_TTL = float(os.environ.get("KILALA_SCREEN_CACHE_TTL", str(24 * 3600)))
SCREEN_CACHE_MAX = int(os.environ.get("KILALA_SCREEN_CACHE_MAX", "512"))

# ── SQLite concurrency ──────────────────────────────────────────────────────
# How long a blocked writer waits for the write lock before giving up with
# "database is locked" (SQLITE_BUSY). SQLite allows exactly ONE writer at a
# time, so under a batch burst every writer past the first is, briefly, blocked
# by design — the timeout is what turns that into a queue instead of an error.
#
# 30s is deliberate and is NOT a value to trim. A 1,000-row batch runs on
# JOB_WORKERS threads that each commit a screening plus an audit entry; the
# tail of that queue can legitimately wait seconds. A short timeout (5s is a
# common cargo-culted default) converts ordinary contention into 500s on the
# exact workload this is meant to survive. Raise it before lowering it.
#
# Applied twice on purpose, see db.connect(): once via the driver's `timeout=`
# and once as an explicit PRAGMA, so the value holds even for connections that
# some other code path opens without going through the driver default.
SQLITE_BUSY_TIMEOUT_MS = int(os.environ.get("KILALA_SQLITE_BUSY_TIMEOUT_MS", "30000"))

# ── Tenant status cache ─────────────────────────────────────────────────────
# require_active runs on every authenticated request; without a cache that is a
# DB read per request. Suspension is invalidated explicitly on toggle, so this
# TTL is only the worst case for changes made OUTSIDE the API (e.g. direct SQL).
TENANT_STATUS_TTL = float(os.environ.get("KILALA_TENANT_STATUS_TTL", "30"))

# ── Cross-process cache invalidation (see invalidation.py) ──────────────────
# The tenant-status cache is per-PROCESS. With `uvicorn --workers N` a suspend
# handled by worker 2 leaves workers 1/3/4 serving the suspended tenant until
# their own TTL decays. These settings drive the SQLite outbox that closes that
# window from TENANT_STATUS_TTL down to ~CACHE_POLL_INTERVAL.
CACHE_SYNC_ENABLED = os.environ.get("KILALA_CACHE_SYNC", "1") == "1"
# How often each worker sweeps the outbox for events from its siblings. This is
# the worst-case staleness for a suspend. One indexed integer-range query per
# worker per second is negligible next to the per-request reads it replaces.
CACHE_POLL_INTERVAL = float(os.environ.get("KILALA_CACHE_POLL_INTERVAL", "1.0"))
# Outbox rows are consumed by cursor, not deleted by the reader, so they need a
# reaper. Retention must comfortably exceed CACHE_POLL_INTERVAL — a worker
# blocked longer than this (paused VM, long GC) could miss events pruned out
# from under it, so it resyncs to the tail instead of silently skipping them.
CACHE_EVENT_RETENTION_SECONDS = int(os.environ.get("KILALA_CACHE_RETENTION", "600"))

# ── Batch upload guardrails ─────────────────────────────────────────────────
# Bounds on a single uploaded roster. These protect a locally-hosted box from
# OOM: a 10 MB xlsx can expand to hundreds of MB of Python objects once parsed.
BATCH_MAX_UPLOAD_BYTES = int(os.environ.get("KILALA_BATCH_MAX_BYTES", str(10 * 1024 * 1024)))
BATCH_MAX_ROWS = int(os.environ.get("KILALA_BATCH_MAX_ROWS", "1000"))
# Records screened per background chunk; keeps the result set bounded.
BATCH_CHUNK_SIZE = int(os.environ.get("KILALA_BATCH_CHUNK", "50"))

# Live ingestion — opt-in; disabled by default so the demo works fully offline
# from seed data (run.sh dev enables it). When enabled, the worker runs a
# DAILY (24h) refresh.
ENABLE_LIVE_INGESTION = os.environ.get("KILALA_LIVE_INGESTION", "0") == "1"
INGESTION_INTERVAL_MINUTES = int(os.environ.get("KILALA_INGESTION_INTERVAL", "1440"))
# Per-source retry: a failing feed is re-attempted with exponential backoff
# (base, base*2, ...) before being recorded as "error" for the day.
INGEST_MAX_ATTEMPTS = max(1, int(os.environ.get("KILALA_INGEST_MAX_ATTEMPTS", "3")))
INGEST_RETRY_BACKOFF_SECONDS = float(os.environ.get("KILALA_INGEST_BACKOFF", "5"))
# On first boot with an empty cache, pull real data instead of demo seed.
BOOTSTRAP_ON_EMPTY = os.environ.get("KILALA_BOOTSTRAP", "0") == "1"

# The five screening modules the API orchestrates.
MODULES = ["SANCTIONS", "PEP", "CRIMINAL", "ADVERSE_MEDIA", "REGULATORY"]

# Default org settings seeded on first run.
DEFAULT_SETTINGS = {
    "org_id": "default",
    "default_threshold": 0.80,
    "category_weights": {
        "SANCTIONS": 1.00,
        "CRIMINAL": 0.90,
        "PEP": 0.70,
        "REGULATORY": 0.65,
        "ADVERSE_MEDIA": 0.55,
    },
    "level_thresholds": {"HIGH": 65, "MEDIUM": 40, "LOW": 1},
    "enabled_modules": MODULES,
    "regulatory_scope": ["US_BSA_AML", "EU_AMLD_4_5_6", "UK_MLR", "FATF", "AU_AML_CTF", "NZ_AML_CFT"],
}


def insecure_defaults() -> list[str]:
    """Names the secrets still sitting on their known-insecure dev defaults.

    Pure inspection — returns findings rather than acting on them, so the API
    boot sequence and seed_system_admin.py can apply the same policy.
    """
    found: list[str] = []
    if SYSTEM_ADMIN_PASSWORD == DEV_SYSADMIN_PASSWORD:
        found.append(
            "KILALA_SYSADMIN_PASSWORD is the publicly-known default "
            f"({DEV_SYSADMIN_PASSWORD!r}) — anyone can take over the platform console"
        )
    elif len(SYSTEM_ADMIN_PASSWORD or "") < SYSADMIN_PASSWORD_MIN_LENGTH:
        found.append(
            f"KILALA_SYSADMIN_PASSWORD is shorter than {SYSADMIN_PASSWORD_MIN_LENGTH} characters"
        )
    if JWT_SECRET == DEV_JWT_SECRET:
        found.append(
            "KILALA_JWT_SECRET is the dev default — session tokens for ANY tenant can be forged"
        )
    if not os.environ.get("KILALA_DATA_KEY"):
        found.append(
            "KILALA_DATA_KEY is unset — PII (DOB, passport, national ID) is encrypted at rest "
            "with a hardcoded dev key"
        )
    if DEMO_MODE and (not DEMO_EMAIL or not DEMO_PASSWORD):
        found.append(
            "KILALA_DEMO_MODE=1 but DEMO_EMAIL / DEMO_PASSWORD are not both set — "
            "the demo login is disabled until both are provided via the environment"
        )
    return found


class InsecureConfigError(RuntimeError):
    """Raised when production is booting with known-insecure secrets."""


def assert_secure_config() -> list[str]:
    """Enforce the secrets policy for this environment.

    In production, refuse to run: booting with a default sysadmin password or a
    forgeable JWT secret is a total compromise of every tenant's data, and a log
    line nobody reads is not a control. Outside production the same findings are
    returned to be logged as warnings.

    DEMO_MODE enforces the same policy even without KILALA_ENV=production: demo
    mode exists precisely to be exposed to the public internet, and a public
    host with the repo-published JWT secret or sysadmin password is a takeover
    waiting to happen — visitor isolation means nothing if tokens are forgeable.
    """
    findings = insecure_defaults()
    if findings and (IS_PRODUCTION or DEMO_MODE):
        detail = "\n".join(f"  - {f}" for f in findings)
        why = ("in production (KILALA_ENV=%s)" % ENV) if IS_PRODUCTION \
            else "in public demo mode (KILALA_DEMO_MODE=1)"
        raise InsecureConfigError(
            "Refusing to start %s with insecure configuration:\n%s\n\n"
            "Set a strong, unique value for each variable above and restart. To run with "
            "these defaults anyway, do NOT do so on a public host — unset KILALA_ENV and "
            "KILALA_DEMO_MODE for local development."
            % (why, detail)
        )
    return findings


def default_settings_row() -> dict:
    s = dict(DEFAULT_SETTINGS)
    s["category_weights"] = json.dumps(s["category_weights"])
    s["level_thresholds"] = json.dumps(s["level_thresholds"])
    s["enabled_modules"] = json.dumps(s["enabled_modules"])
    s["regulatory_scope"] = json.dumps(s["regulatory_scope"])
    return s
