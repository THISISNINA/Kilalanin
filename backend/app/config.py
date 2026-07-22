# Runtime configuration; every tunable is environment-driven so one image runs across dev/staging/prod unchanged.

from __future__ import annotations

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Dev convenience only: fills os.environ from backend/.env for anything not already set, so a
# real deployment env (SnapDeploy, Docker, etc.) always wins over a stray checked-out .env file.
# No-op if the file doesn't exist — production containers don't ship one.
try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(BASE_DIR / ".env", override=False)
except ImportError:
    pass

DB_PATH = os.environ.get("KILALA_DB", str(BASE_DIR / "kilalanin.db"))
SCHEMA_PATH = BASE_DIR / "schema.sql"

# "production" makes boot fail closed on insecure defaults (assert_secure_config) instead of just warning.
ENV = os.environ.get("KILALA_ENV", "development").lower()
IS_PRODUCTION = ENV in ("production", "prod")

# Sentinel tenant instead of NULL: `company_id IS NULL` matches every global row, so a stray guard could leak platform-wide data.
SYSTEM_TENANT_ID = "SYSTEM_0000_GLOBAL_ADMIN"
SYSTEM_TENANT_NAME = "Kilalanin Platform (System Administration)"
SYSTEM_TENANT_CODE = "SYSTEM-0000"

# Static frontend dir; when present the API also serves the UI so the app deploys as one same-origin container.
FRONTEND_DIR = Path(os.environ.get("KILALA_FRONTEND_DIR", str(BASE_DIR.parent / "frontend")))

DATA_DIR = Path(os.environ.get("KILALA_DATA_DIR", str(BASE_DIR / "data")))
STAGING_DIR = DATA_DIR / "staging"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
SNAPSHOT_RETENTION = int(os.environ.get("KILALA_SNAPSHOT_RETENTION", "7"))
# Refuses a refresh that shrinks a populated source below this fraction of its current size (truncated-download guard).
SUSPICIOUS_SHRINK_RATIO = float(os.environ.get("KILALA_SHRINK_GUARD", "0.5"))

# Named (not inline) so the boot-time guard and seed_system_admin.py check the exact same insecure values.
DEV_JWT_SECRET = "dev-insecure-jwt-secret-change-me"
DEV_SYSADMIN_PASSWORD = "ChangeMe-Sys-123!"

JWT_SECRET = os.environ.get("KILALA_JWT_SECRET", DEV_JWT_SECRET)
JWT_TTL_SECONDS = int(os.environ.get("KILALA_JWT_TTL", "28800"))  # 8h

# Bootstraps the platform Super Admin on first boot; use a real TLD — pydantic EmailStr rejects .local and would 422 the login.
SYSTEM_ADMIN_EMAIL = os.environ.get("KILALA_SYSADMIN_EMAIL", "sysadmin@kilalanin.io")
SYSTEM_ADMIN_PASSWORD = os.environ.get("KILALA_SYSADMIN_PASSWORD", DEV_SYSADMIN_PASSWORD)
SYSTEM_ADMIN_NAME = os.environ.get("KILALA_SYSADMIN_NAME", "System Administrator")
SYSADMIN_PASSWORD_MIN_LENGTH = int(os.environ.get("KILALA_SYSADMIN_PW_MIN", "12"))

# Shared public login; every sign-in gets its own isolated in-memory workspace (demo.py) and fails closed without both creds.
DEMO_MODE = os.environ.get("KILALA_DEMO_MODE", "0") == "1"
DEMO_EMAIL = os.environ.get("DEMO_EMAIL") or os.environ.get("KILALA_DEMO_EMAIL")
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD") or os.environ.get("KILALA_DEMO_PASSWORD")
# Second identity into the same demo login, unmetered — internal/sales use, never surfaced by
# GET /v1/auth/demo or any other public response. Absent unless both vars are set; same
# constant-time-compare login path as DEMO_EMAIL/PASSWORD, just no screening cap applied.
DEMO_UNLIMITED_EMAIL = os.environ.get("DEMO_UNLIMITED_EMAIL")
DEMO_UNLIMITED_PASSWORD = os.environ.get("DEMO_UNLIMITED_PASSWORD")
DEMO_SCREEN_LIMIT = int(os.environ.get("KILALA_DEMO_SCREEN_LIMIT", "3"))
DEMO_SESSION_TTL = int(os.environ.get("KILALA_DEMO_SESSION_TTL", "3600"))
DEMO_MAX_SESSIONS = int(os.environ.get("KILALA_DEMO_MAX_SESSIONS", "50"))
# Caps *new* demo workspaces per IP per window — closes the "log out, log back in" trial-limit
# bypass without needing real visitor identity (see demo.py._check_ip_session_limit).
DEMO_IP_SESSION_LIMIT = int(os.environ.get("KILALA_DEMO_IP_SESSION_LIMIT", "3"))
DEMO_IP_SESSION_WINDOW_SECONDS = int(os.environ.get("KILALA_DEMO_IP_SESSION_WINDOW", str(3600)))

# Login attempt throttling (per IP and per IP+email); applies to both demo and real accounts.
LOGIN_RATE_LIMIT_PER_IP = int(os.environ.get("KILALA_LOGIN_RATE_LIMIT_IP", "20"))
LOGIN_RATE_LIMIT_PER_IP_WINDOW = float(os.environ.get("KILALA_LOGIN_RATE_LIMIT_IP_WINDOW", "60"))
LOGIN_RATE_LIMIT_PER_ACCOUNT = int(os.environ.get("KILALA_LOGIN_RATE_LIMIT_ACCOUNT", "5"))
LOGIN_RATE_LIMIT_PER_ACCOUNT_WINDOW = float(os.environ.get("KILALA_LOGIN_RATE_LIMIT_ACCOUNT_WINDOW", "300"))

# Per-account throttling for screening + open-source search — a valid session (or a stolen
# token) must not be able to spam /v1/screen or /v1/search/* to exhaust the AI engine's
# quota (Groq free tier, NEWS_API_KEY) or hammer the matching pool. Loose enough for normal
# analyst bursts (batch review of a hit list); tight enough to blunt scripted abuse.
SCREEN_RATE_LIMIT_PER_ACCOUNT = int(os.environ.get("KILALA_SCREEN_RATE_LIMIT", "30"))
SCREEN_RATE_LIMIT_WINDOW = float(os.environ.get("KILALA_SCREEN_RATE_LIMIT_WINDOW", "60"))
SEARCH_RATE_LIMIT_PER_ACCOUNT = int(os.environ.get("KILALA_SEARCH_RATE_LIMIT", "30"))
SEARCH_RATE_LIMIT_WINDOW = float(os.environ.get("KILALA_SEARCH_RATE_LIMIT_WINDOW", "60"))

# "null" is the Origin header sent by sandboxed iframes/file:// pages — never a legitimate browser
# origin for this app, and combined with allow_credentials=True it would let such a page ride a
# visitor's session. Kept out of the shipped default; assert_secure_config refuses it in production.
CORS_ORIGINS = os.environ.get(
    "KILALA_CORS_ORIGINS",
    "http://localhost:5500,http://127.0.0.1:5500,http://localhost:8000",
).split(",")

# "local" (default) = Ollama first, then the other two, then deterministic fallback; "claude"
# / "groq" reorder that engine first; "offline" never calls an LLM. See claude.py's
# _engine_order() — an unrecognised value here falls back to the full local-first order.
AI_ENGINE = os.environ.get("KILALA_AI_ENGINE", "local").lower()

# Ollama exposes an OpenAI-compatible endpoint; a throwaway key talks to it via the OpenAI SDK.
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")
OLLAMA_API_KEY = os.environ.get("OLLAMA_API_KEY", "ollama")
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", "45"))

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.environ.get("KILALA_CLAUDE_MODEL", "claude-opus-4-8")

# Groq also exposes an OpenAI-compatible endpoint (free tier, rate-limited); unset key -> engine skipped.
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.1-8b-instant")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GROQ_TIMEOUT = float(os.environ.get("GROQ_TIMEOUT", "30"))

# "auto" (default) = free GDELT -> RSS chain; "newsapi"/"bing" put a paid provider first; "gdelt"/"rss" force one source.
NEWS_PROVIDER = os.environ.get("NEWS_PROVIDER", "auto").lower()
NEWS_API_KEY = os.environ.get("NEWS_API_KEY")

# Redis backs the async job store when set; otherwise an in-process memory store is used.
REDIS_URL = os.environ.get("REDIS_URL")
JOB_TTL_SECONDS = int(os.environ.get("KILALA_JOB_TTL", "900"))

# Bounded worker pool + backlog cap turns overload into an explicit 429 instead of one tenant's batch starving everyone.
JOB_WORKERS = int(os.environ.get("KILALA_JOB_WORKERS", "4"))
JOB_QUEUE_MAX = int(os.environ.get("KILALA_JOB_QUEUE_MAX", "100"))

# Caps concurrent local-LLM generations — Ollama serves one model on one machine, so over-parallelising slows every request.
AI_MAX_CONCURRENCY = int(os.environ.get("KILALA_AI_CONCURRENCY", "2"))
# Seconds a caller waits for an AI slot before falling back to the deterministic narrative instead of blocking a worker.
AI_QUEUE_TIMEOUT = float(os.environ.get("KILALA_AI_QUEUE_TIMEOUT", "20"))

# Candidate scoring fans out across a thread pool above this floor; below it the fan-out overhead exceeds the win.
MATCH_WORKERS = int(os.environ.get("KILALA_MATCH_WORKERS", str(min(8, os.cpu_count() or 2))))
MATCH_PARALLEL_MIN_CANDIDATES = int(os.environ.get("KILALA_MATCH_PARALLEL_MIN", "1500"))

# Staleness is prevented by keying on db.watchlist_version(), not this TTL — the TTL only bounds memory occupancy.
SCREEN_CACHE_TTL = float(os.environ.get("KILALA_SCREEN_CACHE_TTL", str(24 * 3600)))
SCREEN_CACHE_MAX = int(os.environ.get("KILALA_SCREEN_CACHE_MAX", "512"))

# SQLite allows one writer at a time; 30s is deliberate so a busy-batch queue waits instead of erroring — raise, don't lower.
SQLITE_BUSY_TIMEOUT_MS = int(os.environ.get("KILALA_SQLITE_BUSY_TIMEOUT_MS", "30000"))

# require_active runs on every request; suspension invalidates instantly via the outbox, so this TTL is only a fallback bound.
TENANT_STATUS_TTL = float(os.environ.get("KILALA_TENANT_STATUS_TTL", "30"))

# Drives the cross-process outbox (invalidation.py) that closes the per-worker tenant-status cache window under --workers N.
CACHE_SYNC_ENABLED = os.environ.get("KILALA_CACHE_SYNC", "1") == "1"
CACHE_POLL_INTERVAL = float(os.environ.get("KILALA_CACHE_POLL_INTERVAL", "1.0"))
# Must comfortably exceed CACHE_POLL_INTERVAL — a worker stalled longer than this resyncs to the tail instead of missing events.
CACHE_EVENT_RETENTION_SECONDS = int(os.environ.get("KILALA_CACHE_RETENTION", "600"))

# Bounds a single uploaded roster — a 10 MB xlsx can expand to hundreds of MB of Python objects once parsed.
BATCH_MAX_UPLOAD_BYTES = int(os.environ.get("KILALA_BATCH_MAX_BYTES", str(10 * 1024 * 1024)))
BATCH_MAX_ROWS = int(os.environ.get("KILALA_BATCH_MAX_ROWS", "1000"))
BATCH_CHUNK_SIZE = int(os.environ.get("KILALA_BATCH_CHUNK", "50"))

# Off by default so the demo works fully offline from seed data; run.sh dev enables it.
ENABLE_LIVE_INGESTION = os.environ.get("KILALA_LIVE_INGESTION", "0") == "1"
INGESTION_INTERVAL_MINUTES = int(os.environ.get("KILALA_INGESTION_INTERVAL", "1440"))
# A failing feed retries with exponential backoff before being recorded as "error" for the day.
INGEST_MAX_ATTEMPTS = max(1, int(os.environ.get("KILALA_INGEST_MAX_ATTEMPTS", "3")))
INGEST_RETRY_BACKOFF_SECONDS = float(os.environ.get("KILALA_INGEST_BACKOFF", "5"))
BOOTSTRAP_ON_EMPTY = os.environ.get("KILALA_BOOTSTRAP", "0") == "1"

MODULES = ["SANCTIONS", "PEP", "CRIMINAL", "ADVERSE_MEDIA", "REGULATORY"]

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
    # Pure inspection so the API boot sequence and seed_system_admin.py can apply the identical policy.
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
    if "null" in (o.strip().lower() for o in CORS_ORIGINS):
        found.append(
            "KILALA_CORS_ORIGINS includes 'null' — with allow_credentials=True this lets a "
            "sandboxed iframe or file:// page ride a visitor's session; remove it"
        )
    return found


class InsecureConfigError(RuntimeError):
    """Raised when production is booting with known-insecure secrets."""


def assert_secure_config() -> list[str]:
    # In production or DEMO_MODE, refuse to start on insecure defaults rather than only logging a warning.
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
