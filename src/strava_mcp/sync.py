from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from .storage import Storage
from .strava import StravaClient

log = logging.getLogger(__name__)


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


async def backfill_or_incremental(
    storage: Storage, strava: StravaClient, athlete_id: int, backfill_months: int = 12
) -> dict:
    """Sync activity summaries from Strava.

    - First run (no sync_state): backfill `backfill_months` months.
    - Subsequent runs: incremental from `last_activity_start_epoch` forward.

    Returns a summary dict with counts.
    """
    state = storage.get_sync_state(athlete_id)
    now = int(time.time())
    if state is None or not state.get("backfilled"):
        after = int((datetime.now(timezone.utc) - timedelta(days=backfill_months * 30)).timestamp())
        backfilling = True
    else:
        after = state["last_activity_start_epoch"] or 0
        backfilling = False

    new_count = 0
    latest_start_epoch = state["last_activity_start_epoch"] if state else None
    page = 1
    while True:
        batch = await strava.list_activities_page(after=after, page=page, per_page=100)
        if not batch:
            break
        for act in batch:
            storage.upsert_activity_summary(athlete_id, act)
            new_count += 1
            try:
                start_epoch = _epoch(act["start_date"])
                if latest_start_epoch is None or start_epoch > latest_start_epoch:
                    latest_start_epoch = start_epoch
            except (KeyError, ValueError):
                continue
        if len(batch) < 100:
            break
        page += 1

    storage.update_sync_state(
        athlete_id=athlete_id,
        last_sync_at=now,
        last_activity_start_epoch=latest_start_epoch,
        backfilled=True,
    )
    return {
        "synced_activities": new_count,
        "mode": "backfill" if backfilling else "incremental",
        "last_activity_start_epoch": latest_start_epoch,
    }


async def ensure_streams(storage: Storage, strava: StravaClient, activity_id: int) -> dict:
    """Fetch streams lazily on first access. Cached forever once stored."""
    cached = storage.get_streams(activity_id)
    if cached is not None:
        return cached
    streams = await strava.get_streams(activity_id)
    storage.upsert_streams(activity_id, streams)
    return streams


async def ensure_activity_detail(storage: Storage, strava: StravaClient, activity_id: int) -> dict:
    cached = storage.get_activity_detail(activity_id)
    if cached is not None:
        return cached
    detail = await strava.get_activity(activity_id)
    storage.upsert_activity_detail(activity_id, detail)
    return detail
