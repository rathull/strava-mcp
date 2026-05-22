from __future__ import annotations

import time

import httpx
import pytest

from strava_mcp.storage import OAuthTokens
from strava_mcp.strava import RateLimit, StravaClient


def _mock_transport(handler):
    return httpx.MockTransport(handler)


@pytest.fixture
def athlete_id() -> int:
    return 12345


async def test_exchange_code_stores_tokens(storage):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "www.strava.com"
        assert req.url.path == "/oauth/token"
        return httpx.Response(
            200,
            json={
                "access_token": "AT",
                "refresh_token": "RT",
                "expires_at": int(time.time()) + 3600,
                "scope": "read,activity:read_all,profile:read_all",
                "athlete": {"id": 12345, "firstname": "Alex", "lastname": "M"},
            },
        )

    http = httpx.AsyncClient(transport=_mock_transport(handler))
    client = StravaClient(storage, "cid", "csec", 12345, http=http)
    tokens, athlete = await client.exchange_code("code123")
    storage.upsert_strava_tokens(tokens)
    assert athlete["id"] == 12345
    fetched = storage.get_strava_tokens(12345)
    assert fetched.access_token == "AT" and fetched.refresh_token == "RT"
    await client.aclose()


async def test_request_refreshes_on_expiring_token(storage, athlete_id):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=athlete_id, access_token="OLD", refresh_token="RT", expires_at=int(time.time()) - 1, scope="x")
    )

    calls = {"refresh": 0, "api": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/oauth/token":
            calls["refresh"] += 1
            return httpx.Response(
                200,
                json={
                    "access_token": "NEW",
                    "refresh_token": "RT2",
                    "expires_at": int(time.time()) + 3600,
                },
            )
        if req.url.path == "/api/v3/athlete":
            calls["api"] += 1
            assert req.headers["authorization"] == "Bearer NEW"
            return httpx.Response(200, json={"id": athlete_id, "firstname": "Alex"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=_mock_transport(handler))
    client = StravaClient(storage, "cid", "csec", athlete_id, http=http)
    result = await client.get_athlete()
    assert result["id"] == athlete_id
    assert calls == {"refresh": 1, "api": 1}
    # Rotated refresh token persisted.
    assert storage.get_strava_tokens(athlete_id).refresh_token == "RT2"
    await client.aclose()


async def test_401_triggers_refresh_and_retry(storage, athlete_id):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=athlete_id, access_token="AT", refresh_token="RT", expires_at=int(time.time()) + 3600, scope="x")
    )
    seq = {"api": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "AT2", "refresh_token": "RT2", "expires_at": int(time.time()) + 3600})
        seq["api"] += 1
        if seq["api"] == 1:
            return httpx.Response(401, json={"message": "Unauthorized"})
        return httpx.Response(200, json={"id": athlete_id})

    http = httpx.AsyncClient(transport=_mock_transport(handler))
    client = StravaClient(storage, "cid", "csec", athlete_id, http=http)
    await client.get_athlete()
    assert seq["api"] == 2
    assert storage.get_strava_tokens(athlete_id).access_token == "AT2"
    await client.aclose()


async def test_rate_limit_acquire_allows_under_limit():
    rl = RateLimit(short_limit=10, daily_limit=100, short_window=60, daily_window=3600)
    for _ in range(10):
        await rl.acquire()


async def test_rate_limit_syncs_to_response_headers():
    rl = RateLimit()
    headers = httpx.Headers({"x-ratelimit-usage": "50,200", "x-ratelimit-limit": "100,1000"})
    rl.note_response_headers(headers)
    assert rl.short_limit == 100 and rl.daily_limit == 1000
