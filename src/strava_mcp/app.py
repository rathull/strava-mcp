from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from .config import Settings, get_settings
from .crypto import TokenCrypto
from .db import Database
from .oauth import metadata_routes, oauth_routes
from .storage import Storage
from .strava import StravaClient
from .tools import (
    DEFAULT_DISTANCES_M,
    tool_get_activity,
    tool_get_athlete_profile,
    tool_get_best_efforts,
    tool_get_training_block,
    tool_list_activities,
)

log = logging.getLogger(__name__)


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Gate /mcp behind our MCP bearer tokens.

    Returns 401 with WWW-Authenticate pointing at the resource metadata so
    MCP clients can discover where to authenticate (per the MCP auth spec).
    """

    def __init__(self, app, storage: Storage, settings: Settings) -> None:
        super().__init__(app)
        self._storage = storage
        self._settings = settings

    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith("/mcp"):
            return await call_next(request)
        auth = request.headers.get("authorization") or ""
        if not auth.lower().startswith("bearer "):
            return self._unauthorized()
        token = auth.split(" ", 1)[1].strip()
        mcp_token = self._storage.lookup_mcp_token(token)
        if not mcp_token:
            return self._unauthorized()
        if mcp_token.athlete_id != self._settings.owner_athlete_id:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return await call_next(request)

    def _unauthorized(self) -> Response:
        base = self._settings.public_base_url.rstrip("/")
        return JSONResponse(
            {"error": "unauthorized"},
            status_code=401,
            headers={
                "WWW-Authenticate": (
                    f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'
                )
            },
        )


def _register_tools(mcp: FastMCP, storage: Storage, strava: StravaClient, settings: Settings) -> None:
    athlete_id = settings.owner_athlete_id

    @mcp.tool(description="Athlete profile + best efforts (last 90d) + 4w/12w weekly mileage averages.")
    async def get_athlete_profile() -> dict:
        return await tool_get_athlete_profile(storage, strava, athlete_id)

    @mcp.tool(description="Per-week training block breakdown with TRIMP/CTL/ATL/TSB.")
    async def get_training_block(weeks: int = 8, activity_type: str = "Run") -> dict:
        return await tool_get_training_block(storage, strava, athlete_id, weeks=weeks, activity_type=activity_type)

    @mcp.tool(
        description=(
            "List activities with per-split data. "
            "granularity: 'mile' | 'km' | 'custom_<N>' (N = meters per split)."
        )
    )
    async def list_activities(
        weeks: int = 4, activity_type: str = "Run", granularity: str = "mile"
    ) -> dict:
        return await tool_list_activities(
            storage, strava, athlete_id, weeks=weeks, activity_type=activity_type, granularity=granularity
        )

    @mcp.tool(description="Full activity detail: splits at given granularity, laps, HR zones, drift, decoupling, parsed workout.")
    async def get_activity(id: int, granularity: str = "mile") -> dict:
        return await tool_get_activity(storage, strava, athlete_id, id=id, granularity=granularity)

    @mcp.tool(description="Best efforts for given distances within window_days.")
    async def get_best_efforts(window_days: int = 90, distances: list[int] | None = None) -> dict:
        return await tool_get_best_efforts(
            storage, strava, athlete_id, window_days=window_days, distances=distances or DEFAULT_DISTANCES_M
        )


def build_app(settings: Settings | None = None) -> Starlette:
    settings = settings or get_settings()
    db = Database(settings.db_path)
    crypto = TokenCrypto(settings.token_encryption_key)
    storage = Storage(db, crypto)
    strava = StravaClient(
        storage=storage,
        client_id=settings.strava_client_id,
        client_secret=settings.strava_client_secret,
        athlete_id=settings.owner_athlete_id,
    )

    mcp = FastMCP("strava-mcp", stateless_http=True)
    _register_tools(mcp, storage, strava, settings)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await strava.aclose()
            db.close()

    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True})

    routes = [
        *metadata_routes(settings),
        *oauth_routes(settings, storage, strava),
        Route("/healthz", healthz, methods=["GET"]),
        Mount("/mcp", app=mcp.streamable_http_app()),
    ]
    return Starlette(
        routes=routes,
        middleware=[Middleware(BearerAuthMiddleware, storage=storage, settings=settings)],
        lifespan=lifespan,
    )


app = None  # populated by main.py at runtime so tests can import build_app without env
