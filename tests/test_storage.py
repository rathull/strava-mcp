from strava_mcp.storage import (
    AuthorizationCode,
    OAuthClient,
    OAuthTokens,
    PendingAuthorization,
)


def test_strava_tokens_roundtrip_encrypts(storage):
    tokens = OAuthTokens(
        athlete_id=42, access_token="at", refresh_token="rt", expires_at=9999999999, scope="read"
    )
    storage.upsert_strava_tokens(tokens)
    # Stored ciphertext != plaintext.
    with storage.db.cursor() as cur:
        row = cur.execute("SELECT access_token_enc FROM oauth_tokens WHERE athlete_id=42").fetchone()
    assert row["access_token_enc"] != "at"
    # But decrypting works.
    out = storage.get_strava_tokens(42)
    assert out.access_token == "at"
    assert out.refresh_token == "rt"


def test_strava_token_rotation_updates(storage):
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=1, access_token="at1", refresh_token="rt1", expires_at=1, scope="s")
    )
    storage.upsert_strava_tokens(
        OAuthTokens(athlete_id=1, access_token="at2", refresh_token="rt2", expires_at=2, scope="s")
    )
    out = storage.get_strava_tokens(1)
    assert (out.access_token, out.refresh_token, out.expires_at) == ("at2", "rt2", 2)


def test_mcp_token_lookup(storage):
    storage.store_mcp_token("tok123", athlete_id=7, client_id="c1", ttl_seconds=60)
    found = storage.lookup_mcp_token("tok123")
    assert found and found.athlete_id == 7
    assert storage.lookup_mcp_token("nope") is None


def test_mcp_token_expiry(storage):
    storage.store_mcp_token("expired", athlete_id=1, client_id="c", ttl_seconds=-1)
    assert storage.lookup_mcp_token("expired") is None


def test_client_register_and_lookup(storage):
    storage.register_client(
        OAuthClient(
            client_id="c-1",
            client_name="Claude",
            redirect_uris=["https://claude.ai/cb"],
            token_endpoint_auth_method="none",
        )
    )
    got = storage.get_client("c-1")
    assert got and got.redirect_uris == ["https://claude.ai/cb"]


def test_pending_pop_is_single_use(storage):
    storage.store_pending(
        PendingAuthorization(
            state="s1",
            client_id="c",
            redirect_uri="https://x.example/cb",
            client_state=None,
            code_challenge=None,
            code_challenge_method=None,
            scope="mcp",
        )
    )
    assert storage.pop_pending("s1") is not None
    assert storage.pop_pending("s1") is None


def test_auth_code_consume(storage):
    storage.store_auth_code(
        AuthorizationCode(
            code="ac1",
            client_id="c",
            redirect_uri="https://x/cb",
            code_challenge=None,
            code_challenge_method=None,
            athlete_id=12345,
            scope="mcp",
            expires_at=9999999999,
        )
    )
    assert storage.consume_auth_code("ac1") is not None
    assert storage.consume_auth_code("ac1") is None


def test_activity_summary_upsert_and_list(storage):
    storage.upsert_activity_summary(
        athlete_id=12345,
        summary={
            "id": 1,
            "name": "Easy run",
            "type": "Run",
            "start_date": "2026-04-01T13:00:00Z",
            "start_date_local": "2026-04-01T09:00:00Z",
            "distance": 8000,
            "moving_time": 2400,
        },
    )
    storage.upsert_activity_summary(
        athlete_id=12345,
        summary={
            "id": 2,
            "name": "Long run",
            "type": "Run",
            "start_date": "2026-04-15T13:00:00Z",
            "start_date_local": "2026-04-15T09:00:00Z",
            "distance": 20000,
            "moving_time": 7200,
        },
    )
    storage.upsert_activity_summary(
        athlete_id=12345,
        summary={"id": 3, "name": "Bike", "type": "Ride", "start_date": "2026-04-10T13:00:00Z", "start_date_local": "2026-04-10T09:00:00Z", "distance": 30000, "moving_time": 3600},
    )
    runs = storage.list_activities(12345, activity_type="Run")
    assert [r["id"] for r in runs] == [2, 1]
    rides = storage.list_activities(12345, activity_type="Ride")
    assert [r["id"] for r in rides] == [3]


def test_activity_detail_extracts_best_efforts(storage):
    storage.upsert_activity_summary(
        athlete_id=12345,
        summary={"id": 99, "name": "Race", "type": "Run", "start_date": "2026-05-01T12:00:00Z", "start_date_local": "2026-05-01T08:00:00Z"},
    )
    storage.upsert_activity_detail(
        99,
        {
            "id": 99,
            "description": "PR!",
            "best_efforts": [
                {"name": "5k", "distance": 5000, "moving_time": 1100, "elapsed_time": 1100, "start_date": "2026-05-01T12:00:00Z"},
                {"name": "10k", "distance": 10000, "moving_time": 2400, "elapsed_time": 2400, "start_date": "2026-05-01T12:00:00Z"},
            ],
            "start_date": "2026-05-01T12:00:00Z",
        },
    )
    rows = storage.best_efforts_in_window(12345, 5000, since_epoch=0)
    assert rows and rows[0]["activity_id"] == 99


def test_streams_compression_roundtrip(storage):
    storage.upsert_activity_summary(
        athlete_id=12345,
        summary={"id": 7, "name": "x", "type": "Run", "start_date": "2026-05-01T12:00:00Z", "start_date_local": "2026-05-01T08:00:00Z"},
    )
    streams = {"distance": {"data": list(range(0, 10000, 5))}, "time": {"data": list(range(0, 2000))}}
    storage.upsert_streams(7, streams)
    out = storage.get_streams(7)
    assert out["distance"]["data"][:3] == [0, 5, 10]
