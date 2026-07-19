# Kilalanin — production image (single container: FastAPI API + bundled UI)
# Build context is the repo root:  docker build -t kilalanin .
# python:3.12-slim avoids brand-new-wheel compatibility lag (e.g. 3.14).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Backend and frontend keep the same sibling layout as the repo, so the API
# auto-discovers and serves the UI (config.FRONTEND_DIR = ../frontend).
WORKDIR /app/backend

# CA certificates so HTTPS ingestion feeds (OFAC, UN, UAE, GDELT, news…) resolve.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies first for better layer caching.
COPY backend/requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# App source (backend package) + the static UI it serves.
COPY backend/ /app/backend/
COPY frontend/ /app/frontend/

EXPOSE 8000
# SnapDeploy / AWS inject $PORT; default to 8000 locally. One process serves
# the API (/v1/*, /health, /docs) and the UI (everything else) on one origin.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
