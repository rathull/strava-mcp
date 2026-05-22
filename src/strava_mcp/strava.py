from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .storage import OAuthTokens, Storage

STRAVA_API = "https://www.strava.com/api/v3"
STRAVA_OAUTH_TOKEN = "https://www.strava.com/oauth/token"
STRAVA_OAUTH_AUTHORIZE = "https://www.strava.com/oauth/authorize"


class StravaRateLimitError(RuntimeError):
    pass


class StravaAuthError(RuntimeError):
    pass


@dataclass
class RateLimit:
    """Strava returns two limits in headers — 15-min and daily.

    We track usage timestamps ourselves so we can pre-emptively back off
    instead of relying purely on 429s.
    """
    short_limit: int = 100
    daily_limit: int = 1000
    short_window: int = 15 * 60
    daily_window: int = 24 * 60 * 60

    def __post_init__(self) -> None:
        self._timestamps: list[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.time()
            self._timestamps = [t for t in self._timestamps if now - t < self.daily_window]
            short_count = sum(1 for t in self._timestamps if now - t < self.short_window)
            if short_count >= self.short_limit:
                oldest = min(t for t in self._timestamps if now - t < self.short_window)
                wait = self.short_window - (now - oldest) + 0.5
                await asyncio.sleep(max(0, wait))
                return await self.acquire()
            if len(self._timestamps) >= self.daily_limit:
                raise StravaRateLimitError("Daily Strava rate limit exhausted")
            self._timestamps.append(now)

    def note_response_headers(self, headers: httpx.Headers) -> None:
        """Pull canonical usage from response headers if present."""
        usage = headers.get("x-ratelimit-usage")
        limit = headers.get("x-ratelimit-limit")
        if usage and limit:
            try:
                short_used, daily_used = (int(x) for x in usage.split(","))
                short_max, daily_max = (int(x) for x in limit.split(","))
            except ValueError:
                return
            self.short_limit = short_max
            self.daily_limit = daily_max
            # Conservative sync: backfill timestamps if upstream reports higher usage.
            now = time.time()
            self._timestamps = [t for t in self._timestamps if now - t < self.daily_window]
            if short_used > sum(1 for t in self._timestamps if now - t < self.short_window):
                deficit = short_used - sum(1 for t in self._timestamps if now - t < self.short_window)
                self._timestamps.extend([now] * deficit)


class StravaClient:
    """Strava API client. Handles refresh-token rotation transparently."""

    def __init__(
        self,
        storage: Storage,
        client_id: str,
        client_secret: str,
        athlete_id: int,
        http: httpx.AsyncClient | None = None,
        rate_limit: RateLimit | None = None,
    ) -> None:
        self._storage = storage
        self._client_id = client_id
        self._client_secret = client_secret
        self._athlete_id = athlete_id
        self._http = http or httpx.AsyncClient(timeout=30.0)
        self._rate_limit = rate_limit or RateLimit()
        self._token_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def exchange_code(self, code: str) -> tuple[OAuthTokens, dict[str, Any]]:
        """Exchange initial auth code for tokens. Returns (tokens, athlete summary)."""
        resp = await self._http.post(
            STRAVA_OAUTH_TOKEN,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code != 200:
            raise StravaAuthError(f"Strava token exchange failed: {resp.status_code} {resp.text}")
        payload = resp.json()
        athlete = payload.get("athlete") or {}
        tokens = OAuthTokens(
            athlete_id=athlete["id"],
            access_token=payload["access_token"],
            refresh_token=payload["refresh_token"],
            expires_at=payload["expires_at"],
            scope=payload.get("scope", ""),
        )
        return tokens, athlete

    async def _refresh(self, current: OAuthTokens) -> OAuthTokens:
        resp = await self._http.post(
            STRAVA_OAUTH_TOKEN,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": current.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code != 200:
            raise StravaAuthError(f"Strava refresh failed: {resp.status_code} {resp.text}")
        payload = resp.json()
        new = OAuthTokens(
            athlete_id=current.athlete_id,
            access_token=payload["access_token"],
            # Strava may rotate the refresh token; always trust the response.
            refresh_token=payload.get("refresh_token", current.refresh_token),
            expires_at=payload["expires_at"],
            scope=current.scope,
        )
        self._storage.upsert_strava_tokens(new)
        return new

    async def _access_token(self) -> str:
        async with self._token_lock:
            tokens = self._storage.get_strava_tokens(self._athlete_id)
            if not tokens:
                raise StravaAuthError("No Strava tokens stored for athlete")
            if tokens.expires_at - int(time.time()) < 60:
                tokens = await self._refresh(tokens)
            return tokens.access_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        retry_on_401: bool = True,
    ) -> Any:
        await self._rate_limit.acquire()
        token = await self._access_token()
        url = f"{STRAVA_API}{path}"
        resp = await self._http.request(
            method,
            url,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        self._rate_limit.note_response_headers(resp.headers)
        if resp.status_code == 401 and retry_on_401:
            # Force refresh, then one retry.
            async with self._token_lock:
                current = self._storage.get_strava_tokens(self._athlete_id)
                if current:
                    await self._refresh(current)
            return await self._request(method, path, params=params, retry_on_401=False)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("retry-after", "60"))
            raise StravaRateLimitError(f"Strava 429; retry after {retry_after}s")
        if resp.status_code >= 400:
            raise RuntimeError(f"Strava API error {resp.status_code} on {path}: {resp.text}")
        if not resp.content:
            return None
        return resp.json()

    # ---- Endpoints ----

    async def get_athlete(self) -> dict[str, Any]:
        return await self._request("GET", "/athlete")

    async def get_athlete_zones(self) -> dict[str, Any]:
        try:
            return await self._request("GET", "/athlete/zones")
        except RuntimeError:
            return {}

    async def list_activities_page(
        self, *, after: int | None = None, before: int | None = None, page: int = 1, per_page: int = 100
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if after is not None:
            params["after"] = after
        if before is not None:
            params["before"] = before
        return await self._request("GET", "/athlete/activities", params=params)

    async def get_activity(self, activity_id: int, include_all_efforts: bool = True) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/activities/{activity_id}",
            params={"include_all_efforts": "true" if include_all_efforts else "false"},
        )

    async def get_streams(
        self,
        activity_id: int,
        keys: list[str] | None = None,
    ) -> dict[str, Any]:
        keys = keys or [
            "time",
            "distance",
            "altitude",
            "velocity_smooth",
            "heartrate",
            "cadence",
            "grade_smooth",
        ]
        raw = await self._request(
            "GET",
            f"/activities/{activity_id}/streams",
            params={"keys": ",".join(keys), "key_by_type": "true"},
        )
        if not raw:
            return {}
        return raw
