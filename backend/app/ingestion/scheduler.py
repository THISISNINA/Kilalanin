"""
Background scheduler for hourly sanctions refresh and ongoing re-screening.

Uses a plain asyncio loop (no APScheduler dependency). Started from the FastAPI
lifespan when KILALA_LIVE_INGESTION=1. In production you would instead run this
as a separate worker / cron job (see README) so the API tier stays stateless.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from .. import config, db
from . import sanctions

log = logging.getLogger("kilalanin.scheduler")

_FREQ = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1), "monthly": timedelta(days=30)}


async def _sanctions_loop() -> None:
    interval = config.INGESTION_INTERVAL_MINUTES * 60
    while True:
        log.info("Running scheduled sanctions ingestion")
        try:
            results = await asyncio.to_thread(sanctions.ingest_all)
        except Exception:  # noqa: BLE001
            # ingest_all is per-source fail-safe; this only guards true surprises
            # (e.g. DB unavailable) so one bad cycle never kills the daily loop.
            log.exception("Sanctions ingestion cycle failed")
        else:
            ok = [r["source"] for r in results if r["status"] == "ok"]
            bad = [r["source"] for r in results if r["status"] not in ("ok", "partial")]
            log.info("Ingestion cycle done: %d ok, %d failed/skipped%s",
                     len(ok), len(bad), f" ({', '.join(bad)})" if bad else "")
        await asyncio.sleep(interval)


async def _monitoring_loop() -> None:
    """Advance due monitoring schedules. Re-screening reuses the same engine as
    POST /v1/screen; here we only advance the schedule window and log the run."""
    from ..services import rescreen_monitoring  # local import avoids cycle

    while True:
        now = datetime.now(timezone.utc)
        for mon in db.list_monitoring():
            if not mon["active"]:
                continue
            try:
                due = datetime.fromisoformat(mon["next_run_at"])
            except ValueError:
                continue
            if due <= now:
                try:
                    rescreen_monitoring(mon)
                except Exception:  # noqa: BLE001
                    log.exception("Re-screen failed for %s", mon["id"])
        await asyncio.sleep(300)  # check every 5 minutes


def next_run_time(frequency: str, base: datetime | None = None) -> str:
    base = base or datetime.now(timezone.utc)
    return (base + _FREQ.get(frequency, _FREQ["weekly"])).isoformat()


async def start(app) -> None:  # noqa: ANN001
    app.state.tasks = [
        asyncio.create_task(_sanctions_loop()),
        asyncio.create_task(_monitoring_loop()),
    ]


async def stop(app) -> None:  # noqa: ANN001
    for t in getattr(app.state, "tasks", []):
        t.cancel()
