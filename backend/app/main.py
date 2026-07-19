"""
Kilalanin screening API — FastAPI application entrypoint.

Client-server separation: this backend holds ALL screening data, matching logic
and AI classification. The static frontend is a thin client that POSTs search
terms here and renders the returned metrics, narratives and risk levels.

TLS 1.3 (in transit) is terminated by the reverse proxy / ASGI server in front
of this app (see README). AES-256 at rest is handled in app/crypto.py.

Run:  uvicorn app.main:app --reload      (from the backend/ directory)
"""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, demo, invalidation, jobs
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
    # Secrets policy FIRST — before touching the database or provisioning any
    # account. In production this raises and the app never serves a request;
    # elsewhere it returns the findings to warn about. Booting a production
    # instance with a known password and then logging a warning nobody reads is
    # not a control, so this fails closed.
    for finding in config.assert_secure_config():
        log.warning("INSECURE CONFIG: %s", finding)
    log.info("Environment: %s", config.ENV)

    db.init_db()
    log.info("Database initialised at %s", config.DB_PATH)
    # Listen for sibling workers' cache invalidations. After init_db(), which
    # creates the outbox table this reads, and injected with db.connect so
    # invalidation.py stays out of the db->cache import cycle. A no-op on a
    # single worker beyond one cheap poll per second.
    invalidation.start(db.connect)
    tagged = db.backfill_taxonomy()  # tag any legacy entities with tier/code
    if tagged:
        log.info("Taxonomy backfill: tagged %d entities with source_list_tier/code", tagged)
    if db.entity_count()["total"] == 0:
        if config.BOOTSTRAP_ON_EMPTY:
            # Pull REAL data from live official sources into the local cache.
            from .ingestion.bootstrap import run as bootstrap_run
            log.info("Empty cache — bootstrapping from live sources…")
            bootstrap_run()
        else:
            from .seed import run as seed_run
            seed_run()
            log.info("Seeded demo watchlist data (set KILALA_BOOTSTRAP=1 for live data)")
    if config.ENABLE_LIVE_INGESTION:
        await scheduler.start(app)
        log.info("Live ingestion scheduler started (interval=%s min)", config.INGESTION_INTERVAL_MINUTES)
    else:
        log.info("Live ingestion disabled — serving from seed/local store")
    # Local AI engine (Ollama) startup health probe.
    ai = engine_status()
    if ai["local_up"]:
        log.info("AI engine: local Ollama reachable at %s — active model '%s'",
                 config.OLLAMA_BASE_URL, config.OLLAMA_MODEL)
    else:
        log.info("AI engine: Ollama not reachable at %s — using '%s' fallback "
                 "(narratives via Local Rules Engine)",
                 config.OLLAMA_BASE_URL, ai["engine"])

    # Platform Super Admin bootstrap — ensure the /system-admin console is reachable.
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
                        "not both set — the demo login is DISABLED (fails closed)")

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


# StaticFiles sends ETag/Last-Modified but no Cache-Control, so browsers apply
# heuristic freshness and may keep serving a stale dashboard.js/css after the
# file changed on disk. no-cache forces revalidation on every load (304 when
# unchanged — cheap on localhost), so a plain reload always gets current code.
# Public demo mode: a request bearing a demo-session token is routed to that
# visitor's private in-memory workspace for the whole request (the ContextVar
# set here flows into the endpoint's threadpool thread and, via jobs.submit's
# context capture, into background task workers). A token whose session no
# longer exists — idle-reaped, logged out, or the server restarted — gets 401
# so the client cleanly re-logs into a fresh pristine workspace.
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


@app.exception_handler(demo.DemoSessionGone)
async def _demo_gone_handler(request, exc):
    return JSONResponse(
        status_code=401,
        content={"detail": "Your demo session has expired. "
                           "Please log in again for a fresh workspace."},
    )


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


@app.get("/health", tags=["system"])
def health():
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
    # When the UI is bundled (single-container deploy), land on the login page;
    # otherwise report API metadata.
    if _SERVE_UI:
        return RedirectResponse("/login_signup_page/login_signup.html")
    return {"service": "Kilalanin Screening API", "docs": "/docs", "health": "/health"}


# Mount the static frontend LAST so it only catches paths not claimed by the
# API routes above. With this, one container serves API + UI on one origin.
if _SERVE_UI:
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="ui")
    log.info("Serving bundled frontend from %s", config.FRONTEND_DIR)
