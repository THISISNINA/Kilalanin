"""Fault-tolerant ingestion orchestrator: download -> staging file -> parse -> validate -> snapshot -> delta-apply; any network/parse failure or suspicious shrink leaves the cache untouched so screening never runs against corrupted or incomplete data."""

from __future__ import annotations

import logging
import shutil
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .. import config, db
from ..crypto import encrypt_field
from ..matching.fuzzy import normalise
from . import delta
from .parsers import REGISTRY
from .sources import BULK_SOURCES, Source

log = logging.getLogger("kilalanin.ingest")

_UA = {
    # Honest, identifying UA (no browser-spoofing) so a government host's logs can see
    # exactly what's polling it and why — good citizenship for public open-data feeds.
    "User-Agent": "Kilalanin-Compliance-Screening/1.0 (+AML/KYC watchlist ingestion)",
    "Accept": "*/*",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_record(
    *, source_id: str, category: str, source_name: str, primary_name: str,
    aliases: list[str] | None = None, entity_type: str = "individual",
    program: str | None = None, listing_ref: str | None = None,
    date_of_birth: str | None = None, nationality: str | None = None,
    passport_no: str | None = None, national_id: str | None = None,
    remarks: str | None = None, source_updated_at: str | None = None,
) -> tuple[dict, list[dict]]:
    """Map a parsed source row to (entity_row, name_rows); PII encrypted."""
    from ..taxonomy import classify_source

    tier, code = classify_source(source_name, category, program)
    entity = {
        "id": source_id, "category": category, "entity_type": entity_type,
        "source": source_name, "primary_name": primary_name, "program": program,
        "listing_ref": listing_ref, "date_of_birth": encrypt_field(date_of_birth),
        "nationality": nationality, "passport_no": encrypt_field(passport_no),
        "national_id": encrypt_field(national_id), "remarks": remarks,
        "source_updated_at": source_updated_at,
        "source_list_tier": tier, "source_list_code": code,
    }
    names = [{"name": primary_name, "name_type": "primary", "normalized": normalise(primary_name)}]
    for a in aliases or []:
        if a and a != primary_name:
            names.append({"name": a, "name_type": "aka", "normalized": normalise(a)})
    return entity, names


def _download(
    url: str, dest, *, timeout: int = 90,
    etag: str | None = None, last_modified: str | None = None,
) -> tuple[int, bool, object]:
    """Stream a source to a local staging file. Returns (bytes_written, not_modified, response_headers).

    Sends If-None-Match / If-Modified-Since when a prior ETag/Last-Modified is known, so a
    host that hasn't changed the file since our last successful sync only has to answer a
    cheap 304 rather than re-serve the whole feed (polite, bandwidth-friendly polling).
    """
    config.STAGING_DIR.mkdir(parents=True, exist_ok=True)
    headers = dict(_UA)
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            with open(dest, "wb") as fh:
                shutil.copyfileobj(resp, fh)
            return dest.stat().st_size, False, resp.headers
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 0, True, {}
        raise


def _snapshot(src_key: str, staging_path) -> None:
    """Keep a dated daily backup of the raw file; prune old ones."""
    config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    dest = config.SNAPSHOT_DIR / f"{src_key}-{stamp}{staging_path.suffix}"
    shutil.copy2(staging_path, dest)
    snaps = sorted(config.SNAPSHOT_DIR.glob(f"{src_key}-*"))
    for old in snaps[: -config.SNAPSHOT_RETENTION]:
        old.unlink(missing_ok=True)


def ingest_source(src: Source) -> dict:
    """Refresh one source into the local cache with full fail-safe handling."""
    started = _now()
    parser = REGISTRY.get(src.fmt)
    if parser is None:
        msg = f"NO_PARSER_REGISTERED: format '{src.fmt}' has no parser — source registered, cache untouched."
        log.warning("[%s] %s", src.name, msg)
        db.record_ingestion(src.name, "partial", 0, msg, started, _now())
        return {"source": src.name, "status": "partial", "records": 0}

    staging = config.STAGING_DIR / f"{src.key}.raw"
    cache_meta = db.get_source_sync_meta(src.key) or {}
    # Each retry re-downloads (not just re-parses), so a truncated/garbled payload gets a fresh chance.
    attempts = config.INGEST_MAX_ATTEMPTS
    rows: list[dict] = []
    size = 0
    not_modified = False
    resp_headers: object = {}
    for attempt in range(1, attempts + 1):
        try:
            size, not_modified, resp_headers = _download(
                src.url, staging,
                etag=cache_meta.get("etag"), last_modified=cache_meta.get("last_modified"),
            )
            if not_modified:
                rows = []
                break
            raw = staging.read_bytes()
            rows = parser(raw)
            if not rows:
                raise ValueError("empty/unparseable download (0 records)")
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            failure, kind = exc, "download"
        except Exception as exc:  # parse failure  # noqa: BLE001
            failure, kind = exc, "parse"
        if attempt < attempts:
            delay = config.INGEST_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
            log.warning("[%s] %s failed (attempt %d/%d) — retrying in %.0fs: %s",
                        src.name, kind, attempt, attempts, delay, failure)
            time.sleep(delay)
    else:
        msg = f"SYNC ERROR: {kind} failed after {attempts} attempts: {failure}"
        log.warning("[%s] %s — cache preserved", src.name, msg)
        db.record_ingestion(src.name, "error", 0, msg, started, _now())
        return {"source": src.name, "status": "error", "records": 0, "preserved": True,
                "error": str(failure), "attempts": attempts}

    if not_modified:
        # Conditional GET came back 304 — upstream confirmed nothing changed, so the
        # existing cache is already current; no parse/delta work is needed this cycle.
        records = len(db.source_hashes(src.name))
        db.record_ingestion(src.name, "ok", records,
                            "Not modified since last sync (HTTP 304) — cache already current.",
                            started, _now())
        return {"source": src.name, "status": "ok", "records": records, "not_modified": True}

    # Suspicious-shrink guard: a populated source that suddenly collapses is almost always a truncated/failed download, not a mass delisting.
    prev = len(db.source_hashes(src.name))
    if prev > 100 and len(rows) < prev * config.SUSPICIOUS_SHRINK_RATIO:
        msg = f"refused: {len(rows)} rows vs {prev} stored (<{config.SUSPICIOUS_SHRINK_RATIO:.0%}) — cache preserved."
        log.error("[%s] %s", src.name, msg)
        db.record_ingestion(src.name, "error", len(rows), msg, started, _now())
        return {"source": src.name, "status": "skipped", "records": len(rows), "preserved": True}

    incoming = [
        normalize_record(
            source_id=r["source_id"], category=src.category,
            source_name=r.get("_source_override") or src.name,
            primary_name=r["primary_name"], entity_type=r.get("entity_type", "individual"),
            program=r.get("program"), listing_ref=r.get("listing_ref"),
            date_of_birth=r.get("date_of_birth"), nationality=r.get("nationality"),
            remarks=r.get("remarks"), aliases=r.get("aliases"), source_updated_at=started,
        )
        for r in rows
    ]
    summary = delta.apply_delta(src.name, incoming)
    _snapshot(src.key, staging)
    db.set_source_sync_meta(
        src.key, etag=resp_headers.get("ETag"), last_modified=resp_headers.get("Last-Modified"),
    )
    db.record_ingestion(
        src.name, "ok", len(incoming),
        f"Delta +{summary['added']} -{summary['removed']} ~{summary['updated']} "
        f"={summary['unchanged']} ({size} bytes)", started, _now(),
    )
    return {"source": src.name, "status": "ok", "records": len(incoming), **summary}


def ingest_all(sources: list[Source] | None = None) -> list[dict]:
    """Run the daily refresh across every bulk source. One source failing never
    aborts the others (each is independently fail-safe)."""
    results = []
    for src in (sources or BULK_SOURCES):
        try:
            results.append(ingest_source(src))
        except Exception as exc:  # last-resort guard  # noqa: BLE001
            log.exception("[%s] unexpected ingest error", src.name)
            results.append({"source": src.name, "status": "error", "error": str(exc), "preserved": True})
    return results
