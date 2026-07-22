"""Groq engine: OpenAI-compatible endpoint for Groq's hosted free tier (default model
llama-3.1-8b-instant); fail-soft like local_llm.py so the caller always drops to the
deterministic fallback narrative — including on HTTP 429 rate limits, which the free
tier hits often and which callers log distinctly from other failures."""

from __future__ import annotations

import logging

from .. import config

log = logging.getLogger("kilalanin.ai.groq")

try:
    from openai import OpenAI, RateLimitError  # type: ignore
    _SDK = True
except Exception:  # noqa: BLE001
    _SDK = False

    class RateLimitError(Exception):  # type: ignore
        """Placeholder so `except groq_llm.RateLimitError` stays valid without the SDK installed."""


_client = None


def _get_client():
    global _client
    if not (_SDK and config.GROQ_API_KEY):
        return None
    if _client is None:
        _client = OpenAI(
            base_url=config.GROQ_BASE_URL,
            api_key=config.GROQ_API_KEY,
            timeout=config.GROQ_TIMEOUT,
            max_retries=0,
        )
    return _client


def groq_available() -> bool:
    """True if a Groq API key is configured. Unlike local_available(), this skips a live
    network probe — Groq is a hosted service (not a daemon that's simply "not running"),
    and probing would spend request quota against the free tier's rate limit for no
    benefit; real failures (429 or otherwise) surface per-call and are handled there."""
    if config.AI_ENGINE == "offline":
        return False
    return _get_client() is not None


def chat(system: str, user: str, *, max_tokens: int = 700, json_mode: bool = False,
         on_token=None) -> str:
    """Single-turn completion against Groq; raises on any failure (RateLimitError on 429,
    or any other SDK/network error) so the caller can fall back. No retry here — retrying
    a rate-limited free-tier key just burns more of the same limit."""
    client = _get_client()
    if client is None:
        raise RuntimeError("Groq API key not configured")
    return _generate(client, system, user, max_tokens=max_tokens, json_mode=json_mode, on_token=on_token)


def _generate(client, system: str, user: str, *, max_tokens: int, json_mode: bool,
              on_token=None) -> str:
    kwargs: dict = {
        "model": config.GROQ_MODEL,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if json_mode:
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
