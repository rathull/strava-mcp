from __future__ import annotations

import json
import time
import zlib
from dataclasses import dataclass
from typing import Any, Iterable

from .crypto import TokenCrypto, hash_token
from .db import Database


@dataclass
class OAuthTokens:
    athlete_id: int
    access_token: str
    refresh_token: str
    expires_at: int
    scope: str


@dataclass
class MCPToken:
    athlete_id: int
    created_at: int
    expires_at: int | None
    client_id: str | None


@dataclass
class OAuthClient:
    client_id: str
    client_name: str | None
    redirect_uris: list[str]
    token_endpoint_auth_method: str


@dataclass
class PendingAuthorization:
    state: str
    client_id: str
    redirect_uri: str
    client_state: str | None
    code_challenge: str | None
    code_challenge_method: str | None
    scope: str


@dataclass
class AuthorizationCode:
    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str | None
    code_challenge_method: str | None
    athlete_id: int
    scope: str
    expires_at: int


class Storage:
    """Repository over the SQLite DB. All Strava tokens are encrypted at rest."""

    def __init__(self, db: Database, crypto: TokenCrypto) -> None:
        self.db = db
        self.crypto = crypto

    # ---- Strava OAuth tokens (encrypted) ----

    def upsert_strava_tokens(self, tokens: OAuthTokens) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO oauth_tokens(athlete_id, access_token_enc, refresh_token_enc, expires_at, scope)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(athlete_id) DO UPDATE SET
                    access_token_enc = excluded.access_token_enc,
                    refresh_token_enc = excluded.refresh_token_enc,
                    expires_at = excluded.expires_at,
                    scope = excluded.scope
                """,
                (
                    tokens.athlete_id,
                    self.crypto.encrypt(tokens.access_token),
                    self.crypto.encrypt(tokens.refresh_token),
                    tokens.expires_at,
                    tokens.scope,
                ),
            )

    def get_strava_tokens(self, athlete_id: int) -> OAuthTokens | None:
        with self.db.cursor() as cur:
            row = cur.execute(
                "SELECT * FROM oauth_tokens WHERE athlete_id = ?", (athlete_id,)
            ).fetchone()
        if not row:
            return None
        return OAuthTokens(
            athlete_id=row["athlete_id"],
            access_token=self.crypto.decrypt(row["access_token_enc"]),
            refresh_token=self.crypto.decrypt(row["refresh_token_enc"]),
            expires_at=row["expires_at"],
            scope=row["scope"],
        )

    # ---- MCP bearer tokens ----

    def store_mcp_token(self, token: str, athlete_id: int, client_id: str | None, ttl_seconds: int | None) -> None:
        now = int(time.time())
        expires_at = now + ttl_seconds if ttl_seconds else None
        with self.db.cursor() as cur:
            cur.execute(
                "INSERT INTO mcp_tokens(token_hash, athlete_id, created_at, expires_at, client_id) VALUES(?,?,?,?,?)",
                (hash_token(token), athlete_id, now, expires_at, client_id),
            )

    def lookup_mcp_token(self, token: str) -> MCPToken | None:
        with self.db.cursor() as cur:
            row = cur.execute(
                "SELECT * FROM mcp_tokens WHERE token_hash = ?", (hash_token(token),)
            ).fetchone()
        if not row:
            return None
        if row["expires_at"] and row["expires_at"] < int(time.time()):
            return None
        return MCPToken(
            athlete_id=row["athlete_id"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            client_id=row["client_id"],
        )

    def revoke_mcp_token(self, token: str) -> None:
        with self.db.cursor() as cur:
            cur.execute("DELETE FROM mcp_tokens WHERE token_hash = ?", (hash_token(token),))

    # ---- Dynamic clients ----

    def register_client(self, client: OAuthClient) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO oauth_clients(client_id, client_name, redirect_uris, token_endpoint_auth_method, created_at)
                VALUES(?,?,?,?,?)
                """,
                (
                    client.client_id,
                    client.client_name,
                    json.dumps(client.redirect_uris),
                    client.token_endpoint_auth_method,
                    int(time.time()),
                ),
            )

    def get_client(self, client_id: str) -> OAuthClient | None:
        with self.db.cursor() as cur:
            row = cur.execute(
                "SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        if not row:
            return None
        return OAuthClient(
            client_id=row["client_id"],
            client_name=row["client_name"],
            redirect_uris=json.loads(row["redirect_uris"]),
            token_endpoint_auth_method=row["token_endpoint_auth_method"],
        )

    # ---- Pending authorizations (state during Strava redirect) ----

    def store_pending(self, p: PendingAuthorization) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO oauth_pending(state, client_id, redirect_uri, client_state,
                    code_challenge, code_challenge_method, scope, created_at)
                VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    p.state,
                    p.client_id,
                    p.redirect_uri,
                    p.client_state,
                    p.code_challenge,
                    p.code_challenge_method,
                    p.scope,
                    int(time.time()),
                ),
            )

    def pop_pending(self, state: str) -> PendingAuthorization | None:
        with self.db.cursor() as cur:
            row = cur.execute("SELECT * FROM oauth_pending WHERE state = ?", (state,)).fetchone()
            if not row:
                return None
            cur.execute("DELETE FROM oauth_pending WHERE state = ?", (state,))
        return PendingAuthorization(
            state=row["state"],
            client_id=row["client_id"],
            redirect_uri=row["redirect_uri"],
            client_state=row["client_state"],
            code_challenge=row["code_challenge"],
            code_challenge_method=row["code_challenge_method"],
            scope=row["scope"],
        )

    # ---- Auth codes ----

    def store_auth_code(self, code: AuthorizationCode) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO oauth_auth_codes(code, client_id, redirect_uri, code_challenge,
                    code_challenge_method, athlete_id, scope, expires_at, consumed)
                VALUES(?,?,?,?,?,?,?,?,0)
                """,
                (
                    code.code,
                    code.client_id,
                    code.redirect_uri,
                    code.code_challenge,
                    code.code_challenge_method,
                    code.athlete_id,
                    code.scope,
                    code.expires_at,
                ),
            )

    def consume_auth_code(self, code: str) -> AuthorizationCode | None:
        now = int(time.time())
        with self.db.cursor() as cur:
            row = cur.execute(
                "SELECT * FROM oauth_auth_codes WHERE code = ? AND consumed = 0 AND expires_at > ?",
                (code, now),
            ).fetchone()
            if not row:
                return None
            cur.execute("UPDATE oauth_auth_codes SET consumed = 1 WHERE code = ?", (code,))
        return AuthorizationCode(
            code=row["code"],
            client_id=row["client_id"],
            redirect_uri=row["redirect_uri"],
            code_challenge=row["code_challenge"],
            code_challenge_method=row["code_challenge_method"],
            athlete_id=row["athlete_id"],
            scope=row["scope"],
            expires_at=row["expires_at"],
        )

    # ---- Athlete profile ----

    def upsert_athlete(self, athlete_id: int, summary: dict[str, Any]) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO athlete(id, firstname, lastname, sex, weight_kg, ftp, measurement,
                    hr_zones, pace_zones, raw, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    firstname=excluded.firstname, lastname=excluded.lastname, sex=excluded.sex,
                    weight_kg=excluded.weight_kg, ftp=excluded.ftp, measurement=excluded.measurement,
                    hr_zones=excluded.hr_zones, pace_zones=excluded.pace_zones, raw=excluded.raw,
                    updated_at=excluded.updated_at
                """,
                (
                    athlete_id,
                    summary.get("firstname"),
                    summary.get("lastname"),
                    summary.get("sex"),
                    summary.get("weight"),
                    summary.get("ftp"),
                    summary.get("measurement_preference"),
                    json.dumps(summary.get("_hr_zones")) if summary.get("_hr_zones") is not None else None,
                    json.dumps(summary.get("_pace_zones")) if summary.get("_pace_zones") is not None else None,
                    json.dumps(summary),
                    int(time.time()),
                ),
            )

    def get_athlete(self, athlete_id: int) -> dict[str, Any] | None:
        with self.db.cursor() as cur:
            row = cur.execute("SELECT * FROM athlete WHERE id = ?", (athlete_id,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "firstname": row["firstname"],
            "lastname": row["lastname"],
            "sex": row["sex"],
            "weight_kg": row["weight_kg"],
            "ftp": row["ftp"],
            "measurement": row["measurement"],
            "hr_zones": json.loads(row["hr_zones"]) if row["hr_zones"] else None,
            "pace_zones": json.loads(row["pace_zones"]) if row["pace_zones"] else None,
            "raw": json.loads(row["raw"]) if row["raw"] else None,
        }

    # ---- Activities ----

    def upsert_activity_summary(self, athlete_id: int, summary: dict[str, Any]) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO activities(id, athlete_id, name, type, sport_type, workout_type,
                    start_date, start_date_local, timezone, utc_offset, distance, moving_time,
                    elapsed_time, total_elevation_gain, average_speed, max_speed,
                    average_heartrate, max_heartrate, average_cadence, average_watts,
                    weighted_average_watts, kilojoules, suffer_score, perceived_exertion,
                    has_heartrate, summary, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name, type=excluded.type, sport_type=excluded.sport_type,
                    workout_type=excluded.workout_type, start_date=excluded.start_date,
                    start_date_local=excluded.start_date_local, timezone=excluded.timezone,
                    utc_offset=excluded.utc_offset, distance=excluded.distance,
                    moving_time=excluded.moving_time, elapsed_time=excluded.elapsed_time,
                    total_elevation_gain=excluded.total_elevation_gain,
                    average_speed=excluded.average_speed, max_speed=excluded.max_speed,
                    average_heartrate=excluded.average_heartrate, max_heartrate=excluded.max_heartrate,
                    average_cadence=excluded.average_cadence, average_watts=excluded.average_watts,
                    weighted_average_watts=excluded.weighted_average_watts,
                    kilojoules=excluded.kilojoules, suffer_score=excluded.suffer_score,
                    perceived_exertion=excluded.perceived_exertion, has_heartrate=excluded.has_heartrate,
                    summary=excluded.summary, updated_at=excluded.updated_at
                """,
                (
                    summary["id"],
                    athlete_id,
                    summary.get("name"),
                    summary.get("type"),
                    summary.get("sport_type"),
                    summary.get("workout_type"),
                    summary.get("start_date"),
                    summary.get("start_date_local"),
                    summary.get("timezone"),
                    summary.get("utc_offset"),
                    summary.get("distance"),
                    summary.get("moving_time"),
                    summary.get("elapsed_time"),
                    summary.get("total_elevation_gain"),
                    summary.get("average_speed"),
                    summary.get("max_speed"),
                    summary.get("average_heartrate"),
                    summary.get("max_heartrate"),
                    summary.get("average_cadence"),
                    summary.get("average_watts"),
                    summary.get("weighted_average_watts"),
                    summary.get("kilojoules"),
                    summary.get("suffer_score"),
                    summary.get("perceived_exertion"),
                    1 if summary.get("has_heartrate") else 0,
                    json.dumps(summary),
                    int(time.time()),
                ),
            )

    def list_activities(
        self,
        athlete_id: int,
        since_epoch: int | None = None,
        until_epoch: int | None = None,
        activity_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["athlete_id = ?"]
        params: list[Any] = [athlete_id]
        if since_epoch is not None:
            clauses.append("strftime('%s', start_date) >= ?")
            params.append(str(since_epoch))
        if until_epoch is not None:
            clauses.append("strftime('%s', start_date) < ?")
            params.append(str(until_epoch))
        if activity_type:
            clauses.append("type = ?")
            params.append(activity_type)
        sql = f"SELECT summary FROM activities WHERE {' AND '.join(clauses)} ORDER BY start_date DESC"
        with self.db.cursor() as cur:
            rows = cur.execute(sql, params).fetchall()
        return [json.loads(r["summary"]) for r in rows]

    def get_activity_summary(self, activity_id: int) -> dict[str, Any] | None:
        with self.db.cursor() as cur:
            row = cur.execute("SELECT summary FROM activities WHERE id = ?", (activity_id,)).fetchone()
        return json.loads(row["summary"]) if row else None

    # ---- Activity details + streams ----

    def upsert_activity_detail(self, activity_id: int, detail: dict[str, Any]) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO activity_details(activity_id, description, calories, device_name,
                    laps, splits_metric, splits_standard, best_efforts, detail, fetched_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(activity_id) DO UPDATE SET
                    description=excluded.description, calories=excluded.calories,
                    device_name=excluded.device_name, laps=excluded.laps,
                    splits_metric=excluded.splits_metric, splits_standard=excluded.splits_standard,
                    best_efforts=excluded.best_efforts, detail=excluded.detail,
                    fetched_at=excluded.fetched_at
                """,
                (
                    activity_id,
                    detail.get("description"),
                    detail.get("calories"),
                    detail.get("device_name"),
                    json.dumps(detail.get("laps")) if detail.get("laps") is not None else None,
                    json.dumps(detail.get("splits_metric")) if detail.get("splits_metric") is not None else None,
                    json.dumps(detail.get("splits_standard")) if detail.get("splits_standard") is not None else None,
                    json.dumps(detail.get("best_efforts")) if detail.get("best_efforts") is not None else None,
                    json.dumps(detail),
                    int(time.time()),
                ),
            )
            for be in detail.get("best_efforts") or []:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO best_efforts(activity_id, name, distance, moving_time,
                        elapsed_time, start_date)
                    VALUES(?,?,?,?,?,?)
                    """,
                    (
                        activity_id,
                        be.get("name"),
                        be.get("distance"),
                        be.get("moving_time"),
                        be.get("elapsed_time"),
                        be.get("start_date") or detail.get("start_date"),
                    ),
                )

    def get_activity_detail(self, activity_id: int) -> dict[str, Any] | None:
        with self.db.cursor() as cur:
            row = cur.execute(
                "SELECT detail FROM activity_details WHERE activity_id = ?", (activity_id,)
            ).fetchone()
        return json.loads(row["detail"]) if row else None

    def upsert_streams(self, activity_id: int, streams: dict[str, Any]) -> None:
        blob = zlib.compress(json.dumps(streams).encode())
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO streams(activity_id, data, fetched_at) VALUES(?,?,?)
                ON CONFLICT(activity_id) DO UPDATE SET data=excluded.data, fetched_at=excluded.fetched_at
                """,
                (activity_id, blob, int(time.time())),
            )

    def get_streams(self, activity_id: int) -> dict[str, Any] | None:
        with self.db.cursor() as cur:
            row = cur.execute("SELECT data FROM streams WHERE activity_id = ?", (activity_id,)).fetchone()
        if not row:
            return None
        return json.loads(zlib.decompress(row["data"]).decode())

    # ---- Sync state ----

    def get_sync_state(self, athlete_id: int) -> dict[str, Any] | None:
        with self.db.cursor() as cur:
            row = cur.execute("SELECT * FROM sync_state WHERE athlete_id = ?", (athlete_id,)).fetchone()
        if not row:
            return None
        return dict(row)

    def update_sync_state(
        self,
        athlete_id: int,
        last_sync_at: int,
        last_activity_start_epoch: int | None,
        backfilled: bool,
    ) -> None:
        with self.db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sync_state(athlete_id, last_sync_at, last_activity_start_epoch, backfilled)
                VALUES(?,?,?,?)
                ON CONFLICT(athlete_id) DO UPDATE SET
                    last_sync_at=excluded.last_sync_at,
                    last_activity_start_epoch=COALESCE(excluded.last_activity_start_epoch, sync_state.last_activity_start_epoch),
                    backfilled=excluded.backfilled OR sync_state.backfilled
                """,
                (athlete_id, last_sync_at, last_activity_start_epoch, 1 if backfilled else 0),
            )

    # ---- Best efforts ----

    def best_efforts_in_window(
        self, athlete_id: int, distance: int, since_epoch: int
    ) -> list[dict[str, Any]]:
        with self.db.cursor() as cur:
            rows = cur.execute(
                """
                SELECT be.*, a.id AS activity_id
                FROM best_efforts be
                JOIN activities a ON a.id = be.activity_id
                WHERE a.athlete_id = ? AND be.distance = ?
                  AND strftime('%s', be.start_date) >= ?
                ORDER BY be.moving_time ASC
                """,
                (athlete_id, distance, str(since_epoch)),
            ).fetchall()
        return [dict(r) for r in rows]

    def activities_with_streams_in_window(
        self, athlete_id: int, since_epoch: int, activity_type: str = "Run"
    ) -> Iterable[int]:
        with self.db.cursor() as cur:
            rows = cur.execute(
                """
                SELECT id FROM activities
                WHERE athlete_id = ? AND type = ?
                  AND strftime('%s', start_date) >= ?
                ORDER BY start_date DESC
                """,
                (athlete_id, activity_type, str(since_epoch)),
            ).fetchall()
        return [r["id"] for r in rows]
