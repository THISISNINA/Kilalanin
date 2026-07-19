#!/usr/bin/env bash
#
#  run.sh — Kilalanin AML Screening launcher
#  ────────────────────────────────────────────────────────────────────────
#  Dev    :  ./run.sh            (or ./run.sh dev)   → boots API + static UI
#  Deploy :  ./run.sh deploy                          → SnapDeploy prep
#
set -uo pipefail

# ── Paths (anchored to this script; cwd-independent) ──────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$SCRIPT_DIR/backend"
FRONTEND="$SCRIPT_DIR/frontend"
VENV="$SCRIPT_DIR/.venv"
API_PORT=8000

# ── Pretty output (colours only when attached to a TTY) ───────────────────
if [[ -t 1 ]]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GRN=$'\033[32m'
  YLW=$'\033[33m'; BLU=$'\033[34m'; CYN=$'\033[36m'; RST=$'\033[0m'
else
  BOLD=""; DIM=""; RED=""; GRN=""; YLW=""; BLU=""; CYN=""; RST=""
fi
info()   { printf '%s\n' "${CYN}▸${RST} $*"; }
ok()     { printf '%s\n' "${GRN}✓${RST} $*"; }
warn()   { printf '%s\n' "${YLW}!${RST} $*"; }
err()    { printf '%s\n' "${RED}✗${RST} $*" >&2; }
banner() { printf '\n%s\n' "${BOLD}${BLU}$*${RST}"; }

MODE="${1:-dev}"

# ── Sanity: workspace directories exist ───────────────────────────────────
[[ -d "$BACKEND"  ]] || { err "Backend not found at $BACKEND";   exit 1; }
[[ -d "$FRONTEND" ]] || { err "Frontend not found at $FRONTEND"; exit 1; }

# ══════════════════════════════════════════════════════════════════════════
#  DEVELOPMENT MODE  —  ONE server, ONE port, Ctrl+C-clean
#  FastAPI serves the API *and* the bundled static UI on http://localhost:8000
# ══════════════════════════════════════════════════════════════════════════
run_dev() {
  banner "Kilalanin · development mode"

  # 1) Virtual environment
  if [[ ! -d "$VENV" ]]; then
    info "No .venv found — creating one…"
    python3 -m venv "$VENV" || { err "Failed to create virtual environment"; exit 1; }
  fi
  # shellcheck disable=SC1091
  source "$VENV/bin/activate"
  ok "Virtual environment active ($(python3 --version 2>&1))"

  # 2) Minimal dependencies (quiet). reportlab powers the PDF case reports.
  info "Installing minimal dependencies…"
  python3 -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  python3 -m pip install --quiet fastapi "uvicorn[standard]" "pydantic[email]" \
    reportlab cryptography python-multipart openpyxl xlrd openai \
    || { err "Dependency install failed"; exit 1; }
  ok "Dependencies ready"

  # 3) Seed the local screening cache (idempotent upsert)
  info "Seeding local data (app.seed)…"
  ( cd "$BACKEND" && python3 -m app.seed ) || warn "Seed reported an issue (continuing)"

  # 4) Refuse to start on a busy port (prevents phantom collisions)
  if lsof -iTCP:"$API_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    err "Port $API_PORT is already in use. Free it first:  lsof -i :$API_PORT"
    exit 1
  fi

  # 5) Live watchlist ingestion: ON by default so the daily feed refresh (and
  #    the "Last successful sync" health KPI) actually advances. Opt out with
  #    KILALA_LIVE_INGESTION=0 for fully-offline demo mode.
  export KILALA_LIVE_INGESTION="${KILALA_LIVE_INGESTION:-1}"
  if [[ "$KILALA_LIVE_INGESTION" == "1" ]]; then
    ok "Live ingestion enabled (daily refresh; KILALA_LIVE_INGESTION=0 to disable)"
  else
    warn "Live ingestion disabled — watchlists served from local seed/cache only"
  fi

  # 6) Launch the single server in the background, tracking its real PID.
  #    'exec' inside the subshell makes $! the server itself, not the wrapper.
  ( cd "$BACKEND" && exec uvicorn app.main:app --host 0.0.0.0 --port "$API_PORT" ) &
  API_PID=$!

  # 7) POSIX trap: on Ctrl+C (SIGINT) / SIGTERM, kill the child cleanly.
  cleanup() {
    trap - INT TERM               # disarm to avoid re-entry
    printf '\n'
    info "Shutting down…"
    kill "$API_PID" 2>/dev/null || true
    wait "$API_PID" 2>/dev/null || true
    ok "Server stopped — no phantom ports left open."
    exit 0
  }
  trap cleanup INT TERM

  sleep 1
  local UI_URL="http://localhost:$API_PORT/login_signup_page/login_signup.html"
  banner "Running (Ctrl+C to stop)"
  ok "App  →  ${BOLD}http://localhost:$API_PORT${RST}   ${DIM}(API + UI on one origin · OpenAPI docs: /docs)${RST}"
  ok "Sign in  →  $UI_URL"
  printf '%s\n' "${DIM}PID: api=$API_PID${RST}"

  # macOS convenience: pop the login page open on the single origin.
  command -v open >/dev/null 2>&1 && open "$UI_URL" 2>/dev/null || true

  wait                            # block until the server exits or Ctrl+C fires
}

# ══════════════════════════════════════════════════════════════════════════
#  PRODUCTION DEPLOY MODE  —  SnapDeploy preparation (no local servers)
# ══════════════════════════════════════════════════════════════════════════
run_deploy() {
  banner "Kilalanin · production deploy prep (SnapDeploy)"

  # 1) Single-container image (API + bundled UI). Build context = repo root.
  local DOCKERFILE="$SCRIPT_DIR/Dockerfile"
  if [[ -f "$DOCKERFILE" ]]; then
    ok "Dockerfile present → $DOCKERFILE"
  else
    info "Generating production Dockerfile (single container: API + UI)…"
    cat > "$DOCKERFILE" <<'DOCKERFILE_EOF'
# Kilalanin — production image (single container: FastAPI API + bundled UI)
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app/backend
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt
COPY backend/ /app/backend/
COPY frontend/ /app/frontend/
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
DOCKERFILE_EOF
    ok "Generated $DOCKERFILE"
  fi

  # 1b) .dockerignore — keep the image lean and secret-free.
  local DOCKERIGNORE="$SCRIPT_DIR/.dockerignore"
  if [[ ! -f "$DOCKERIGNORE" ]]; then
    cat > "$DOCKERIGNORE" <<'DOCKERIGNORE_EOF'
.git/
.venv/
**/.venv/
**/__pycache__/
*.pyc
*.db
*.db-wal
*.db-shm
backend/data/
**/.env
.DS_Store
run.sh
DOCKERIGNORE_EOF
    ok "Generated $DOCKERIGNORE"
  fi

  # 2) Frontend — no action needed (API serves the UI on the same origin).
  banner "Frontend"
  ok "The backend bundles & serves the UI on one origin — no API URL edit, no CORS."
  printf '   %s\n' "${DIM}(To host the UI separately: set window.KILALA_API_BASE + KILALA_CORS_ORIGINS.)${RST}"

  # 3) Production environment checklist — set these as SnapDeploy env vars.
  banner "⚠  Set these as SnapDeploy environment variables"
  warn "KILALA_JWT_SECRET   strong random secret (else tokens are forgeable)"
  warn "KILALA_DATA_KEY     base64 32-byte AES key (else PII uses a dev key)"
  printf '   %s\n' "${DIM}gen: python3 -c 'import os,base64;print(base64.b64encode(os.urandom(32)).decode())'${RST}"
  warn "ANTHROPIC_API_KEY   optional — live Claude narratives / classification"
  warn "KILALA_BOOTSTRAP=1  optional — pull real watchlist data on first boot"
  warn "REDIS_URL           optional — shared job store across instances"
  warn "KILALA_DEMO_MODE=1  optional — public demo: signups off, shared login,"
  printf '   %s\n' "${DIM}isolated per-visitor in-memory workspaces (3 screenings each).${RST}"
  printf '   %s\n' "${DIM}Requires DEMO_EMAIL + DEMO_PASSWORD env vars (never committed);${RST}"
  printf '   %s\n' "${DIM}demo mode needs a single uvicorn worker (the image default).${RST}"
  printf '   %s\n' "${DIM}Note: SQLite is in-container (ephemeral on redeploy). Point KILALA_DB at a${RST}"
  printf '   %s\n' "${DIM}mounted volume for durable cases/audit history.${RST}"

  # 3) SnapDeploy interaction — detect CLI / git remote, commit, print command.
  banner "SnapDeploy linkage"
  local have_cli="no" have_remote="no"
  command -v snapdeploy >/dev/null 2>&1 && have_cli="yes"

  if git -C "$SCRIPT_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$SCRIPT_DIR" remote get-url snapdeploy >/dev/null 2>&1 && have_remote="yes"

    if [[ -n "$(git -C "$SCRIPT_DIR" status --porcelain)" ]]; then
      info "Committing workspace changes for a clean deploy…"
      git -C "$SCRIPT_DIR" add -A
      if git -C "$SCRIPT_DIR" commit -q -m "SnapDeploy prep: $(date '+%Y-%m-%d %H:%M:%S')"; then
        ok "Committed pending changes."
      else
        warn "Nothing to commit."
      fi
    else
      ok "Working tree already clean."
    fi
  else
    warn "Not a git repository yet. Initialise one:"
    printf '   %s\n' "${DIM}git init && git add -A && git commit -m 'initial commit'${RST}"
  fi

  # 4) Print the exact deploy command.
  banner "Deploy"
  if [[ "$have_remote" == "yes" ]]; then
    ok "SnapDeploy git remote detected. Ship it with:"
    printf '   %s\n' "${BOLD}git push snapdeploy main${RST}"
  elif [[ "$have_cli" == "yes" ]]; then
    ok "snapdeploy CLI detected. Ship it with:"
    printf '   %s\n' "${BOLD}snapdeploy deploy${RST}"
  else
    warn "No SnapDeploy remote or CLI found — link one, then deploy:"
    printf '   %s\n' "${DIM}#A${RST} git remote add snapdeploy <git-url> && ${BOLD}git push snapdeploy main${RST}"
    printf '   %s\n' "${DIM}#B${RST} ${BOLD}snapdeploy deploy${RST}"
  fi
  printf '%s\n' "${DIM}The AWS container build logs stream in your terminal once the push/deploy starts.${RST}"
}

# ══════════════════════════════════════════════════════════════════════════
#  Dispatch
# ══════════════════════════════════════════════════════════════════════════
case "$MODE" in
  dev|"")  run_dev ;;
  deploy)  run_deploy ;;
  *)
    err "Unknown mode: $MODE"
    printf 'Usage: ./run.sh [dev|deploy]\n'
    exit 1
    ;;
esac
