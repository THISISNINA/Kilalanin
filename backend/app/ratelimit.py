# In-memory fixed-window rate limiting, keyed by (bucket, identity). Single-process only — same
# constraint as demo.py's session registry; a multi-worker deployment needs a shared store (Redis)
# for this to hold across processes, which is fine for now since DEMO_MODE itself requires one worker.

from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_WINDOWS: dict[tuple[str, str], tuple[int, float]] = {}  # (bucket, identity) -> (count, window_start)


class RateLimitExceeded(Exception):
    """Raised when `identity` has exceeded its call budget for `bucket`; main.py maps it to HTTP 429."""

    def __init__(self, retry_after: float) -> None:
        self.retry_after = max(1, int(retry_after) + 1)
        super().__init__(f"Too many requests. Try again in {self.retry_after}s.")


def check(bucket: str, identity: str, limit: int, window_seconds: float) -> None:
    """Raise RateLimitExceeded once `identity` makes more than `limit` calls to `bucket`
    within a rolling `window_seconds`. Call BEFORE doing the guarded work."""
    sweep()
    now = time.time()
    key = (bucket, identity)
    with _LOCK:
        count, started = _WINDOWS.get(key, (0, now))
        if now - started >= window_seconds:
            count, started = 0, now
        count += 1
        _WINDOWS[key] = (count, started)
        if count > limit:
            raise RateLimitExceeded(window_seconds - (now - started))


_last_sweep = 0.0


def sweep(max_age: float = 3600.0, max_every: float = 60.0) -> None:
    """Bound memory: drop windows that closed a while ago. Piggybacks on request traffic like demo.sweep()."""
    global _last_sweep
    now = time.time()
    if now - _last_sweep < max_every:
        return
    _last_sweep = now
    cutoff = now - max_age
    with _LOCK:
        stale = [k for k, (_, started) in _WINDOWS.items() if started < cutoff]
        for k in stale:
            _WINDOWS.pop(k, None)
