"""Settings from the environment or .env."""

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    return Settings()  # type: ignore[call-arg]  # Values come from the environment.
