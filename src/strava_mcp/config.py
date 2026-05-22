from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    strava_client_id: str
    strava_client_secret: str
    owner_athlete_id: int

    public_base_url: str
    token_encryption_key: str
    mcp_token_secret: str

    db_path: str = "/data/strava.db"

    strava_scopes: str = "read,activity:read_all,profile:read_all"
    backfill_months: int = 12

    @property
    def strava_redirect_uri(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/strava/callback"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
