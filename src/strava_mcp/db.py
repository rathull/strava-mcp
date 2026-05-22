from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS athlete (
    id              INTEGER PRIMARY KEY,
    firstname       TEXT,
    lastname        TEXT,
    sex             TEXT,
    weight_kg       REAL,
    ftp             INTEGER,
    measurement     TEXT,
    hr_zones        TEXT,          -- JSON array of {min,max,name}
    pace_zones      TEXT,          -- JSON array
    raw             TEXT,          -- JSON
    updated_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    athlete_id          INTEGER PRIMARY KEY,
    access_token_enc    TEXT NOT NULL,
    refresh_token_enc   TEXT NOT NULL,
    expires_at          INTEGER NOT NULL,
    scope               TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_tokens (
    token_hash      TEXT PRIMARY KEY,
    athlete_id      INTEGER NOT NULL,
    created_at      INTEGER NOT NULL,
    expires_at      INTEGER,
    client_id       TEXT
);

CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id           TEXT PRIMARY KEY,
    client_name         TEXT,
    redirect_uris       TEXT NOT NULL,  -- JSON array
    token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
    created_at          INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_auth_codes (
    code            TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL,
    redirect_uri    TEXT NOT NULL,
    code_challenge  TEXT,
    code_challenge_method TEXT,
    athlete_id      INTEGER NOT NULL,
    scope           TEXT NOT NULL,
    expires_at      INTEGER NOT NULL,
    consumed        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS oauth_pending (
    state           TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL,
    redirect_uri    TEXT NOT NULL,
    client_state    TEXT,
    code_challenge  TEXT,
    code_challenge_method TEXT,
    scope           TEXT NOT NULL,
    created_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS activities (
    id              INTEGER PRIMARY KEY,
    athlete_id      INTEGER NOT NULL,
    name            TEXT,
    type            TEXT,
    sport_type      TEXT,
    workout_type    INTEGER,
    start_date      TEXT,
    start_date_local TEXT,
    timezone        TEXT,
    utc_offset      REAL,
    distance        REAL,
    moving_time     INTEGER,
    elapsed_time    INTEGER,
    total_elevation_gain REAL,
    average_speed   REAL,
    max_speed       REAL,
    average_heartrate REAL,
    max_heartrate   REAL,
    average_cadence REAL,
    average_watts   REAL,
    weighted_average_watts REAL,
    kilojoules      REAL,
    suffer_score    REAL,
    perceived_exertion REAL,
    has_heartrate   INTEGER,
    summary         TEXT NOT NULL,  -- full summary JSON
    updated_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activities_athlete_start
    ON activities (athlete_id, start_date DESC);
CREATE INDEX IF NOT EXISTS idx_activities_type
    ON activities (athlete_id, type, start_date DESC);

CREATE TABLE IF NOT EXISTS activity_details (
    activity_id     INTEGER PRIMARY KEY,
    description     TEXT,
    calories        REAL,
    device_name     TEXT,
    laps            TEXT,    -- JSON
    splits_metric   TEXT,    -- JSON
    splits_standard TEXT,    -- JSON
    best_efforts    TEXT,    -- JSON
    detail          TEXT NOT NULL,  -- full detail JSON
    fetched_at      INTEGER NOT NULL,
    FOREIGN KEY (activity_id) REFERENCES activities(id)
);

CREATE TABLE IF NOT EXISTS streams (
    activity_id     INTEGER PRIMARY KEY,
    data            BLOB NOT NULL,  -- zlib-compressed JSON
    fetched_at      INTEGER NOT NULL,
    FOREIGN KEY (activity_id) REFERENCES activities(id)
);

CREATE TABLE IF NOT EXISTS best_efforts (
    activity_id     INTEGER NOT NULL,
    name            TEXT NOT NULL,
    distance        INTEGER NOT NULL,
    moving_time     INTEGER NOT NULL,
    elapsed_time    INTEGER NOT NULL,
    start_date      TEXT NOT NULL,
    PRIMARY KEY (activity_id, name, distance)
);
CREATE INDEX IF NOT EXISTS idx_best_efforts_distance
    ON best_efforts (distance, moving_time);

CREATE TABLE IF NOT EXISTS sync_state (
    athlete_id      INTEGER PRIMARY KEY,
    last_sync_at    INTEGER NOT NULL,
    last_activity_start_epoch INTEGER,
    backfilled      INTEGER NOT NULL DEFAULT 0
);
"""


class Database:
    """Thin SQLite wrapper. One connection per database, guarded by a lock.

    SQLite is fine here because traffic is a single user and most reads are
    point-lookups by athlete or activity id.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._lock = threading.Lock()

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    def close(self) -> None:
        self._conn.close()
