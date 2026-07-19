"""
Batch screening — upload, parse and screen a roster.

  POST /v1/screen/batch/parse   – parse an uploaded CSV/XLSX/XLS into records
  POST /v1/screen/batch         – screen a chunk synchronously (small chunks)
  POST /v1/screen/batch/async   – submit a roster as a background task (202)
  GET  /v1/screen/batch/template.csv

GUARDRAILS
A batch upload is the one endpoint where a single request can ask the box to do
unbounded work, so it is bounded on three axes:
  * bytes     — the upload is read in chunks and abandoned the moment it crosses
                BATCH_MAX_UPLOAD_BYTES, so an oversized file is never fully
                resident in RAM (`await file.read()` would defeat the check by
                buffering the whole body *before* the size test runs);
  * rows      — BATCH_MAX_ROWS, rejected not truncated (see ingestion.spreadsheet);
  * concurrency — screening runs on the bounded worker pool, so a big roster
                queues instead of spawning a thread per row and starving other
                tenants' interactive screens.
"""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .. import config, demo, jobs
from ..deps import require_active
from ..ingestion.spreadsheet import (
    TEMPLATE_HEADERS, BatchTooLarge, BatchUnreadable, parse_upload,
)
from ..services import run_screening
from .screen import ScreenIn

router = APIRouter(prefix="/v1/screen", tags=["screening"])

MAX_CHUNK = 200
# Read the body in 64 KB slices — big enough to be efficient, small enough that
# the overshoot past the cap before we bail is negligible.
_READ_CHUNK = 64 * 1024


async def _read_capped(file: UploadFile, limit: int) -> bytes:
    """Read an upload, aborting as soon as it exceeds `limit` bytes.

    Streaming matters here: `await file.read()` materialises the entire body
    first, so a 500 MB upload would already have cost 500 MB of RAM by the time
    a size check could reject it — exactly the OOM this guard exists to prevent.
    """
    buf = bytearray()
    while True:
        chunk = await file.read(_READ_CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "file_too_large",
                    "message": (
                        f"File exceeds the {limit // (1024 * 1024)} MB upload limit. "
                        "Split the roster into smaller files and upload them separately."
                    ),
                    "limit_bytes": limit,
                },
            )
    return bytes(buf)


class BatchIn(BaseModel):
    records: list[ScreenIn] = Field(min_length=1)
    # Narratives are skipped by default in batch for throughput; the analyst
    # regenerates them when opening a flagged case.
    with_narratives: bool = False


@router.post("/batch/parse")
async def batch_parse(file: UploadFile = File(...), user: dict = Depends(require_active)):
    """Parse an uploaded CSV / XLSX / XLS roster into screening records.

    Excel (.xlsx, .xls) is read natively on the backend (openpyxl / xlrd) so the
    analyst can upload spreadsheets directly. Returns hybrid-template records +
    per-row validation errors; the client then streams the records to /batch.
    """
    name = (file.filename or "").lower()
    if not name.endswith((".csv", ".xlsx", ".xls")):
        raise HTTPException(status_code=415, detail="Upload a .csv, .xlsx or .xls file.")
    data = await _read_capped(file, config.BATCH_MAX_UPLOAD_BYTES)
    if not data:
        raise HTTPException(status_code=400, detail={
            "error": "empty_file", "message": "The uploaded file is empty."})
    try:
        return parse_upload(file.filename or "upload.csv", data)
    except BatchTooLarge as exc:
        raise HTTPException(status_code=400, detail={
            "error": "too_many_rows", "message": str(exc), "limit_rows": exc.max_rows,
        }) from exc
    except BatchUnreadable as exc:
        raise HTTPException(status_code=400, detail={
            "error": "unreadable_file", "message": str(exc),
        }) from exc


@router.get("/batch/template.csv")
def batch_template(user: dict = Depends(require_active)):
    """Download the hybrid batch template with one individual + one corporate row."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(TEMPLATE_HEADERS)
    w.writerow(["CASE-2026-0001", "TICKET-4821", "Individual",
                "Juan Dela Cruz", "1980-05-12", "PH", "PH-482910", "P1234567",
                "", "", "", ""])
    w.writerow(["KYB-2026-0002", "KYB-2291", "Corporate",
                "", "", "", "", "",
                "Sunrise Trading Corporation", "CRN-09283", "SG", "Sunrise Trading Corp"])
    return Response(
        content=buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="kilalanin_batch_template.csv"'},
    )


def _screen_one(rec: ScreenIn, idx: int, user: dict, with_narratives: bool) -> dict:
    """Validate + screen a single roster row into a result dict.

    Hybrid-template validation: Case ID, Reference and EntityType are mandatory;
    the name comes from the block matching the EntityType, so the *other* block
    being blank is expected and handled gracefully.
    """
    problems = []
    if not (rec.client_case_id or "").strip():
        problems.append("missing Case ID")
    if not (rec.inquiry_ref or "").strip():
        problems.append("missing Reference / Report ID")
    if rec.subject_type not in ("individual", "entity"):
        problems.append("invalid EntityType")
    try:
        subject = rec.to_subject()
    except HTTPException:
        kind = "Entity Name" if rec.subject_type == "entity" else "Full Name"
        problems.append(f"missing {kind}")
        subject = None
    if problems or subject is None:
        return {"index": idx, "client_case_id": rec.client_case_id,
                "error": "; ".join(problems) or "invalid row", "flagged": False}

    r = run_screening(
        subject=subject, match_mode=rec.match_mode, modules=rec.modules(),
        owner=user["name"], company_id=user["company_id"],
        client_case_id=rec.client_case_id,
        inquiry_ref=rec.inquiry_ref, batch_id=rec.batch_id,
        with_narratives=with_narratives,
    )
    return {
        "index": idx,
        "case_id": r["case_id"],
        "subject_name": r["subject_name"],
        "subject_type": "entity" if subject.entity else "individual",
        "risk_level": r["risk_level"],
        "risk_score": r["risk_score"],
        "match_percent": r.get("top_match_percent", 0.0),
        "hit_count": r["hit_count"],
        "escalate": r["escalate"],
        "status": r["status"],
        "flagged": r["hit_count"] > 0,
    }


def _reject_over_demo_quota(rows: int) -> None:
    """Public demo: refuse a roster larger than the session's remaining quota
    up front, instead of screening part of it and failing midway. (Each row is
    additionally gated inside run_screening, so this is UX, not the control.)"""
    remaining = demo.remaining_screens()
    if remaining is not None and rows > remaining:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Demo limit: {remaining} screening(s) left in this session, but the "
                f"roster has {rows} rows. Trim the roster, or log out and back in "
                "for a fresh demo workspace."
            ),
        )


def _summarise(results: list[dict]) -> dict:
    processed = len(results)
    alerts = sum(1 for r in results if r.get("flagged"))
    return {
        "processed": processed,
        "alerts": alerts,
        "clear": processed - alerts,
        "escalations": sum(1 for r in results if r.get("escalate")),
        "errors": sum(1 for r in results if r.get("error")),
    }


@router.post("/batch")
def batch_screen(body: BatchIn, user: dict = Depends(require_active)):
    """Screen a small chunk inline. Kept for the client's chunked progress bar;
    large rosters should use /batch/async."""
    if len(body.records) > MAX_CHUNK:
        raise HTTPException(
            status_code=413,
            detail=f"Chunk too large ({len(body.records)}). Send <= {MAX_CHUNK} records per call.",
        )
    _reject_over_demo_quota(len(body.records))
    results = [_screen_one(rec, idx, user, body.with_narratives)
               for idx, rec in enumerate(body.records)]
    return {"summary": _summarise(results), "results": results}


def _run_batch(report, records: list[ScreenIn], user: dict, with_narratives: bool) -> dict:
    """Worker: screen a whole roster, reporting progress as it goes.

    Processes in chunks so `report` fires at a sane cadence (a per-row update on
    a 1,000-row batch would hammer the state backend for no UI benefit).
    """
    total = len(records)
    results: list[dict] = []
    report(f"screening 0 / {total}", 0)
    for start in range(0, total, config.BATCH_CHUNK_SIZE):
        chunk = records[start:start + config.BATCH_CHUNK_SIZE]
        for idx, rec in enumerate(chunk, start=start):
            results.append(_screen_one(rec, idx, user, with_narratives))
        done = len(results)
        report(f"screening {done} / {total}", int(done * 100 / total) if total else 100)
    report(f"compiling summary for {total} subjects", 100)
    return {"summary": _summarise(results), "results": results}


@router.post("/batch/async", status_code=202)
def batch_screen_async(body: BatchIn, user: dict = Depends(require_active)):
    """Submit a roster for background screening.

    Returns 202 + task_id immediately; poll GET /api/v1/tasks/{task_id} for
    progress and the final result. This is the path for big rosters and for any
    run with AI narratives enabled — both are far too slow to hold a request open.
    """
    if len(body.records) > config.BATCH_MAX_ROWS:
        raise HTTPException(status_code=400, detail={
            "error": "too_many_rows",
            "message": (
                f"{len(body.records):,} records exceeds the {config.BATCH_MAX_ROWS:,}-row "
                "limit for a single batch. Split the roster and submit it in parts."
            ),
            "limit_rows": config.BATCH_MAX_ROWS,
        })
    _reject_over_demo_quota(len(body.records))
    try:
        task_id = jobs.submit(
            _run_batch, body.records, user, body.with_narratives,
            company_id=user["company_id"], actor=user["name"], kind="batch_screen",
        )
    except jobs.QueueFull as exc:
        # Shed load rather than accept work the pool can't drain.
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content={
        "task_id": task_id, "status": "queued", "total": len(body.records),
    })
