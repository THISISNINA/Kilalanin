"""
Standalone verification of the ingestion retry/backoff and failure-isolation
behaviour in `ingestion.sanctions`.

Runs with no third-party dependencies:  python3 backend/tests/test_ingest_retry.py

Covers:
  * a transiently failing feed recovers within the retry budget → recorded "ok"
  * a persistently failing feed is retried INGEST_MAX_ATTEMPTS times, then
    recorded "error" with the cache preserved
  * an empty download is treated as retryable, not silently accepted
  * one failing feed never blocks the rest of the ingest_all cycle
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config  # noqa: E402

config.INGEST_MAX_ATTEMPTS = 3
config.INGEST_RETRY_BACKOFF_SECONDS = 0.0  # no real sleeping in tests

from app.ingestion import sanctions  # noqa: E402
from app.ingestion.parsers import REGISTRY  # noqa: E402
from app.ingestion.sources import Source  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


recorded = []          # (source, status, records, detail) rows
download_calls = []    # one entry per _download attempt
payload_plan = []      # per-attempt payload: bytes, or an Exception to raise

sanctions.db.record_ingestion = lambda src, status, n, detail, *a: recorded.append(
    (src, status, n, detail))
sanctions.db.source_hashes = lambda name: {}
sanctions.db.get_source_sync_meta = lambda key: None
sanctions.db.set_source_sync_meta = lambda *a, **k: None
sanctions.delta.apply_delta = lambda name, incoming: {
    "added": len(incoming), "removed": 0, "updated": 0, "unchanged": 0}
sanctions._snapshot = lambda *a: None


def fake_download(url, dest, *, timeout=90, etag=None, last_modified=None):
    download_calls.append(url)
    step = payload_plan[min(len(download_calls), len(payload_plan)) - 1]
    if isinstance(step, Exception):
        raise step
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(step)
    return len(step), False, {}


sanctions._download = fake_download
REGISTRY["test_fmt"] = lambda raw: (
    [{"source_id": "T-1", "primary_name": "Test Subject"}] if raw == b"good" else [])

SRC = Source("test_src", "Test Feed", "SANCTIONS", "https://example.test/feed", "test_fmt", "XX")


def run_case(plan):
    del download_calls[:], recorded[:], payload_plan[:]
    payload_plan.extend(plan)
    return sanctions.ingest_source(SRC)


print("\n[1] Transient failure recovers within the retry budget")
r = run_case([OSError("connection reset"), OSError("timeout"), b"good"])
check("third attempt succeeds", r["status"] == "ok")
check("exactly 3 download attempts made", len(download_calls) == 3)
check("run recorded as ok", recorded and recorded[-1][1] == "ok")

print("\n[2] Persistent failure exhausts retries, cache preserved")
r = run_case([OSError("HTTP Error 403: Forbidden")] * 5)
check("status is error", r["status"] == "error")
check("stopped at INGEST_MAX_ATTEMPTS", len(download_calls) == 3)
check("cache flagged preserved", r.get("preserved") is True)
check("attempt count surfaced", r.get("attempts") == 3)
check("detail names the attempt budget", "after 3 attempts" in recorded[-1][3])

print("\n[3] Parse failure (bad payload) is retried, then recorded as parse error")
r = run_case([ValueError("boom"), b"garbage", b"garbage"])
check("status is error", r["status"] == "error")
check("all attempts consumed", len(download_calls) == 3)

print("\n[4] Empty download is retryable, then recovers")
r = run_case([b"garbage", b"good"])
check("empty first attempt retried to success", r["status"] == "ok" and len(download_calls) == 2)

print("\n[5] One failing feed never blocks the rest of the cycle")
del download_calls[:], recorded[:], payload_plan[:]
payload_plan.append(b"good")
good = Source("good_src", "Good Feed", "SANCTIONS", "https://example.test/g", "test_fmt", "XX")
missing = Source("bad_src", "Broken Feed", "SANCTIONS", "https://example.test/b", "no_such_fmt", "XX")
results = sanctions.ingest_all([missing, good])
check("cycle returns both results", len(results) == 2)
check("broken feed marked, not raised", results[0]["status"] in ("error", "partial"))
check("healthy feed still completes ok", results[1]["status"] == "ok")

print("\n[6] Conditional GET: cached ETag gets a 304, cache left untouched (polite re-sync)")
del download_calls[:], recorded[:], payload_plan[:]
sanctions.db.get_source_sync_meta = lambda key: {"etag": "abc123", "last_modified": None}
sanctions.db.source_hashes = lambda name: {"E1": "h", "E2": "h"}


def not_modified_download(url, dest, *, timeout=90, etag=None, last_modified=None):
    download_calls.append((url, etag, last_modified))
    return 0, True, {}


sanctions._download = not_modified_download
r = sanctions.ingest_source(SRC)
check("conditional GET sent the cached ETag", download_calls[0][1] == "abc123")
check("304 short-circuits to ok without re-parsing", r["status"] == "ok" and r.get("not_modified") is True)
check("record count reflects the existing cache, not a fresh parse", r["records"] == 2)
sanctions._download = fake_download
sanctions.db.get_source_sync_meta = lambda key: None
sanctions.db.source_hashes = lambda name: {}

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
