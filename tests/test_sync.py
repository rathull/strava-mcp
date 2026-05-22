from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from strava_mcp.storage import OAuthTokens
from strava_mcp.strava import StravaClient
from strava_mcp.sync import backfill_or_incremental, ensure_streams


def _now() -> int:
    return int(time.time())


def _iso(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


async def test_backfill_then_incremental(storage):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=1, access_token="AT", refresh_token="RT", expires_at=_now() + 3600, scope="x")
    )

    pages: list[list[dict]] = [
        [
            {"id": 1, "start_date": _iso(20), "type": "Run", "distance": 5000, "moving_time": 1500, "start_date_local": _iso(20)},
            {"id": 2, "start_date": _iso(10), "type": "Run", "distance": 8000, "moving_time": 2400, "start_date_local": _iso(10)},
        ],
        [],
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/v3/athlete/activities"
        page = int(req.url.params.get("page", "1"))
        return httpx.Response(200, json=pages[page - 1] if page - 1 < len(pages) else [])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = StravaClient(storage, "cid", "csec", 1, http=http)
    summary = await backfill_or_incremental(storage, client, athlete_id=1, backfill_months=12)
    assert summary["synced_activities"] == 2
    assert summary["mode"] == "backfill"

    # Add a new activity for incremental run.
    new_act = {"id": 3, "start_date": _iso(1), "type": "Run", "distance": 4000, "moving_time": 1200, "start_date_local": _iso(1)}
    incremental_pages = [[new_act], []]

    def handler2(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params.get("page", "1"))
        return httpx.Response(200, json=incremental_pages[page - 1] if page - 1 < len(incremental_pages) else [])

    http2 = httpx.AsyncClient(transport=httpx.MockTransport(handler2))
    client2 = StravaClient(storage, "cid", "csec", 1, http=http2)
    summary2 = await backfill_or_incremental(storage, client2, athlete_id=1, backfill_months=12)
    assert summary2["mode"] == "incremental"
    assert summary2["synced_activities"] == 1


async def test_ensure_streams_caches(storage):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=1, access_token="AT", refresh_token="RT", expires_at=_now() + 3600, scope="x")
    )
    storage.upsert_activity_summary(
        athlete_id=1,
        summary={"id": 100, "type": "Run", "start_date": _iso(2), "start_date_local": _iso(2)},
    )
    calls = {"streams": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v3/activities/100/streams":
            calls["streams"] += 1
            return httpx.Response(
                200, json={"distance": {"data": [0, 5, 10]}, "time": {"data": [0, 1, 2]}}
            )
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = StravaClient(storage, "cid", "csec", 1, http=http)
    a = await ensure_streams(storage, client, 100)
    b = await ensure_streams(storage, client, 100)
    assert calls["streams"] == 1  # cached on second call
    assert a == b
