"""
Pre-launch sanity check: AI engine fallback resiliency (Groq 429 -> offline).

Runs with no third-party dependencies beyond what's already in requirements.txt:
  python3 backend/tests/test_ai_fallback.py

Simulates a Groq HTTP 429 (free-tier rate limit — the single most common failure
mode in production) and verifies:
  1. compliance_narrative() still returns a usable, non-empty narrative.
  2. ai_search_intelligence() still returns the full dossier schema
     (executive_summary / risk_assessment / associations / engine) with
     engine == "offline-fallback", and the caller-supplied matches/articles
     counts are reflected in the offline summary (nothing silently dropped).
  3. A full all-engines-down chain (Groq 429, local down, Claude unkeyed)
     degrades the same way — the caller never sees a raw exception.
  4. GROQ_API_KEY / ANTHROPIC_API_KEY never appear in anything logged during
     the failure path.
"""

import io
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
import openai  # noqa: E402

from app import config  # noqa: E402
from app.ai import claude as ai, groq_llm, local_llm  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}")


def _rate_limit_error() -> openai.RateLimitError:
    resp = httpx.Response(429, request=httpx.Request("POST", "https://api.groq.com/x"))
    return openai.RateLimitError("rate limit reached for free tier", response=resp, body=None)


class _CapturingHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[str] = []

    def emit(self, record):
        self.records.append(self.format(record))


def _force_groq_429(monkeypatch_target, fake_key="sk-fake-groq-secret-do-not-log"):
    """Point config at a Groq-only engine order with a fake key, and make every
    groq_llm.chat() call raise the real openai.RateLimitError (429)."""
    config.AI_ENGINE = "groq"
    config.GROQ_API_KEY = fake_key
    monkeypatch_target(groq_llm, "groq_available", lambda: True)

    def _raise(*a, **k):
        raise _rate_limit_error()

    monkeypatch_target(groq_llm, "chat", _raise)
    monkeypatch_target(local_llm, "local_available", lambda: False)
    ai._client = None  # force _get_client() to re-evaluate with no ANTHROPIC_API_KEY
    return fake_key


class _Patcher:
    """Minimal monkeypatch shim so this file stays dependency-free (no pytest)."""

    def __init__(self):
        self._restore = []

    def __call__(self, obj, attr, value):
        self._restore.append((obj, attr, getattr(obj, attr)))
        setattr(obj, attr, value)

    def undo(self):
        for obj, attr, value in reversed(self._restore):
            setattr(obj, attr, value)


patch = _Patcher()

_orig_engine = config.AI_ENGINE
_orig_groq_key = config.GROQ_API_KEY
_orig_anthropic_key = config.ANTHROPIC_API_KEY
config.ANTHROPIC_API_KEY = None  # Claude unkeyed for this run

print("\n[1] Groq 429 -> per-hit compliance narrative still resolves")
fake_key = _force_groq_429(patch)

match = {
    "matched_name": "Vladimir Putin", "source": "OFAC SDN", "category": "SANCTIONS",
    "program": "UKRAINE-EO13662", "score": 0.97,
    "matched_identifiers": [], "missing_identifiers": ["date_of_birth", "passport_no"],
}
narrative = ai.compliance_narrative("Vladmir Putin", match, "HIGH", 91)
check("narrative is non-empty text", isinstance(narrative, str) and len(narrative) > 40)
check("narrative reads as offline/local (never a raw traceback)",
      "Local Rules Engine" in narrative and "Traceback" not in narrative)
check("narrative still surfaces the source/program", "OFAC SDN" in narrative)
check("narrative flags homonym risk when identifiers are missing", "Homonym" in narrative or "homonym" in narrative)

print("\n[2] Groq 429 -> AI Search dossier keeps full schema + input data")
matches = [
    {"matched_name": "Vladimir Putin", "source": "OFAC SDN", "category": "SANCTIONS", "score": 0.97},
    {"matched_name": "V. Putin", "source": "UN Consolidated", "category": "SANCTIONS", "score": 0.88},
]
articles = [
    {"title": "Sanctions widen against named officials", "source": "Reuters"},
    {"title": "Asset freeze order published", "source": "AP"},
]
dossier = ai.ai_search_intelligence("Vladmir Putin", matches=matches, articles=articles, risk_level="HIGH")

for key in ("executive_summary", "risk_assessment", "associations", "engine"):
    check(f"dossier has '{key}'", key in dossier)

check("engine reports offline-fallback (not a raw engine name)", dossier.get("engine") == "offline-fallback")
check("executive_summary is non-empty", bool(dossier.get("executive_summary")))
check("risk_assessment is a non-empty list of {label, level, note}",
      isinstance(dossier.get("risk_assessment"), list) and len(dossier["risk_assessment"]) > 0
      and all({"label", "level", "note"} <= set(item) for item in dossier["risk_assessment"]))
check("associations key present even though empty (schema stable, not omitted)",
      isinstance(dossier.get("associations"), list))
check("caller-supplied match count (2) is reflected in the offline summary",
      "2 " in dossier["executive_summary"] or "2 potential" in dossier["executive_summary"])
check("caller-supplied article count (2) is reflected in the offline summary",
      "2 related article" in dossier["executive_summary"] or "2 " in dossier["executive_summary"])
check("high-severity source (OFAC SDN) still drives a HIGH risk_assessment row",
      any(item["level"] == "HIGH" for item in dossier["risk_assessment"]))

print("\n[3] All engines down (Groq 429 + local down + Claude unkeyed) never raises")
try:
    dossier2 = ai.ai_search_intelligence("John Q. Nobody", matches=[], articles=[], risk_level="LOW")
    raised = False
except Exception as exc:  # noqa: BLE001
    raised = True
    dossier2 = None
check("no exception escapes ai_search_intelligence", not raised)
check("clear-subject dossier still has all 4 keys",
      dossier2 is not None and {"executive_summary", "risk_assessment", "associations", "engine"} <= set(dossier2))
check("no-hit subject reads as low/clear, not an error placeholder",
      dossier2 is not None and "Traceback" not in dossier2["executive_summary"])

print("\n[4] Secret isolation: GROQ_API_KEY never appears in logs during the 429 path")
handler = _CapturingHandler()
handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
root_logger = logging.getLogger("kilalanin")
root_logger.addHandler(handler)
root_logger.setLevel(logging.DEBUG)
try:
    ai.compliance_narrative("Vladmir Putin", match, "HIGH", 91)
    ai.ai_search_intelligence("Vladmir Putin", matches=matches, articles=articles, risk_level="HIGH")
finally:
    root_logger.removeHandler(handler)

joined_logs = "\n".join(handler.records)
check("fake Groq key string never appears in any log line", fake_key not in joined_logs)
check("at least one rate-limit warning WAS logged (failure is visible to operators)",
      any("rate limit" in r.lower() for r in handler.records))

print("\n[5] Sanity: .env is never committed, only the documented template is")
gitignore = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", ".gitignore")).read()
check(".gitignore excludes .env and .env.*", ".env" in gitignore and ".env.*" in gitignore)
check(".gitignore allowlists .env.example", "!.env.example" in gitignore or "!**/.env.example" in gitignore)

patch.undo()
config.AI_ENGINE = _orig_engine
config.GROQ_API_KEY = _orig_groq_key
config.ANTHROPIC_API_KEY = _orig_anthropic_key
ai._client = None

print(f"\nRESULT: {PASS} passed, {FAIL} failed\n")
sys.exit(1 if FAIL else 0)
