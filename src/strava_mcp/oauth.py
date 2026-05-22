from __future__ import annotations

import secrets
import time
from typing import Any
from urllib.parse import urlencode

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from .config import Settings
from .crypto import issue_opaque_token
from .storage import (
    AuthorizationCode,
    OAuthClient,
    PendingAuthorization,
    Storage,
)
from .strava import STRAVA_OAUTH_AUTHORIZE, StravaClient

AUTH_CODE_TTL = 600
MCP_TOKEN_TTL = 60 * 60 * 24 * 30


def metadata_routes(settings: Settings) -> list[Route]:
    base = settings.public_base_url.rstrip("/")

    async def authorization_server(_: Request) -> JSONResponse:
        return JSONResponse(
            {
                "issuer": base,
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "scopes_supported": ["mcp"],
            }
        )

    async def protected_resource(_: Request) -> JSONResponse:
        return JSONResponse(
            {
                "resource": f"{base}/mcp",
                "authorization_servers": [base],
                "bearer_methods_supported": ["header"],
                "scopes_supported": ["mcp"],
            }
        )

    return [
        Route("/.well-known/oauth-authorization-server", authorization_server, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"]),
    ]


def oauth_routes(settings: Settings, storage: Storage, strava: StravaClient) -> list[Route]:
    """OAuth proxy endpoints.

    Flow:
      1. Claude.ai (or any MCP client) calls /register → gets a client_id.
      2. Claude.ai redirects user to /authorize?... .
      3. We mint a `state`, store the pending auth, and redirect to Strava.
      4. Strava sends user back to /strava/callback?code=...&state=... .
      5. We exchange the code, verify athlete_id matches OWNER_ATHLETE_ID,
         mint our own auth code, and redirect back to Claude's redirect_uri.
      6. Claude POSTs /token with the code (+ PKCE verifier) → we issue an MCP bearer token.
    """

    async def register(req: Request) -> JSONResponse:
        body = await req.json()
        redirect_uris = body.get("redirect_uris") or []
        if not isinstance(redirect_uris, list) or not redirect_uris:
            raise HTTPException(400, "redirect_uris required")
        client_id = f"client_{secrets.token_urlsafe(16)}"
        storage.register_client(
            OAuthClient(
                client_id=client_id,
                client_name=body.get("client_name"),
                redirect_uris=redirect_uris,
                token_endpoint_auth_method=body.get("token_endpoint_auth_method", "none"),
            )
        )
        return JSONResponse(
            {
                "client_id": client_id,
                "client_name": body.get("client_name"),
                "redirect_uris": redirect_uris,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
            status_code=201,
        )

    async def authorize(req: Request) -> Response:
        client_id = req.query_params.get("client_id")
        redirect_uri = req.query_params.get("redirect_uri")
        response_type = req.query_params.get("response_type", "code")
        client_state = req.query_params.get("state")
        code_challenge = req.query_params.get("code_challenge")
        code_challenge_method = req.query_params.get("code_challenge_method")
        scope = req.query_params.get("scope", "mcp")
        if response_type != "code":
            raise HTTPException(400, "Only response_type=code is supported")
        if not client_id or not redirect_uri:
            raise HTTPException(400, "client_id and redirect_uri are required")
        client = storage.get_client(client_id)
        if not client or redirect_uri not in client.redirect_uris:
            raise HTTPException(400, "Unknown client or invalid redirect_uri")

        state = secrets.token_urlsafe(32)
        storage.store_pending(
            PendingAuthorization(
                state=state,
                client_id=client_id,
                redirect_uri=redirect_uri,
                client_state=client_state,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                scope=scope,
            )
        )
        strava_url = STRAVA_OAUTH_AUTHORIZE + "?" + urlencode(
            {
                "client_id": settings.strava_client_id,
                "redirect_uri": settings.strava_redirect_uri,
                "response_type": "code",
                "approval_prompt": "auto",
                "scope": settings.strava_scopes,
                "state": state,
            }
        )
        return RedirectResponse(strava_url, status_code=302)

    async def strava_callback(req: Request) -> Response:
        err = req.query_params.get("error")
        if err:
            return HTMLResponse(f"<h1>Strava authorization denied: {err}</h1>", status_code=400)
        code = req.query_params.get("code")
        state = req.query_params.get("state")
        if not code or not state:
            raise HTTPException(400, "Missing code or state")
        pending = storage.pop_pending(state)
        if not pending:
            raise HTTPException(400, "Unknown or expired state")
        tokens, athlete = await strava.exchange_code(code)
        if tokens.athlete_id != settings.owner_athlete_id:
            return HTMLResponse(
                f"<h1>Unauthorized athlete</h1>"
                f"<p>This server is locked to athlete {settings.owner_athlete_id}; "
                f"you authenticated as {tokens.athlete_id}.</p>",
                status_code=403,
            )
        storage.upsert_strava_tokens(tokens)
        storage.upsert_athlete(tokens.athlete_id, athlete)

        auth_code = f"ac_{secrets.token_urlsafe(32)}"
        storage.store_auth_code(
            AuthorizationCode(
                code=auth_code,
                client_id=pending.client_id,
                redirect_uri=pending.redirect_uri,
                code_challenge=pending.code_challenge,
                code_challenge_method=pending.code_challenge_method,
                athlete_id=tokens.athlete_id,
                scope=pending.scope,
                expires_at=int(time.time()) + AUTH_CODE_TTL,
            )
        )
        params: dict[str, Any] = {"code": auth_code}
        if pending.client_state:
            params["state"] = pending.client_state
        return RedirectResponse(f"{pending.redirect_uri}?{urlencode(params)}", status_code=302)

    async def token(req: Request) -> Response:
        form = await req.form()
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            return await _token_for_code(form)
        if grant_type == "refresh_token":
            return _refresh_mcp_token(form)
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    async def _token_for_code(form: Any) -> Response:
        code = form.get("code")
        client_id = form.get("client_id")
        redirect_uri = form.get("redirect_uri")
        code_verifier = form.get("code_verifier")
        if not code or not client_id or not redirect_uri:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        auth_code = storage.consume_auth_code(code)
        if not auth_code:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        if auth_code.client_id != client_id or auth_code.redirect_uri != redirect_uri:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        if auth_code.code_challenge:
            if not code_verifier:
                return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verifier required"}, status_code=400)
            if not _verify_pkce(auth_code.code_challenge, auth_code.code_challenge_method, code_verifier):
                return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400)
        access_token = issue_opaque_token("mcp_at")
        refresh_token = issue_opaque_token("mcp_rt")
        storage.store_mcp_token(access_token, auth_code.athlete_id, client_id, MCP_TOKEN_TTL)
        storage.store_mcp_token(refresh_token, auth_code.athlete_id, client_id, None)
        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": MCP_TOKEN_TTL,
                "refresh_token": refresh_token,
                "scope": auth_code.scope,
            }
        )

    def _refresh_mcp_token(form: Any) -> Response:
        refresh_token = form.get("refresh_token")
        if not refresh_token:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        rt = storage.lookup_mcp_token(refresh_token)
        if not rt:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        new_access = issue_opaque_token("mcp_at")
        storage.store_mcp_token(new_access, rt.athlete_id, rt.client_id, MCP_TOKEN_TTL)
        return JSONResponse(
            {
                "access_token": new_access,
                "token_type": "Bearer",
                "expires_in": MCP_TOKEN_TTL,
                "scope": "mcp",
            }
        )

    return [
        Route("/register", register, methods=["POST"]),
        Route("/authorize", authorize, methods=["GET"]),
        Route("/strava/callback", strava_callback, methods=["GET"]),
        Route("/token", token, methods=["POST"]),
    ]


def _verify_pkce(challenge: str, method: str | None, verifier: str) -> bool:
    import hashlib
    from base64 import urlsafe_b64encode

    if (method or "plain").upper() == "S256":
        digest = hashlib.sha256(verifier.encode()).digest()
        computed = urlsafe_b64encode(digest).decode().rstrip("=")
        return computed == challenge
    return verifier == challenge
