# strava-mcp

A single-user remote MCP server that exposes your Strava data to Claude.ai for
training-plan analysis. Python + [uv](https://docs.astral.sh/uv/) +
[fly.io](https://fly.io) with SQLite on a persistent fly volume.

> **Note on the brief.** The original spec referenced the Cloudflare remote-MCP
> template and D1. This implementation follows the *patterns* of that template
> (OAuth proxy + streamable HTTP MCP) but is pure Python on fly.io, with SQLite
> on a fly volume instead of D1.

## Features

- **OAuth 2.0 proxy** with PKCE and dynamic client registration (RFC 7591) — Claude.ai
  authenticates with this server, which transparently delegates to Strava.
- **Single-user lock-down**: only the configured `OWNER_ATHLETE_ID` can connect.
- **Encrypted token storage** (Fernet) for Strava access/refresh tokens; refresh-token
  rotation is handled automatically.
- **Backfill + incremental sync**: 12-month backfill on first connect, then incremental
  `after=` queries on every tool call.
- **Lazy streams**: stream data is fetched per activity on first need and then cached
  forever (activities are immutable once uploaded).
- **Built-in Strava rate limiter** with header-driven sync (`X-RateLimit-Usage`).

## Tools

| Tool | Purpose |
| --- | --- |
| `get_athlete_profile()` | Name, weight, FTP, HR/pace zones, last-90-day best efforts at 1mi/5k/10k/HM/M, 4-week and 12-week weekly-mileage averages. |
| `get_training_block(weeks=8)` | Per-week mileage, time, elevation, longest run, time-in-HR-zone, intensity split, and ATL/CTL/TSB from a Banister TRIMP model. |
| `list_activities(weeks=4, activity_type="Run", granularity="mile")` | Activities with full metadata (title, description, RPE, relative effort, GAP) and per-split rows. Granularity `mile`/`km`/`custom_<N>` where N is meters. Custom splits are derived from the streams API. |
| `get_activity(id, granularity="mile")` | Full detail, splits at requested granularity, laps (user-laps separated from auto-splits), time-in-HR-zones, HR drift, aerobic decoupling (>60 min runs), parsed workout structure (`"6x800 @ 5k pace"` → intervals matched to laps). |
| `get_best_efforts(window_days=90, distances=[1609,5000,10000,21097,42195])` | Best effort per distance. Uses Strava's `best_efforts` table when populated; otherwise computes via a sliding window over the distance/time streams. |

## Local development

```bash
uv sync --group dev
cp .env.example .env  # fill in values
uv run pytest          # run the test suite (no network)
uv run python -m strava_mcp.main
```

## Strava app setup

1. Go to <https://www.strava.com/settings/api> and create an API application.
2. Set the **Authorization Callback Domain** to your fly host (e.g. `strava-mcp.fly.dev`).
   - The full redirect URI used by this server is `<PUBLIC_BASE_URL>/strava/callback`.
3. Note the **Client ID** and **Client Secret** — they go into fly secrets below.
4. Find your athlete ID by opening <https://www.strava.com/athlete/profile> and copying
   the numeric ID from the URL.

## Deploying to fly.io

```bash
fly launch --no-deploy --name strava-mcp --region iad --copy-config

# Create the volume that backs SQLite.
fly volumes create strava_data --size 1 --region iad

# Set secrets (everything except DB_PATH / PORT).
TOKEN_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
MCP_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")

fly secrets set \
  STRAVA_CLIENT_ID=... \
  STRAVA_CLIENT_SECRET=... \
  OWNER_ATHLETE_ID=... \
  PUBLIC_BASE_URL=https://strava-mcp.fly.dev \
  TOKEN_ENCRYPTION_KEY=$TOKEN_KEY \
  MCP_TOKEN_SECRET=$MCP_SECRET

fly deploy
```

After deploy, verify:

```bash
curl https://strava-mcp.fly.dev/healthz
curl https://strava-mcp.fly.dev/.well-known/oauth-authorization-server
```

The fly free tier (shared-cpu-1x, 256MB, 1 GB volume) is sufficient for one user.
`auto_stop_machines = "stop"` in `fly.toml` makes the machine sleep when idle.

## Connecting Claude.ai

Following <https://claude.com/docs/connectors/building>:

1. In Claude.ai, open **Settings → Connectors → Add custom connector**.
2. Connector URL: `https://strava-mcp.fly.dev/mcp`
3. Claude.ai will hit `/.well-known/oauth-protected-resource`, then the authorization
   server metadata, then perform dynamic client registration against `/register`.
4. You'll be redirected to Strava, asked to grant `read,activity:read_all,profile:read_all`,
   and bounced back. If the Strava athlete who logs in is not the configured
   `OWNER_ATHLETE_ID`, the callback returns 403 and no token is issued.
5. Claude.ai stores the issued bearer and uses it for subsequent `/mcp` calls.

The MCP bearer tokens are opaque, SHA-256 hashed at rest, and TTL'd to 30 days; a
refresh token is issued alongside and never expires until explicitly revoked.

## Architecture

```
claude.ai ──► /mcp (Bearer mcp_at_…)
              ▲
              │ BearerAuthMiddleware
              │   – looks up token hash in oauth_tokens table
              │   – verifies athlete_id == OWNER_ATHLETE_ID
              ▼
        FastMCP (streamable HTTP, stateless)
              │
              ├─ tool: get_athlete_profile
              ├─ tool: get_training_block
              ├─ tool: list_activities
              ├─ tool: get_activity
              └─ tool: get_best_efforts
                 ▲
                 │ each tool uses ───────────────┐
                 ▼                               │
        Storage (SQLite + Fernet)         StravaClient
            – activities                  – /athlete, /athlete/zones
            – activity_details            – /athlete/activities (paged)
            – streams (zlib-compressed)   – /activities/{id}
            – best_efforts                – /activities/{id}/streams
            – sync_state                  – refresh token rotation
                                          – RateLimit (header-driven)
```

OAuth surface area (paths):

| Path | Purpose |
| --- | --- |
| `/.well-known/oauth-authorization-server` | RFC 8414 metadata |
| `/.well-known/oauth-protected-resource`   | RFC 9728 metadata |
| `POST /register`         | Dynamic client registration (RFC 7591) |
| `GET  /authorize`        | Mint state, redirect user to Strava |
| `GET  /strava/callback`  | Exchange Strava code; verify owner; mint our auth code |
| `POST /token`            | Exchange auth code (with PKCE) or refresh token for an MCP bearer |
| `POST /mcp`              | Streamable-HTTP MCP endpoint (Bearer-protected) |

## Running the tests

```bash
uv run pytest
```

The test suite (52 tests, ~0.1 s) covers crypto, storage, the Strava client
(including refresh-token rotation and 401-retry), OAuth flow end-to-end with PKCE,
sync (backfill + incremental + lazy streams), the analysis modules
(splits, TRIMP/CTL/ATL/TSB, HR zones / drift / decoupling, workout parser,
sliding-window best efforts), and all five tools.

## Files

```
src/strava_mcp/
  app.py            # Starlette app: OAuth routes + /mcp + auth middleware
  main.py           # uvicorn entrypoint
  config.py         # pydantic-settings; reads env / .env
  crypto.py         # Fernet wrapper + opaque token helpers
  db.py             # SQLite schema + thin connection wrapper
  storage.py        # Repository over the DB
  strava.py         # Strava REST client + RateLimit
  oauth.py          # OAuth proxy endpoints
  sync.py           # backfill + incremental, lazy streams / details
  tools.py          # the 5 MCP tools
  analysis/
    splits.py
    hr.py
    trimp.py
    workout.py
    best_efforts.py
tests/              # 52 tests
Dockerfile
fly.toml
pyproject.toml
.env.example
```
