"""Local AI engine: Ollama's OpenAI-compatible API at localhost:11434/v1 (throwaway mock key); fail-soft so the caller drops to the deterministic fallback narrative on any error."""

from __future__ import annotations

import logging
import threading
import time

from .. import config

log = logging.getLogger("kilalanin.ai.local")

# Bounds concurrent generations against Ollama's single model/GPU; overloading it slows every in-flight call past OLLAMA_TIMEOUT, so waiters past AI_QUEUE_TIMEOUT raise and fall back instead of degrading silently.
_slots = threading.Semaphore(max(1, config.AI_MAX_CONCURRENCY))
_waiting = 0
_waiting_lock = threading.Lock()


class LocalAIBusy(RuntimeError):
    """No local-AI slot became available within the queue timeout."""


def local_load() -> dict:
    """Observability for the AI queue (surfaced on /v1/settings/health)."""
    with _waiting_lock:
        return {"max_concurrency": config.AI_MAX_CONCURRENCY, "waiting": _waiting}

try:
    from openai import OpenAI  # type: ignore
    _SDK = True
except Exception:  # noqa: BLE001
    _SDK = False

_client = None
# Cheap availability cache so we don't probe the socket on every hit.
_avail_cache: tuple[float, bool] | None = None
_AVAIL_TTL = 30.0  # seconds


def _get_client():
    global _client
    if not _SDK:
        return None
    if _client is None:
        _client = OpenAI(
            base_url=config.OLLAMA_BASE_URL,
            api_key=config.OLLAMA_API_KEY,  # mock key — Ollama ignores it
            timeout=config.OLLAMA_TIMEOUT,
            max_retries=0,
        )
    return _client


def local_available() -> bool:
    """True if a local Ollama server answers on the configured base URL; cached briefly, probed with a tight timeout."""
    global _avail_cache
    if config.AI_ENGINE == "offline":
        return False
    now = time.monotonic()
    if _avail_cache and now - _avail_cache[0] < _AVAIL_TTL:
        return _avail_cache[1]
    ok = False
    client = _get_client()
    if client is not None:
        try:
            # /v1/models is cheap and confirms the daemon is up.
            client.with_options(timeout=2.5).models.list()
            ok = True
        except Exception as exc:  # noqa: BLE001
            log.debug("Ollama not available: %s", exc)
            ok = False
    _avail_cache = (now, ok)
    return ok


def chat(system: str, user: str, *, max_tokens: int = 700, json_mode: bool = False,
         on_token=None) -> str:
    """Single-turn completion against local llama3.1, serialised behind `_slots`; raises on any failure. Streams via `on_token` if given."""
    global _waiting
    client = _get_client()
    if client is None:
        raise RuntimeError("openai SDK unavailable for local engine")

    with _waiting_lock:
        _waiting += 1
    try:
        acquired = _slots.acquire(timeout=config.AI_QUEUE_TIMEOUT)
    finally:
        with _waiting_lock:
            _waiting -= 1
    if not acquired:
        raise LocalAIBusy(
            f"local AI busy — no slot within {config.AI_QUEUE_TIMEOUT}s "
            f"(max concurrency {config.AI_MAX_CONCURRENCY})"
        )
    try:
        return _generate(client, system, user, max_tokens=max_tokens,
                         json_mode=json_mode, on_token=on_token)
    finally:
        _slots.release()


def _generate(client, system: str, user: str, *, max_tokens: int, json_mode: bool,
              on_token=None) -> str:
    """The raw call. Assumes an AI slot is already held."""
    kwargs: dict = {
        "model": config.OLLAMA_MODEL,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if json_mode:
        # Ollama honours OpenAI's response_format for JSON-constrained output.
        kwargs["response_format"] = {"type": "json_object"}
    if on_token is None:
        resp = client.chat.completions.create(**kwargs)
        return (resp.choices[0].message.content or "").strip()

    parts: list[str] = []
    for chunk in client.chat.completions.create(stream=True, **kwargs):
        delta = chunk.choices[0].delta.content if chunk.choices else None
        if not delta:
            continue
        parts.append(delta)
        # A broken UI hook must never abort a generation mid-stream.
        try:
            on_token("".join(parts))
        except Exception:  # noqa: BLE001
            log.debug("on_token callback failed; continuing without streaming")
            on_token = lambda _t: None  # noqa: E731
    return "".join(parts).strip()
