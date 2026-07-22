# Background task queue: submit a function, get a task_id, poll for progress — JOB_WORKERS/JOB_QUEUE_MAX/AI_MAX_CONCURRENCY bound it so one tenant's batch can't starve another's interactive screen.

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

DONE, ERROR, RUNNING, QUEUED = "done", "error", "running", "queued"


class QueueFull(RuntimeError):
    """Backlog is at capacity; the caller should shed load with a 429."""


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

# threads not processes: the workload is I/O-bound (Ollama HTTP + SQLite), both release the GIL
_POOL = ThreadPoolExecutor(max_workers=config.JOB_WORKERS, thread_name_prefix="kilala-job")

# ThreadPoolExecutor's own queue is unbounded, so the JOB_QUEUE_MAX cap is enforced here instead
_inflight = 0
_inflight_lock = threading.Lock()


def backend_kind() -> str:
    return _BACKEND.kind


def _finish(job_id: str, **fields) -> None:
    global _inflight
    _BACKEND.update(job_id, updated=time.time(), **fields)
    with _inflight_lock:
        _inflight = max(0, _inflight - 1)


def submit(fn: Callable[..., Any], *args, company_id: str, actor: str,
           kind: str = "task", **kwargs) -> str:
    # company_id/actor are required so get_for_tenant() can scope polling — a task's result holds screening data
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
        # extra lets a worker attach live state (e.g. `partial`, the dossier token stream) without clobbering reserved fields
        fields: dict[str, Any] = {"detail": detail, "updated": time.time()}
        if percent is not None:
            fields["percent"] = max(0, min(100, int(percent)))
        for k, v in extra.items():
            if k not in ("id", "status", "result", "error", "created",
                         "company_id", "actor", "kind"):
                fields[k] = v
        _BACKEND.update(job_id, **fields)

    # snapshots the demo-session routing ContextVar (demo.py) so it survives the hop onto the pool thread
    ctx = contextvars.copy_context()

    def _run() -> None:
        _BACKEND.update(job_id, status=RUNNING, detail="starting", updated=time.time())
        try:
            result = ctx.run(fn, report, *args, **kwargs)
            _finish(job_id, status=DONE, detail="done", percent=100, result=result)
        except Exception as exc:  # noqa: BLE001
            log.exception("Task %s (%s) failed", job_id, kind)
            # the error string reaches the browser toast, so only exceptions opting in via `user_facing = True` skip the generic message
            if getattr(exc, "user_facing", False):
                msg = str(exc) or exc.__class__.__name__
            else:
                msg = "The task failed unexpectedly. Details were logged on the server."
            _finish(job_id, status=ERROR, detail="error", error=msg)

    try:
        _POOL.submit(_run)
    except Exception:
        # pool rejected the work (e.g. interpreter shutting down) — don't leak the backlog slot just reserved
        with _inflight_lock:
            _inflight = max(0, _inflight - 1)
        raise
    return job_id


def get(job_id: str) -> dict | None:
    """Raw task state. Prefer get_for_tenant() on any request-facing path."""
    return _BACKEND.get(job_id)


def get_for_tenant(job_id: str, company_id: str) -> dict | None:
    # None for both a missing task and another tenant's task, so a 404 can't be used to probe which ids exist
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
