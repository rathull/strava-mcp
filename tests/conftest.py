from __future__ import annotations

import os
import secrets

import pytest
from cryptography.fernet import Fernet

from strava_mcp.config import Settings
from strava_mcp.crypto import TokenCrypto
from strava_mcp.db import Database
from strava_mcp.storage import Storage


@pytest.fixture
def crypto_key() -> str:
    return Fernet.generate_key().decode()


@pytest.fixture
def db() -> Database:
    return Database(":memory:")


@pytest.fixture
def storage(db: Database, crypto_key: str) -> Storage:
    return Storage(db, TokenCrypto(crypto_key))


@pytest.fixture
def settings(tmp_path, crypto_key) -> Settings:
    os.environ.update(
        {
            "STRAVA_CLIENT_ID": "test-strava-client",
            "STRAVA_CLIENT_SECRET": "test-secret",
            "OWNER_ATHLETE_ID": "12345",
            "PUBLIC_BASE_URL": "https://test.example",
            "TOKEN_ENCRYPTION_KEY": crypto_key,
            "MCP_TOKEN_SECRET": secrets.token_urlsafe(32),
            "DB_PATH": str(tmp_path / "test.db"),
        }
    )
    from strava_mcp.config import get_settings

    get_settings.cache_clear()
    return get_settings()
