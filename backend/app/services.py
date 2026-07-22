"""Screening orchestration: load candidates, fuzzy-match, score risk, draft narratives, persist, and audit. Reused by the live endpoint and the monitoring re-screen job."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import replace
from typing import Callable

from . import cache, db, demo
from .ai import compliance_narrative
from .crypto import DecryptionError, decrypt_field, encrypt_field
from .matching import (
    Candidate, Subject, assess, clamp_threshold, normalize_level, screen, threshold_for_mode,
)
from .matching.fuzzy import normalise
from .source_links import source_url
from .taxonomy import TIERS, is_terrorism

log = logging.getLogger("kilalanin.services")


def subject_key(full_name: str, date_of_birth: str | None = None) -> str:
    """Stable key identifying a screening subject for whitelist suppression."""
    key = normalise(full_name)
    if date_of_birth:
        key += "|" + str(date_of_birth).strip()
    return key


def wl_subject_key(company_id: str | None, full_name: str, date_of_birth: str | None = None) -> str:
    """Company-namespaced whitelist key so one tenant's suppressions never leak into another's."""
    return f"{company_id or 'default'}|{subject_key(full_name, date_of_birth)}"


def _screen_cache_key(subject: Subject, th: float, modules: list[str],
                      tiers: list[int] | None, terror_only: bool) -> str:
    # Excludes tenant/owner deliberately: scoring is tenant-agnostic, and whitelist suppression runs after the cache on every request.
    material = json.dumps({
        "name": normalise(subject.full_name),
        "aliases": sorted(normalise(a) for a in subject.aliases),
        "entity": subject.entity,
        "noise": subject.noise_enabled(),
        "dob": subject.date_of_birth,
        "nationality": subject.nationality,
        "passport": subject.passport_no,
        "national_id": subject.national_id,
        "threshold": th,
        "modules": sorted(modules),
        "tiers": sorted(tiers) if tiers else None,
        "terror_only": terror_only,
        "watchlist": db.watchlist_version(),
    }, sort_keys=True)
    return hashlib.sha256(material.encode()).hexdigest()


def _cand_snapshot(cand: Candidate | None) -> dict:
    """The candidate fields _match_metadata surfaces, as a cacheable dict."""
    if cand is None:
        return {}
    return {
        "date_of_birth": cand.date_of_birth,
        "nationality": cand.nationality,
        "passport_no": cand.passport_no,
        "national_id": cand.national_id,
    }


def _decrypt_or_missing(token: str | None, counter: dict[str, int] | None, source: str) -> str | None:
    """A field that won't decrypt under the active key is a missing identifier, not a reason to
    drop the whole candidate — the name match (and every other identifier) is still meaningful.
    `counter` tallies these separately from genuinely malformed rows so the two failure modes
    aren't conflated in the screening's health reporting."""
    try:
        return decrypt_field(token)
    except DecryptionError:
        if counter is not None:
            counter[source] = counter.get(source, 0) + 1
        return None


def _candidate_from_row(row, names: dict, pii_failures: dict[str, int] | None = None) -> Candidate:
    source = row["source"]
    return Candidate(
        entity_id=row["id"],
        primary_name=row["primary_name"],
        category=row["category"],
        source=source,
        names=names.get(row["id"], [row["primary_name"]]),
        date_of_birth=_decrypt_or_missing(row["date_of_birth"], pii_failures, source),
        nationality=row["nationality"],
        passport_no=_decrypt_or_missing(row["passport_no"], pii_failures, source),
        national_id=_decrypt_or_missing(row["national_id"], pii_failures, source),
        program=row["program"],
        listing_ref=row["listing_ref"],
        source_list_tier=row["source_list_tier"] if "source_list_tier" in row.keys() else None,
        source_list_code=row["source_list_code"] if "source_list_code" in row.keys() else None,
    )


def run_screening(
    *,
    subject: Subject,
    threshold: float | None = None,
    match_mode: str | None = None,
    modules: list[str],
    owner: str,
    company_id: str | None = None,
    client_case_id: str | None = None,
    inquiry_ref: str | None = None,
    batch_id: str | None = None,
    tiers: list[int] | None = None,
    terror_only: bool = False,
    persist: bool = True,
    with_narratives: bool = True,
    report: Callable[..., None] | None = None,
) -> dict:
    """Execute a full screening and (optionally) persist + audit it."""
    say = report or (lambda *_a, **_k: None)
    # Single chokepoint for the demo quota — covers every persisting path (sync, async, batch); no-op outside a demo session.
    if persist:
        demo.enforce_screen_quota()
    settings = db.get_settings("default")
    if match_mode:
        th = threshold_for_mode(match_mode)
    else:
        th = clamp_threshold(threshold if threshold is not None else settings["default_threshold"])
    modules = [m for m in modules if m in settings["enabled_modules"]] or settings["enabled_modules"]

    # When `tiers` is given we ignore the category filter so a tier's records are found regardless of module bucket.
    # 24h fast path: an identical query against an unchanged watchlist reuses the scored match set; tenant/time-sensitive steps still run fresh below.
    cache_key = _screen_cache_key(subject, th, modules, tiers, terror_only)
    cached = cache.screen_matches_get(cache_key)
    degraded_names: set[str] = set()
    if cached is not None:
        cached_matches, cand_meta, degraded_names = cached
        # Hand out copies — nothing downstream may mutate the cached objects.
        matches = [
            replace(m, matched_identifiers=list(m.matched_identifiers),
                    missing_identifiers=list(m.missing_identifiers))
            for m in cached_matches
        ]
        say(f"⚡ Identical screening within 24h — reusing cached matches for "
            f"'{subject.full_name}'…", 25)
    else:
        say("⛓️ Loading watchlist records across enabled sources…", 10)
        ent_rows, names = db.load_candidates(None if tiers else modules, tiers=tiers)
        # A malformed row from any one list must never halt the whole screening — skip it and report the degraded source.
        # A field that merely fails to *decrypt* (stale key, not a bad row) never drops its
        # candidate — see _decrypt_or_missing — so it's tallied separately in pii_failures and
        # never reported as an "unavailable source" (the feed is fine; only the identifier is).
        candidates = []
        degraded_sources: dict[str, int] = {}
        pii_failures: dict[str, int] = {}
        for r in ent_rows:
            try:
                candidates.append(_candidate_from_row(r, names, pii_failures))
            except Exception:  # noqa: BLE001
                src = r["source"] if "source" in r.keys() else "unknown source"
                degraded_sources[src] = degraded_sources.get(src, 0) + 1
        if degraded_sources:
            say("⚠️ Skipped unreadable records from: " + ", ".join(sorted(degraded_sources)), 12)
        if pii_failures:
            log.warning(
                "Stale-key PII fields (missing identifier, candidate still matched) in: %s",
                ", ".join(f"{src} ({n})" for src, n in sorted(pii_failures.items())),
            )
        degraded_names = set(degraded_sources)

        # Tier 3 (terrorism) also draws in sanctions records under a terrorism program.
        if terror_only:
            candidates = [
                c for c in candidates
                if c.source_list_tier == 3 or is_terrorism(c.source, c.program)
            ]
        cand_by_id = {c.entity_id: c for c in candidates}

        say(f"🕵️ Matching '{subject.full_name}' against {len(candidates):,} records…", 25)
        matches = screen(subject, candidates, threshold=th)
        cand_meta = {m.entity_id: _cand_snapshot(cand_by_id.get(m.entity_id)) for m in matches}
        cache.screen_matches_set(cache_key, (
            [replace(m, matched_identifiers=list(m.matched_identifiers),
                     missing_identifiers=list(m.missing_identifiers)) for m in matches],
            cand_meta,
            degraded_names,
        ))

    # Feed health is always queried live (never served from the match cache) so a stale-but-serving source shows as "currently unavailable".
    try:
        unavailable_sources = sorted(
            {row["source"] for row in db.sync_status_by_source() if row["status"] == "error"}
            | degraded_names
        )
    except Exception:  # noqa: BLE001
        unavailable_sources = sorted(degraded_names)

    # "Good Guy" whitelist suppression: drop matches an analyst has permanently cleared, so they never re-alert.
    wl = db.whitelist_for_subject(wl_subject_key(company_id, subject.full_name, subject.date_of_birth))
    suppressed = 0
    if wl["all"] or wl["entities"]:
        kept = []
        for m in matches:
            if wl["all"] or m.entity_id in wl["entities"]:
                suppressed += 1
            else:
                kept.append(m)
        matches = kept

    assessment = assess(
        matches,
        category_weights=settings["category_weights"],
        level_thresholds=settings["level_thresholds"],
    )

    case_id = db.next_case_id() if persist else "PREVIEW"

    say(f"⚖️ Scoring risk — {len(assessment.matches)} hit(s), level {assessment.level}", 45)

    match_payloads = []
    # Narrative generation (one local-LLM call per hit) is the slow part, so its progress is what the analyst actually waits on.
    total_m = len(assessment.matches) or 1
    for n, m in enumerate(assessment.matches, start=1):
        narrative = None
        if with_narratives:
            stage = f"✍️ Drafting dossier {n} / {len(assessment.matches)} — {m.matched_name}"
            pct = 45 + int(50 * n / total_m)
            # partial="" resets the UI's live-draft pane for this dossier.
            say(stage, pct, partial="")

            # Only wired up when someone is listening (report is not None); throttled below so the task store isn't hammered every token.
            on_token = None
            if report is not None:
                last_push = [0.0]
                def on_token(text: str, _stage=stage, _pct=pct, _last=last_push) -> None:
                    now = time.monotonic()
                    if now - _last[0] >= 0.15:
                        _last[0] = now
                        say(_stage, _pct, partial=text)

            # One failed dossier must not abort the remaining matches — the hit still surfaces, just without its narrative.
            try:
                narrative = compliance_narrative(
                    subject.full_name,
                    {
                        "matched_name": m.matched_name, "source": m.source, "category": m.category,
                        "program": m.program, "score": m.score,
                        "matched_identifiers": m.matched_identifiers,
                        "missing_identifiers": m.missing_identifiers,
                    },
                    assessment.level, assessment.score,
                    on_token=on_token,
                )
                # The throttle may have swallowed the tail — push the final text.
                say(stage, pct, partial=narrative or "")
            except Exception:  # noqa: BLE001
                say(f"⚠️ Dossier {n} unavailable ({m.source}) — continuing…",
                    45 + int(50 * n / total_m), partial="")
        match_payloads.append({
            "screening_id": case_id,
            "entity_id": m.entity_id,
            "matched_name": m.matched_name,
            "category": m.category,
            "source": m.source,
            "program": m.program,
            "listing_ref": m.listing_ref,
            "score": m.score,
            "matched_identifiers": json.dumps(m.matched_identifiers),
            "missing_identifiers": json.dumps(m.missing_identifiers),
            "source_list_tier": m.source_list_tier,
            "source_list_code": m.source_list_code,
            "narrative": narrative,
        })

    # Each source match stays a distinct row (never blended); grouped by matched name so the UI can show every list a name appears on.
    match_groups = _build_lineage(assessment.matches)

    status = _status_for(assessment.level, len(assessment.matches))

    stored_subject = {
        "full_name": subject.full_name,
        "entity": subject.entity,
        "date_of_birth": encrypt_field(subject.date_of_birth),
        "nationality": subject.nationality,
        "country_residence": subject.country_residence,
        "passport_no": encrypt_field(subject.passport_no),
        "national_id": encrypt_field(subject.national_id),
        "aliases": subject.aliases,
    }

    result = {
        "case_id": case_id,
        "client_case_id": client_case_id,
        "inquiry_ref": inquiry_ref,
        "subject_name": subject.full_name,
        "subject_type": "entity" if subject.entity else "individual",
        "match_mode": match_mode or ("exact" if th >= 0.95 else "fuzzy"),
        "threshold": th,
        "modules": modules,
        "risk_level": assessment.level,
        "risk_score": assessment.score,
        "top_match_percent": round(max((m.score for m in assessment.matches), default=0.0) * 100, 1),
        "escalate": assessment.escalate,
        "recommendation": assessment.recommendation,
        "rationale": assessment.rationale,
        "hit_count": len(assessment.matches),
        "suppressed": suppressed,
        "unavailable_sources": unavailable_sources,
        "match_groups": match_groups,
        "status": status,
        "matches": [
            {
                "entity_id": m.entity_id, "matched_name": m.matched_name,
                "category": m.category, "source": m.source, "program": m.program,
                "listing_ref": m.listing_ref, "score": m.score,
                "match_percent": round(m.score * 100, 1),
                "matched_identifiers": m.matched_identifiers,
                "missing_identifiers": m.missing_identifiers,
                "source_list_tier": m.source_list_tier,
                "source_list_code": m.source_list_code,
                "tier_label": TIERS.get(m.source_list_tier or 0, ""),
                "narrative": mp["narrative"],
                **_match_metadata(cand_meta.get(m.entity_id), m.source, m.listing_ref),
            }
            for m, mp in zip(assessment.matches, match_payloads)
        ],
    }

    if persist:
        screening_row = {
            "id": case_id,
            "company_id": company_id,
            "client_case_id": client_case_id,
            "inquiry_ref": inquiry_ref,
            "batch_id": batch_id,
            "subject_type": "entity" if subject.entity else "individual",
            "subject_name": subject.full_name,
            "subject_data": json.dumps(stored_subject),
            "threshold": th,
            "modules": json.dumps(modules),
            "risk_level": assessment.level,
            "risk_score": assessment.score,
            "hit_count": len(assessment.matches),
            "escalate": 1 if assessment.escalate else 0,
            "status": status,
            "owner": owner,
        }
        db.insert_screening(screening_row, match_payloads)
        db.append_audit(
            action="SCREEN_PERFORMED",
            actor=owner,
            resource_type="screening",
            resource_id=case_id,
            payload={
                "subject_name": subject.full_name,
                "threshold": th,
                "modules": modules,
                "risk_level": assessment.level,
                "risk_score": assessment.score,
                "hit_count": len(assessment.matches),
                "escalate": assessment.escalate,
            },
        )
    return result


def _build_lineage(matches) -> list[dict]:
    """Group matches by matched name so a single identity shows every source it appears on, without merging the underlying records."""
    groups: dict[str, dict] = {}
    for m in matches:
        key = normalise(m.matched_name)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "name": m.matched_name,
                "best_score": 0.0,
                "match_percent": 0.0,
                "sources": [],
                "categories": [],
                "entity_ids": [],
                "programs": [],
            }
        if m.source not in g["sources"]:
            g["sources"].append(m.source)
        if m.category not in g["categories"]:
            g["categories"].append(m.category)
        if m.program and m.program not in g["programs"]:
            g["programs"].append(m.program)
        g["entity_ids"].append(m.entity_id)
        if m.score > g["best_score"]:
            g["best_score"] = m.score
            g["match_percent"] = round(m.score * 100, 1)
            g["name"] = m.matched_name
    # Strongest identity first; multi-source hits are the most material.
    return sorted(groups.values(), key=lambda g: (len(g["sources"]), g["best_score"]), reverse=True)


def _match_metadata(snapshot: dict | None, source: str | None, listing_ref: str | None) -> dict:
    """Watchlist-record metadata surfaced next to a match for transparency."""
    snapshot = snapshot or {}
    return {
        "cand_date_of_birth": snapshot.get("date_of_birth"),
        "cand_nationality": snapshot.get("nationality"),
        "cand_passport_no": snapshot.get("passport_no"),
        "cand_national_id": snapshot.get("national_id"),
        "source_url": source_url(source, listing_ref),
    }


def _status_for(level: str, hits: int) -> str:
    # No matches => Clear. Never auto-escalated; escalation is a deliberate analyst action.
    if hits == 0:
        return "Clear"
    if normalize_level(level) == "HIGH":
        return "Hit"
    return "To Be Reviewed"


def rescreen_monitoring(mon: dict) -> dict:
    """Re-run a monitored subject and advance the schedule."""
    from .ingestion.scheduler import next_run_time

    data = json.loads(mon["subject_data"])
    subject = Subject(
        full_name=data["full_name"],
        entity=data.get("entity", False),
        date_of_birth=decrypt_field(data.get("date_of_birth")),
        nationality=data.get("nationality"),
        country_residence=data.get("country_residence"),
        passport_no=decrypt_field(data.get("passport_no")),
        national_id=decrypt_field(data.get("national_id")),
        aliases=data.get("aliases", []),
    )
    settings = db.get_settings("default")
    result = run_screening(
        subject=subject, threshold=mon["threshold"], modules=settings["enabled_modules"],
        owner=mon["owner"], company_id=mon["company_id"], persist=True, with_narratives=True,
    )
    with db.cursor() as conn:
        conn.execute(
            "UPDATE monitoring SET last_run_at=datetime('now'), next_run_at=? WHERE id=?",
            (next_run_time(mon["frequency"]), mon["id"]),
        )
    db.append_audit(
        action="MONITOR_RESCREEN", actor=mon["owner"], resource_type="monitoring",
        resource_id=mon["id"],
        payload={"case_id": result["case_id"], "risk_level": result["risk_level"]},
    )
    return result
