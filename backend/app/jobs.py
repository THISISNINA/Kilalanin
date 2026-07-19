"""
Background task queue with a bounded worker pool and a pluggable state backend.

Submit a function, get a task_id back immediately, poll for progress. The web
request never waits on the work.

WHY A BOUNDED POOL (the actual fix for AI starvation)
-----------------------------------------------------
Moving work off the request thread stops the event loop from blocking, but on
its own it does NOT stop one tenant from starving another — an unbounded
thread-per-task model lets a 1,000-row batch spawn 1,000 workers that all pile
onto the same single-GPU Ollama instance. Every interactive screen then queues
behind them and times out into fallback text. The machine is just as pegged; the
symptom simply moves.

So the design has three bounds, not one:
  1. `JOB_WORKERS` fixed worker threads — total task parallelism is capped.
  2. `JOB_QUEUE_MAX` backlog cap — past this, submit() raises QueueFull and the
     caller returns 429 rather than accepting work it can never drain.
  3. `AI_MAX_CONCURRENCY` (in ai/local_llm.py) — caps concurrent generations at
     the model itself, which is the real scarce resource.

Together, an oversized batch degrades into a longer queue with honest progress
reporting, instead of an OOM or a cross-tenant timeout cascade.

STATE BACKEND
  * default — in-process memory (single node).
  * REDIS_URL set (and `redis` installed) — state lives in Redis so any instance
    can serve the poll, enabling horizontal scaling behind a load balancer.

Note the split: the Redis backend shares *state*, not *execution*. Workers still
run on the node that accepted the submit. That is the right trade for a
locally-hosted, on-device-AI deployment — the AI is pinned to the box's GPU
anyway, so distributing execution would buy nothing. To move to a real broker
(Celery/RQ/Dramatiq) later, reimplement submit() to enqueue and run workers as a
separate process: the router and frontend contracts below do not change.

TENANCY
Every task records the submitting tenant. `get_for_tenant()` is the only read
path exposed to routers, so one tenant can never poll another's task_id and read
its screening result out of the payload.
"""

from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import config

log = logging.getLogger("kilalanin.jobs")

Reporter = Callable[..., None]

# Terminal states — a task in one of these no longer occupies the backlog.
DONE, ERROR, RUNNING, QUEUED = "done", "error", "running", "queued"


class QueueFull(RuntimeError):
    """Backlog is at capacity; the caller should shed load with a 429."""


# --- State backends ---------------------------------------------------------
class _MemoryBackend:
    kind = "memory"

    def __init__(self) -> None:
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def set(self, job_id: str, state: dict) -> None:
        with self._lock:
            self._prune()
            self._jobs[job_id] = state

    def update(self, job_id: str, **fields) -> None:
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(fields)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def _prune(self) -> None:
        now = time.time()
        for j in [k for k, v in self._jobs.items()
                  if now - v.get("created", now) > config.JOB_TTL_SECONDS]:
            self._jobs.pop(j, None)


class _RedisBackend:
    kind = "redis"

    def __init__(self, client) -> None:  # noqa: ANN001
        self._r = client

    def _key(self, job_id: str) -> str:
        return f"kilala:job:{job_id}"

    def set(self, job_id: str, state: dict) -> None:
        self._r.set(self._key(job_id), json.dumps(state), ex=config.JOB_TTL_SECONDS)

    def update(self, job_id: str, **fields) -> None:
        cur = self.get(job_id) or {}
        cur.update(fields)
        self.set(job_id, cur)

    def get(self, job_id: str) -> dict | None:
        raw = self._r.get(self._key(job_id))
        return json.loads(raw) if raw else None


def _make_backend():
    if config.REDIS_URL:
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(config.REDIS_URL, decode_responses=True)
            client.ping()
            return _RedisBackend(client)
        except Exception as exc:  # noqa: BLE001
            log.warning("REDIS_URL set but Redis unavailable (%s) — using memory job store", exc)
    return _MemoryBackend()


_BACKEND = _make_backend()

# Fixed-size pool. Threads (not processes) because the workload is I/O-bound:
# it waits on Ollama's HTTP socket and on SQLite, both of which release the GIL.
_POOL = ThreadPoolExecutor(max_workers=config.JOB_WORKERS, thread_name_prefix="kilala-job")

# Backlog accounting. ThreadPoolExecutor's internal queue is unbounded, so the
# cap is enforced here: _inflight counts tasks submitted but not yet terminal.
_inflight = 0
_inflight_lock = threading.Lock()


def backend_kind() -> str:
    return _BACKEND.kind


def _finish(job_id: str, **fields) -> None:
    """Write a terminal state and release the backlog slot exactly once."""
    global _inflight
    _BACKEND.update(job_id, updated=time.time(), **fields)
    with _inflight_lock:
        _inflight = max(0, _inflight - 1)


# --- Public API -------------------------------------------------------------
def submit(fn: Callable[..., Any], *args, company_id: str, actor: str,
           kind: str = "task", **kwargs) -> str:
    """Queue fn(report, *args, **kwargs) on the worker pool; return a task id.

    `company_id` / `actor` are REQUIRED and recorded on the task so polling can
    be tenant-scoped — a task's result payload holds screening data, so an
    unowned task would be readable by any authenticated caller.

    The worker receives `report(detail, percent=None)` as its first argument to
    stream progress back to pollers.

    Raises QueueFull when the backlog is saturated.
    """
    global _inflight
    with _inflight_lock:
        if _inflight >= config.JOB_QUEUE_MAX:
            raise QueueFull(
                f"Task queue is at capacity ({config.JOB_QUEUE_MAX} tasks in flight)."
            )
        _inflight += 1

    job_id = "task_" + uuid.uuid4().hex[:16]
    now = time.time()
    _BACKEND.set(job_id, {
        "id": job_id, "status": QUEUED, "detail": "queued", "percent": 0,
        "result": None, "error": None, "created": now, "updated": now,
        "company_id": company_id, "actor": actor, "kind": kind,
    })

    def report(detail: str, percent: int | None = None, **extra: Any) -> None:
        # `extra` lets a worker attach auxiliary live state — today `partial`,
        # the token stream of the dossier being drafted. Reserved task fields
        # can't be clobbered from here.
        fields: dict[str, Any] = {"detail": detail, "updated": time.time()}
        if percent is not None:
            fields["percent"] = max(0, min(100, int(percent)))
        for k, v in extra.items():
            if k not in ("id", "status", "result", "error", "created",
                         "company_id", "actor", "kind"):
                fields[k] = v
        _BACKEND.update(job_id, **fields)

    # Snapshot the submitter's context so request-scoped state — most notably
    # the demo-session routing ContextVar (demo.py) — survives the hop onto the
    # pool thread. Without this, a demo visitor's background screening would
    # escape its in-memory workspace and write to the real database.
    ctx = contextvars.copy_context()

    def _run() -> None:
        _BACKEND.update(job_id, status=RUNNING, detail="starting", updated=time.time())
        try:
            result = ctx.run(fn, report, *args, **kwargs)
            _finish(job_id, status=DONE, detail="done", percent=100, result=result)
        except Exception as exc:  # noqa: BLE001
            log.exception("Task %s (%s) failed", job_id, kind)
            # The error string reaches the browser toast, so it must not leak
            # internals (paths, connection strings, driver errors). Exceptions
            # written FOR the user opt in via a `user_facing = True` class
            # attribute (e.g. the demo screening quota); everything else gets a
            # generic message — the full traceback is already in the log above.
            if getattr(exc, "user_facing", False):
                msg = str(exc) or exc.__class__.__name__
            else:
                msg = "The task failed unexpectedly. Details were logged on the server."
            _finish(job_id, status=ERROR, detail="error", error=msg)

    try:
        _POOL.submit(_run)
    except Exception:
        # Pool rejected the work (e.g. interpreter shutting down) — never leak
        # the backlog slot we just reserved.
        with _inflight_lock:
            _inflight = max(0, _inflight - 1)
        raise
    return job_id


def get(job_id: str) -> dict | None:
    """Raw task state. Prefer get_for_tenant() on any request-facing path."""
    return _BACKEND.get(job_id)


def get_for_tenant(job_id: str, company_id: str) -> dict | None:
    """Task state, but only if `company_id` submitted it.

    Returns None both for a missing task and for another tenant's task, so the
    caller's 404 cannot be used to probe which task ids exist.
    """
    job = _BACKEND.get(job_id)
    if not job or job.get("company_id") != company_id:
        return None
    return job


def queue_stats() -> dict:
    with _inflight_lock:
        inflight = _inflight
    return {
        "backend": _BACKEND.kind,
        "workers": config.JOB_WORKERS,
        "inflight": inflight,
        "capacity": config.JOB_QUEUE_MAX,
        "saturated": inflight >= config.JOB_QUEUE_MAX,
    }
