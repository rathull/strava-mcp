from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from strava_mcp.storage import OAuthTokens
from strava_mcp.strava import StravaClient
from strava_mcp.tools import (
    tool_get_activity,
    tool_get_athlete_profile,
    tool_get_best_efforts,
    tool_get_training_block,
    tool_list_activities,
)


def _iso(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


def _seed_strava_tokens(storage, athlete_id=12345):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=athlete_id, access_token="AT", refresh_token="RT", expires_at=int(time.time()) + 3600, scope="x")
    )


@pytest.fixture
def athlete_id() -> int:
    return 12345


def _make_client(storage, athlete_id, handler):
    return StravaClient(
        storage,
        "cid",
        "csec",
        athlete_id,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_get_athlete_profile_assembles_fields(storage, athlete_id):
    _seed_strava_tokens(storage, athlete_id)
    storage.upsert_activity_summary(
        athlete_id,
        {
            "id": 1, "type": "Run",
            "start_date": _iso(14), "start_date_local": _iso(14),
            "distance": 10000, "moving_time": 3000,
        },
    )

    activities_pages: list[list[dict]] = [[]]

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/v3/athlete":
            return httpx.Response(200, json={"id": athlete_id, "firstname": "Alex", "lastname": "M", "sex": "M", "weight": 70, "measurement_preference": "meters"})
        if path == "/api/v3/athlete/zones":
            return httpx.Response(200, json={"heart_rate": {"zones": [{"min": 0, "max": 120}, {"min": 121, "max": 150}, {"min": 151, "max": 170}, {"min": 171, "max": 185}, {"min": 186, "max": -1}]}})
        if path == "/api/v3/athlete/activities":
            return httpx.Response(200, json=activities_pages.pop(0) if activities_pages else [])
        return httpx.Response(404)

    client = _make_client(storage, athlete_id, handler)
    profile = await tool_get_athlete_profile(storage, client, athlete_id)
    assert profile["athlete_id"] == athlete_id
    assert profile["hr_zones"] and profile["hr_zones"][-1]["max"] is None
    assert "weekly_mileage_km_avg_4w" in profile
    await client.aclose()


async def test_get_training_block_buckets_weeks(storage, athlete_id):
    _seed_strava_tokens(storage, athlete_id)
    storage.upsert_athlete(athlete_id, {"firstname": "A", "sex": "M", "_hr_zones": [{"name": "Z1", "min": 0, "max": 130}, {"name": "Z2", "min": 131, "max": 150}, {"name": "Z3", "min": 151, "max": 165}]})
    for i in range(8):
        storage.upsert_activity_summary(
            athlete_id,
            {
                "id": 100 + i, "type": "Run", "name": "Run",
                "start_date": _iso(i * 7 + 1), "start_date_local": _iso(i * 7 + 1),
                "distance": 10000, "moving_time": 3000, "total_elevation_gain": 50,
                "average_heartrate": 150,
            },
        )

    def handler(req):
        return httpx.Response(200, json=[])

    client = _make_client(storage, athlete_id, handler)
    block = await tool_get_training_block(storage, client, athlete_id, weeks=8)
    assert len(block["weeks"]) == 8
    assert any(w["mileage_km"] > 0 for w in block["weeks"])
    assert block["hr_model"]["sex"] == "M"
    await client.aclose()


async def test_list_activities_with_native_mile_splits(storage, athlete_id):
    _seed_strava_tokens(storage, athlete_id)
    storage.upsert_activity_summary(
        athlete_id,
        {
            "id": 200, "type": "Run", "name": "Tempo",
            "start_date": _iso(2), "start_date_local": _iso(2),
            "distance": 8000, "moving_time": 2400, "total_elevation_gain": 30,
        },
    )
    storage.upsert_activity_detail(
        200,
        {
            "id": 200,
            "description": "felt good",
            "splits_standard": [
                {"distance": 1609.344, "moving_time": 360},
                {"distance": 1609.344, "moving_time": 365},
            ],
            "splits_metric": [],
            "laps": [],
            "best_efforts": [],
        },
    )

    def handler(req):
        return httpx.Response(200, json=[])

    client = _make_client(storage, athlete_id, handler)
    out = await tool_list_activities(storage, client, athlete_id, weeks=4, granularity="mile")
    assert out["count"] == 1
    assert len(out["activities"][0]["splits"]) == 2
    assert out["activities"][0]["description"] == "felt good"
    await client.aclose()


async def test_get_activity_parses_workout_and_zones(storage, athlete_id):
    _seed_strava_tokens(storage, athlete_id)
    storage.upsert_activity_summary(
        athlete_id,
        {
            "id": 300, "type": "Run", "name": "6x800 @ 5k pace",
            "start_date": _iso(3), "start_date_local": _iso(3),
            "distance": 12000, "moving_time": 3600, "total_elevation_gain": 30,
            "average_heartrate": 165, "max_heartrate": 185,
        },
    )
    storage.upsert_athlete(athlete_id, {
        "_hr_zones": [
            {"name": "Z1", "min": 0, "max": 130},
            {"name": "Z2", "min": 131, "max": 150},
            {"name": "Z3", "min": 151, "max": 170},
            {"name": "Z4", "min": 171, "max": 180},
            {"name": "Z5", "min": 181, "max": None},
        ]
    })
    storage.upsert_activity_detail(
        300,
        {
            "id": 300,
            "description": "Felt strong",
            "splits_standard": [{"distance": 1609.344, "moving_time": 360}],
            "laps": [
                {"lap_index": 1, "distance": 800, "moving_time": 180, "average_heartrate": 175, "start_index": 0},
                {"lap_index": 2, "distance": 200, "moving_time": 90, "start_index": 100},
                {"lap_index": 3, "distance": 800, "moving_time": 182, "average_heartrate": 176, "start_index": 200},
                {"lap_index": 4, "distance": 800, "moving_time": 181, "average_heartrate": 178, "start_index": 300},
                {"lap_index": 5, "distance": 800, "moving_time": 179, "average_heartrate": 177, "start_index": 400},
                {"lap_index": 6, "distance": 800, "moving_time": 184, "average_heartrate": 179, "start_index": 500},
                {"lap_index": 7, "distance": 800, "moving_time": 185, "average_heartrate": 180, "start_index": 600},
            ],
            "best_efforts": [],
        },
    )
    # Mock streams.
    storage.upsert_streams(300, {
        "time": {"data": list(range(0, 3601))},
        "distance": {"data": [i * 3.33 for i in range(3601)]},
        "heartrate": {"data": [165] * 3601},
        "velocity_smooth": {"data": [3.33] * 3601},
        "altitude": {"data": [10.0] * 3601},
    })

    def handler(req):
        return httpx.Response(200, json=[])

    client = _make_client(storage, athlete_id, handler)
    out = await tool_get_activity(storage, client, athlete_id, id=300, granularity="mile")
    assert out["parsed_workout"]["reps"] == 6
    assert out["parsed_workout"]["rep_distance_m"] == 800
    assert len(out["intervals"]) == 6
    assert out["time_in_hr_zones_s"]  # populated
    await client.aclose()


async def test_get_best_efforts_uses_strava_table(storage, athlete_id):
    _seed_strava_tokens(storage, athlete_id)
    storage.upsert_activity_summary(
        athlete_id,
        {
            "id": 400, "type": "Run", "name": "Race",
            "start_date": _iso(5), "start_date_local": _iso(5),
            "distance": 5000, "moving_time": 1100,
        },
    )
    storage.upsert_activity_detail(
        400,
        {
            "id": 400,
            "best_efforts": [
                {"name": "5k", "distance": 5000, "moving_time": 1100, "elapsed_time": 1100, "start_date": _iso(5)},
            ],
            "start_date": _iso(5),
        },
    )

    def handler(req):
        return httpx.Response(200, json=[])

    client = _make_client(storage, athlete_id, handler)
    out = await tool_get_best_efforts(storage, client, athlete_id, window_days=90, distances=[5000])
    assert out["best_efforts"]["5000"]["activity_id"] == 400
    assert out["best_efforts"]["5000"]["source"] == "strava_best_efforts"
    await client.aclose()
