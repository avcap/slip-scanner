"""Settings from the environment or .env."""

import os

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from slip_scanner import neon_websocket


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    odds_api_key: SecretStr = SecretStr("")
    # Where the nightly archive keeps old rows. Only used on the machine that has it.
    archive_database_url: str = ""

    @field_validator("database_url", "archive_database_url")
    @classmethod
    def use_psycopg(cls, url: str) -> str:
        """Hosted databases hand out postgres:// URLs, which SQLAlchemy maps to a driver we don't install."""
        scheme, separator, rest = url.partition("://")
        return f"postgresql+psycopg://{rest}" if separator and scheme in ("postgres", "postgresql") else url


def load_settings() -> Settings:
    settings = Settings()  # type: ignore[call-arg]  # Values come from the environment.
    # Cloud sessions can't reach Postgres's own port, so Neon is reached over its WebSocket there.
    if os.environ.get("SLIP_SCANNER_CLOUD") == "1" and neon_websocket.is_neon(settings.database_url):
        return settings.model_copy(
            update={"database_url": neon_websocket.through_websocket(settings.database_url)}
        )
    return settings
