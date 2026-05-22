from __future__ import annotations

import hashlib
import secrets
from base64 import urlsafe_b64encode
from urllib.parse import parse_qs, urlparse

import httpx
from starlette.applications import Starlette
from starlette.testclient import TestClient

from strava_mcp.oauth import metadata_routes, oauth_routes
from strava_mcp.strava import StravaClient


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _strava_mock_transport(athlete_id: int):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "AT",
                "refresh_token": "RT",
                "expires_at": 9999999999,
                "athlete": {"id": athlete_id, "firstname": "Alex"},
            },
        )

    return httpx.MockTransport(handler)


def _build_test_app(settings, storage, athlete_id):
    strava = StravaClient(
        storage=storage,
        client_id="test",
        client_secret="test",
        athlete_id=settings.owner_athlete_id,
        http=httpx.AsyncClient(transport=_strava_mock_transport(athlete_id)),
    )
    routes = [*metadata_routes(settings), *oauth_routes(settings, storage, strava)]
    return Starlette(routes=routes)


def test_metadata_endpoints(settings, storage):
    app = _build_test_app(settings, storage, settings.owner_athlete_id)
    with TestClient(app) as c:
        r = c.get("/.well-known/oauth-authorization-server")
        assert r.status_code == 200
        meta = r.json()
        assert meta["authorization_endpoint"].endswith("/authorize")
        assert meta["token_endpoint"].endswith("/token")
        assert "S256" in meta["code_challenge_methods_supported"]


def test_register_returns_client_id(settings, storage):
    app = _build_test_app(settings, storage, settings.owner_athlete_id)
    with TestClient(app) as c:
        r = c.post("/register", json={"client_name": "Claude", "redirect_uris": ["https://claude.ai/cb"]})
        assert r.status_code == 201
        data = r.json()
        assert data["client_id"].startswith("client_")
        assert data["redirect_uris"] == ["https://claude.ai/cb"]


def test_full_authorize_callback_token_flow_owner_allowed(settings, storage):
    app = _build_test_app(settings, storage, settings.owner_athlete_id)
    verifier, challenge = _pkce_pair()
    with TestClient(app) as c:
        reg = c.post("/register", json={"client_name": "Claude", "redirect_uris": ["https://claude.ai/cb"]}).json()
        client_id = reg["client_id"]
        # /authorize: should 302 to Strava with a state we can capture.
        r = c.get(
            "/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": "https://claude.ai/cb",
                "response_type": "code",
                "state": "client-state-abc",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp",
            },
            follow_redirects=False,
        )
        assert r.status_code == 302
        strava_url = urlparse(r.headers["location"])
        assert strava_url.netloc == "www.strava.com"
        state = parse_qs(strava_url.query)["state"][0]

        # Simulate Strava redirecting back to us:
        cb = c.get("/strava/callback", params={"code": "strava-code", "state": state}, follow_redirects=False)
        assert cb.status_code == 302
        cb_url = urlparse(cb.headers["location"])
        assert cb_url.netloc == "claude.ai"
        cb_params = parse_qs(cb_url.query)
        assert cb_params["state"] == ["client-state-abc"]
        our_code = cb_params["code"][0]

        # /token: exchange + PKCE verify.
        tok = c.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": our_code,
                "client_id": client_id,
                "redirect_uri": "https://claude.ai/cb",
                "code_verifier": verifier,
            },
        )
        assert tok.status_code == 200
        body = tok.json()
        assert body["token_type"] == "Bearer"
        assert body["access_token"].startswith("mcp_at_")
        mcp = storage.lookup_mcp_token(body["access_token"])
        assert mcp and mcp.athlete_id == settings.owner_athlete_id


def test_callback_rejects_non_owner(settings, storage):
    # Build app where Strava returns a different athlete id.
    app = _build_test_app(settings, storage, athlete_id=99999)
    with TestClient(app) as c:
        reg = c.post("/register", json={"redirect_uris": ["https://claude.ai/cb"]}).json()
        r = c.get(
            "/authorize",
            params={"client_id": reg["client_id"], "redirect_uri": "https://claude.ai/cb", "response_type": "code"},
            follow_redirects=False,
        )
        state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        cb = c.get("/strava/callback", params={"code": "x", "state": state}, follow_redirects=False)
        assert cb.status_code == 403


def test_token_invalid_pkce_rejected(settings, storage):
    app = _build_test_app(settings, storage, settings.owner_athlete_id)
    _, challenge = _pkce_pair()
    with TestClient(app) as c:
        reg = c.post("/register", json={"redirect_uris": ["https://claude.ai/cb"]}).json()
        r = c.get(
            "/authorize",
            params={
                "client_id": reg["client_id"],
                "redirect_uri": "https://claude.ai/cb",
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        cb = c.get("/strava/callback", params={"code": "x", "state": state}, follow_redirects=False)
        code = parse_qs(urlparse(cb.headers["location"]).query)["code"][0]
        bad = c.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": reg["client_id"],
                "redirect_uri": "https://claude.ai/cb",
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad.status_code == 400
