"""
AI layer — engine-agnostic compliance intelligence.

Primary engine is a **local, 100% free Ollama** model (llama3.1) reached over its
OpenAI-compatible endpoint (see ai/local_llm.py). Anthropic Claude is an optional
secondary engine when a key is configured. Engine order is driven by
`config.AI_ENGINE` ("local" | "claude" | "offline").

Responsibilities:
  1. compliance_narrative()  – per-hit narrative: what was found, why the risk
     level, which identifiers are missing (homonym management), next steps.
  2. classify_pep() / classify_adverse_media() / classify_media_batch() –
     classify scraped/searched text into PEP roles and adverse-media categories.
  3. ai_search_intelligence() – structured "AI Search" dossier (executive
     summary, localized risk assessment, corporate/political associations).

When no engine is reachable (Ollama down, no key, or a timeout), every function
degrades to a deterministic, professionally-worded fallback — never a raw
placeholder tag — so the pipeline stays presentable and never blocks.

The AI is advisory only: it explains and recommends. It never sets the final
disposition — a human analyst does that.
"""

from __future__ import annotations

import json
import logging

from .. import config
from . import local_llm

log = logging.getLogger("kilalanin.ai")

try:
    import anthropic  # type: ignore
    _SDK = True
except Exception:  # noqa: BLE001
    _SDK = False

_client = None


class AIUnavailable(RuntimeError):
    """Raised when no configured engine could serve a generation."""


def _get_client():
    global _client
    if not (_SDK and config.ANTHROPIC_API_KEY):
        return None
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


def _claude_available() -> bool:
    return _get_client() is not None


def _engine_order() -> list[str]:
    if config.AI_ENGINE == "offline":
        return []
    if config.AI_ENGINE == "claude":
        return ["claude", "local"]
    return ["local", "claude"]  # default: local Ollama first


def ai_available() -> bool:
    """True if any live engine can serve (local Ollama up, or Claude keyed)."""
    for eng in _engine_order():
        if eng == "local" and local_llm.local_available():
            return True
        if eng == "claude" and _claude_available():
            return True
    return False


def engine_status() -> dict:
    """Diagnostic snapshot for /health and the UI HUD."""
    active = "offline-fallback"
    for eng in _engine_order():
        if eng == "local" and local_llm.local_available():
            active = f"local:{config.OLLAMA_MODEL}"
            break
        if eng == "claude" and _claude_available():
            active = f"claude:{config.CLAUDE_MODEL}"
            break
    return {
        "engine": active,
        "preference": config.AI_ENGINE,
        "local_model": config.OLLAMA_MODEL,
        "local_up": local_llm.local_available(),
        "claude_keyed": _claude_available(),
    }


def _generate(system: str, user: str, *, max_tokens: int = 700, json_mode: bool = False,
              on_token=None) -> str:
    """Run a single generation through the configured engine chain.

    Tries each engine in `_engine_order()`; returns the first success. Raises
    AIUnavailable if every engine is unreachable or errors, so callers can drop
    to their deterministic fallback.

    `on_token(text_so_far)` streams the local engine's generation as it is
    produced; the Claude path returns whole (it is the secondary engine and the
    live feed is a local-LLM UX feature).
    """
    last_exc: Exception | None = None
    for eng in _engine_order():
        try:
            if eng == "local":
                if not local_llm.local_available():
                    continue
                return local_llm.chat(system, user, max_tokens=max_tokens,
                                      json_mode=json_mode, on_token=on_token)
            if eng == "claude":
                client = _get_client()
                if client is None:
                    continue
                resp = client.messages.create(
                    model=config.CLAUDE_MODEL,
                    max_tokens=max_tokens,
                    thinking={"type": "adaptive"},
                    system=system,
                    messages=[{"role": "user", "content": user}],
                )
                return "".join(b.text for b in resp.content if b.type == "text").strip()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log.warning("%s engine failed (%s) — trying next / fallback", eng, exc)
    raise AIUnavailable(str(last_exc) if last_exc else "no engine configured")


def _loads_lenient(text: str):
    """Parse JSON that a local model may have wrapped in prose / code fences."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        # Salvage the first {...} or [...] block.
        for open_c, close_c in (("[", "]"), ("{", "}")):
            i, j = text.find(open_c), text.rfind(close_c)
            if 0 <= i < j:
                try:
                    return json.loads(text[i : j + 1])
                except Exception:  # noqa: BLE001
                    pass
        raise


SYSTEM_PROMPT = (
    "You are a compliance analyst assistant for an AML/CFT name-screening platform. "
    "You write concise, regulator-ready narratives for potential watchlist matches. "
    "You NEVER declare a definitive true match and you NEVER instruct the system to "
    "auto-clear or auto-block — you prepare information for a human analyst's final "
    "determination. Align language with FATF, US BSA/AML, EU AMLD 4/5/6, UK MLR, "
    "Australia AML/CTF and New Zealand AML/CFT expectations. Flag missing identifiers "
    "(date of birth, nationality, passport/national ID) as homonym risk and recommend "
    "escalation when identity cannot be confirmed."
)


def _offline_narrative(subject_name: str, match: dict, risk_level: str) -> str:
    """Polished, deterministic narrative used when no AI key is configured.

    Reads as a professional Local Rules Engine finding — no raw "[Offline …]"
    placeholder — so the exported report and case view stay presentable even
    without ANTHROPIC_API_KEY.
    """
    missing = match.get("missing_identifiers") or []
    program = match.get("program") or match.get("source") or "the designated program"
    pct = f"{match['score']:.0%}"

    # Human-readable marker list, e.g. "DOB, Passport, Nationality".
    label = {
        "date_of_birth": "DOB", "passport_no": "Passport",
        "national_id": "ID", "nationality": "Nationality",
        "country_residence": "Country of Residence",
    }
    missing_markers = ", ".join(label.get(m, m.replace("_", " ").title()) for m in missing)

    parts = [
        f"Local Rules Engine Match: Input subject '{subject_name}' produced a {pct} "
        f"match against '{match['matched_name']}' on {match['source']}.",
        f"Reason: partial name match identified under Program {program}.",
    ]
    if missing_markers:
        parts.append(
            f"Missing corroborating markers ({missing_markers}). Homonym risk is high."
        )
    else:
        parts.append(
            "Supplied identifiers corroborate this match; homonym risk is reduced but "
            "not eliminated."
        )
    parts.append(
        f"Composite risk assessed as {risk_level}. Action Required: Analyst review "
        "recommended to manually confirm or dismiss. This engine does not auto-clear "
        "or auto-block."
    )
    return " ".join(parts)


def compliance_narrative(subject_name: str, match: dict, risk_level: str, risk_score: int,
                         on_token=None) -> str:
    """Generate a compliance narrative for a single hit.

    `on_token(text_so_far)` receives the draft as it streams off the local
    model, so the UI can render the dossier in real time."""
    user = (
        f"Subject screened: {subject_name}\n"
        f"Candidate match: {match['matched_name']}\n"
        f"Source / list: {match['source']} ({match['category']})\n"
        f"List program / detail: {match.get('program') or 'n/a'}\n"
        f"Fuzzy name-match score: {match['score']:.2%}\n"
        f"Corroborated identifiers: {', '.join(match.get('matched_identifiers') or []) or 'none'}\n"
        f"Missing identifiers: {', '.join(match.get('missing_identifiers') or []) or 'none'}\n"
        f"Composite risk level: {risk_level} ({risk_score}/100)\n\n"
        "Write a 3-5 sentence compliance narrative: what was found, why this risk "
        "level, what identifiers are missing, and the recommended next step for the "
        "analyst. Do not declare a definitive match; do not auto-clear or auto-block."
    )
    try:
        return _generate(SYSTEM_PROMPT, user, max_tokens=600, on_token=on_token)
    except AIUnavailable:
        return _offline_narrative(subject_name, match, risk_level)


def classify_pep(name: str, scraped_text: str) -> dict:
    """Classify whether scraped/searched text indicates a PEP and which role.

    Returns {is_pep, role, tier, rationale}. When no engine is reachable, returns
    a conservative 'undetermined' finding (no raw placeholder tag) so the analyst
    still reviews manually.
    """
    system = (
        "Classify whether the person is a Politically Exposed Person (PEP). "
        "Roles: head of state, minister, judge, military official, diplomat, "
        "state-owned-enterprise executive, or close associate/relative. "
        "Respond ONLY with JSON: {\"is_pep\":bool,\"role\":str|null,"
        "\"tier\":\"domestic\"|\"foreign\"|\"international_org\"|null,\"rationale\":str}."
    )
    try:
        return _loads_lenient(
            _generate(system, f"Name: {name}\n\nSource text:\n{scraped_text[:6000]}",
                      max_tokens=500, json_mode=True)
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("PEP classification unavailable: %s", exc)
        return {
            "is_pep": None, "role": None, "tier": None,
            "rationale": ("Local Rules Engine: PEP status could not be automatically "
                          "determined from available sources. Manual analyst review "
                          "recommended."),
        }


# Keyword map for the offline / no-key fallback classifier.
_MEDIA_KEYWORDS = {
    "money_laundering": ["money launder", "laundering", "aml"],
    "fraud": ["fraud", "ponzi", "scam", "embezzl"],
    "corruption": ["corrupt", "kickback"],
    "bribery": ["bribe", "bribery"],
    "terrorist_financing": ["terror financ", "financing of terror", "cft"],
    "terrorism": ["terror", "extremis"],
    "sanctions_evasion": ["sanction", "evasion", "evade sanction"],
    "tax_evasion": ["tax evasion", "tax fraud", "offshore"],
    "organized_crime": ["cartel", "mafia", "organized crime", "trafficking ring"],
    "trafficking": ["traffick", "smuggl"],
    "cybercrime": ["hack", "ransomware", "cyber"],
    "financial_crime": ["financial crime", "insider trading", "market abuse"],
    "regulatory_breach": ["fined", "penalty", "regulator", "sec charges", "settlement"],
    "violent_crime": ["murder", "assault", "kidnap"],
}
_RISK_RANK = {
    "terrorism": "HIGH", "terrorist_financing": "HIGH", "sanctions_evasion": "HIGH",
    "money_laundering": "HIGH", "organized_crime": "HIGH", "trafficking": "HIGH",
    "fraud": "MEDIUM", "corruption": "MEDIUM", "bribery": "MEDIUM",
    "financial_crime": "MEDIUM", "tax_evasion": "MEDIUM", "cybercrime": "MEDIUM",
    "violent_crime": "MEDIUM", "regulatory_breach": "LOW",
}


def _offline_media(name: str, articles: list[dict]) -> list[dict]:
    out = []
    for a in articles:
        text = f"{a.get('title','')} {a.get('summary','') or a.get('description','')}".lower()
        cats = [c for c, kws in _MEDIA_KEYWORDS.items() if any(k in text for k in kws)]
        risk = "LOW"
        for c in cats:
            r = _RISK_RANK.get(c, "LOW")
            if r == "HIGH" or (r == "MEDIUM" and risk == "LOW"):
                risk = r
        out.append({
            "categories": cats or ["uncategorized"],
            "risk": risk if cats else "LOW",
            "summary": "Local keyword screen: " + (a.get("title") or "")[:180],
        })
    return out


def classify_media_batch(name: str, articles: list[dict]) -> list[dict]:
    """Classify a batch of news articles about `name` in a single call.

    Returns one {categories, risk, summary} per input article (same order).
    Falls back to a deterministic keyword classifier without an API key.
    """
    from ..ingestion.sources import ADVERSE_MEDIA_CATEGORIES

    if not articles:
        return []

    listing = "\n".join(
        f"{i}. {a.get('title','')} — {a.get('source','')}" for i, a in enumerate(articles)
    )
    system = (
        "You are an adverse-media screening classifier. For each news "
        "headline about the subject, assess relevance and assign risk "
        "categories from this taxonomy: " + ", ".join(ADVERSE_MEDIA_CATEGORIES)
        + '. Respond ONLY with a JSON object {"items":[...]} where each item i '
        'corresponds to headline i: {"index":int,"categories":[str],'
        '"risk":"HIGH"|"MEDIUM"|"LOW"|"NONE","summary":str}. Use "NONE" and empty '
        "categories when a headline is not adverse or clearly about a different subject."
    )
    try:
        parsed = _loads_lenient(
            _generate(system, f"Subject: {name}\n\nHeadlines:\n{listing}",
                      max_tokens=1500, json_mode=True)
        )
        if isinstance(parsed, dict):
            parsed = parsed.get("items", [])
        by_idx = {p.get("index", i): p for i, p in enumerate(parsed)}
        return [
            {
                "categories": by_idx.get(i, {}).get("categories", []),
                "risk": by_idx.get(i, {}).get("risk", "LOW"),
                "summary": by_idx.get(i, {}).get("summary", a.get("title", "")),
            }
            for i, a in enumerate(articles)
        ]
    except Exception as exc:  # noqa: BLE001
        log.warning("Media batch classification failed, using offline: %s", exc)
        return _offline_media(name, articles)


def classify_adverse_media(name: str, article_text: str) -> dict:
    """Classify an article into the adverse-media risk taxonomy."""
    from ..ingestion.sources import ADVERSE_MEDIA_CATEGORIES

    system = (
        "Classify the article's allegations against this taxonomy: "
        + ", ".join(ADVERSE_MEDIA_CATEGORIES)
        + ". Respond ONLY with JSON: {\"categories\":[...],\"summary\":str}."
    )
    try:
        return _loads_lenient(
            _generate(system, f"Subject: {name}\n\nArticle:\n{article_text[:6000]}",
                      max_tokens=500, json_mode=True)
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("Adverse-media classification unavailable: %s", exc)
        return {
            "categories": [],
            "summary": ("Local keyword screen only — automated AI classification "
                        "unavailable; manual review recommended."),
        }


# ── AI Search: structured intelligence dossier ───────────────────────────────
INTEL_SYSTEM = (
    "You are a senior AML/CFT intelligence analyst. Given a screened subject and "
    "the evidence gathered (watchlist matches and open-source news), produce a "
    "concise structured intelligence dossier for a compliance officer. Be factual "
    "and measured; never assert a confirmed identity match; flag homonym risk when "
    "identifiers are missing. Respond ONLY with JSON of the shape: "
    '{"executive_summary": str (2-3 sentences), '
    '"risk_assessment": [{"label": str, "level": "HIGH"|"MEDIUM"|"LOW", "note": str}], '
    '"associations": [{"name": str, "type": "corporate"|"political"|"other", "relationship": str}]}.'
)


def _offline_intel(name: str, matches: list[dict], articles: list[dict], risk_level: str) -> dict:
    """Deterministic dossier used when no live engine is reachable.

    Reads as a polished Local Rules Engine brief — no raw placeholder tags."""
    top = max((m.get("score", 0) for m in matches), default=0)
    lists = sorted({m.get("source") for m in matches if m.get("source")})
    n_media = len(articles or [])
    if matches:
        summary = (
            f"Local Rules Engine screened '{name}' and identified {len(matches)} "
            f"potential watchlist candidate(s) at up to {top:.0%} name confidence"
            + (f" across {', '.join(lists)}" if lists else "")
            + f". Open-source scanning surfaced {n_media} related article(s). "
            "Identity is not confirmed; homonym risk remains until corroborating "
            "identifiers (DOB, passport, national ID, nationality) are verified."
        )
    else:
        summary = (
            f"Local Rules Engine screened '{name}' against sanctions, PEP, law-"
            "enforcement and adverse-media sources and found no qualifying watchlist "
            f"candidate. Open-source scanning surfaced {n_media} related article(s). "
            "Residual risk is assessed as low pending analyst confirmation."
        )
    ra = []
    if matches:
        ra.append({"label": "Watchlist name match", "level": risk_level if risk_level in ("HIGH", "MEDIUM", "LOW") else "MEDIUM",
                   "note": f"{len(matches)} candidate(s); top confidence {top:.0%}. Analyst adjudication required."})
        ra.append({"label": "Homonym / identity risk", "level": "HIGH" if top < 0.95 else "MEDIUM",
                   "note": "Missing corroborating identifiers elevate the risk of a false-positive on a common name."})
    if n_media:
        ra.append({"label": "Adverse media exposure", "level": "MEDIUM",
                   "note": f"{n_media} open-source article(s) reference the subject or a namesake."})
    if not ra:
        ra.append({"label": "Overall exposure", "level": "LOW",
                   "note": "No sanctions, PEP or adverse-media indicators identified."})
    return {"executive_summary": summary, "risk_assessment": ra, "associations": []}


def ai_search_intelligence(name: str, *, matches: list[dict] | None = None,
                           articles: list[dict] | None = None,
                           risk_level: str = "MEDIUM") -> dict:
    """Produce the structured 'AI Search' dossier for a subject.

    Returns {engine, executive_summary, risk_assessment[], associations[]}.
    Falls back to a deterministic professional brief when no engine is reachable.
    """
    matches = matches or []
    articles = articles or []
    match_lines = "\n".join(
        f"- {m.get('matched_name')} on {m.get('source')} "
        f"({m.get('category')}, {float(m.get('score', 0)):.0%})"
        for m in matches[:12]
    ) or "none"
    media_lines = "\n".join(f"- {a.get('title')} ({a.get('source')})" for a in articles[:12]) or "none"
    user = (
        f"Subject: {name}\nComposite risk level: {risk_level}\n\n"
        f"Watchlist candidate matches:\n{match_lines}\n\n"
        f"Open-source news headlines:\n{media_lines}\n\n"
        "Produce the dossier JSON now."
    )
    status = engine_status()
    try:
        dossier = _loads_lenient(_generate(INTEL_SYSTEM, user, max_tokens=1200, json_mode=True))
        dossier.setdefault("executive_summary", "")
        dossier.setdefault("risk_assessment", [])
        dossier.setdefault("associations", [])
        dossier["engine"] = status["engine"]
        return dossier
    except Exception as exc:  # noqa: BLE001
        log.warning("AI Search dossier unavailable, using local brief: %s", exc)
        dossier = _offline_intel(name, matches, articles, risk_level)
        dossier["engine"] = "offline-fallback"
        return dossier
