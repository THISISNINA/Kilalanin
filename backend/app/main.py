# Kilalanin screening API - FastAPI entrypoint. Backend holds all screening/matching/AI logic; the frontend is a thin client.

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, demo, invalidation, jobs, ratelimit
from .ai import ai_available, engine_status
from .security import verify_token
from .ingestion import scheduler
from .routers import (
    activity, admin, analytics, audit, auth, batch, media, monitoring, reports,
    screen, screen_tiers, search, settings, system, tasks, workflow,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("kilalanin")


async def lifespan(app: FastAPI):  # noqa: ANN201
    # secrets policy first, before touching the database - raises in production so a bad boot never serves a request
    for finding in config.assert_secure_config():
        log.warning("INSECURE CONFIG: %s", finding)
    log.info("Environment: %s", config.ENV)

    db.init_db()
    log.info("Database initialised at %s", config.DB_PATH)
    # db.connect is injected so invalidation.py stays out of the db->cache import cycle; a no-op beyond one poll/sec on one worker
    invalidation.start(db.connect)
    tagged = db.backfill_taxonomy()
    if tagged:
        log.info("Taxonomy backfill: tagged %d entities with source_list_tier/code", tagged)
    if db.entity_count()["total"] == 0:
        if config.BOOTSTRAP_ON_EMPTY:
            from .ingestion.bootstrap import run as bootstrap_run
            log.info("Empty cache - bootstrapping from live sources…")
            bootstrap_run()
        else:
            from .seed import run as seed_run
            seed_run()
            log.info("Seeded demo watchlist data (set KILALA_BOOTSTRAP=1 for live data)")
    if config.ENABLE_LIVE_INGESTION:
        await scheduler.start(app)
        log.info("Live ingestion scheduler started (interval=%s min)", config.INGESTION_INTERVAL_MINUTES)
    else:
        log.info("Live ingestion disabled - serving from seed/local store")
    ai = engine_status()
    if ai["local_up"]:
        log.info("AI engine: local Ollama reachable at %s - active model '%s'",
                 config.OLLAMA_BASE_URL, config.OLLAMA_MODEL)
    else:
        log.info("AI engine: Ollama not reachable at %s - using '%s' fallback "
                 "(narratives via Local Rules Engine)",
                 config.OLLAMA_BASE_URL, ai["engine"])

    if config.SYSTEM_ADMIN_EMAIL and config.SYSTEM_ADMIN_PASSWORD and not db.system_admin_exists():
        from .security import hash_password
        db.create_system_admin(
            email=config.SYSTEM_ADMIN_EMAIL.lower().strip(),
            display_name=config.SYSTEM_ADMIN_NAME,
            password_hash=hash_password(config.SYSTEM_ADMIN_PASSWORD),
        )
        log.info("Provisioned platform System Admin: %s (tenant=%s)",
                 config.SYSTEM_ADMIN_EMAIL, config.SYSTEM_TENANT_ID)

    if config.DEMO_MODE:
        if config.DEMO_EMAIL and config.DEMO_PASSWORD:
            log.info("PUBLIC DEMO MODE: sign-ups disabled; demo account '%s' active "
                     "(%d screenings/session, %ds idle TTL, %d max sessions)",
                     config.DEMO_EMAIL, config.DEMO_SCREEN_LIMIT,
                     config.DEMO_SESSION_TTL, config.DEMO_MAX_SESSIONS)
        else:
            log.warning("PUBLIC DEMO MODE requested but DEMO_EMAIL/DEMO_PASSWORD are "
                        "not both set - the demo login is DISABLED (fails closed)")

    log.info("Task queue: %s | AI max concurrency: %d", jobs.queue_stats(),
             config.AI_MAX_CONCURRENCY)
    yield
    invalidation.stop()
    if config.ENABLE_LIVE_INGESTION:
        await scheduler.stop(app)


app = FastAPI(
    title="Kilalanin Screening API",
    version="1.0.0",
    description="AML/CFT sanctions, PEP, criminal, adverse-media & regulatory screening.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# routes a demo-session token to that visitor's private in-memory workspace for the request; a dead session gets 401 to force a fresh re-login
@app.middleware("http")
async def _demo_session_router(request, call_next):
    sid = None
    if config.DEMO_MODE:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            payload = verify_token(auth.split(" ", 1)[1])
            if payload and payload.get("demo"):
                sid = payload["demo"]
                if not demo.session_exists(sid):
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Your demo session has expired. "
                                           "Please log in again for a fresh workspace."},
                    )
                demo.touch(sid)
                demo.sweep()
    if sid is None:
        return await call_next(request)
    token = demo.set_current(sid)
    try:
        return await call_next(request)
    finally:
        demo.reset_current(token)


@app.exception_handler(demo.DemoQuotaExceeded)
async def _demo_quota_handler(request, exc):
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(ratelimit.RateLimitExceeded)
async def _rate_limit_handler(request, exc):
    return JSONResponse(status_code=429, content={"detail": str(exc)},
                        headers={"Retry-After": str(exc.retry_after)})


@app.exception_handler(demo.DemoSessionGone)
async def _demo_gone_handler(request, exc):
    return JSONResponse(
        status_code=401,
        content={"detail": "Your demo session has expired. "
                           "Please log in again for a fresh workspace."},
    )


# Baseline hardening headers FastAPI doesn't set on its own - clickjacking/MIME-sniffing protection for the bundled SPA, plus HSTS once we know the deployment is behind TLS.
@app.middleware("http")
async def _security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if config.IS_PRODUCTION:
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


# StaticFiles sends no Cache-Control, so browsers may keep serving a stale dashboard.js/css after a redeploy without this
@app.middleware("http")
async def _no_stale_ui_assets(request, call_next):
    response = await call_next(request)
    ct = response.headers.get("content-type", "")
    if any(t in ct for t in ("text/html", "text/css", "javascript")):
        response.headers["Cache-Control"] = "no-cache"
    return response

for r in (auth.router, admin.router, system.router, screen.router, screen_tiers.router,
          batch.router, media.router, search.router, workflow.router, audit.router,
          monitoring.router, reports.router, settings.router, analytics.router,
          activity.router, tasks.router):
    app.include_router(r)


def _health_payload() -> dict:
    return {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# Stateless on purpose: no DB query, no AI reachability probe, no auth - so uptime
# monitors (UptimeRobot etc.) can ping this every few minutes for free with zero load
# and without ever touching demo.py or minting a session. See /health/detailed for the
# old DB/AI diagnostic snapshot.
@app.get("/health", tags=["system"])
@app.get("/api/v1/health", tags=["system"])
def health():
    return _health_payload()


@app.get("/health/detailed", tags=["system"])
def health_detailed():
    return {
        "status": "ok",
        "version": app.version,
        "entities": db.entity_count(),
        "ai": engine_status(),
        "modules": config.MODULES,
    }


_SERVE_UI = config.FRONTEND_DIR.is_dir()


@app.get("/", tags=["system"])
def root():
    if _SERVE_UI:
        return RedirectResponse("/landing_page/landing_page.html")
    return {"service": "Kilalanin Screening API", "docs": "/docs", "health": "/health"}


# mounted last so it only catches paths not claimed by the API routes above
if _SERVE_UI:
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="ui")
    log.info("Serving bundled frontend from %s", config.FRONTEND_DIR)
