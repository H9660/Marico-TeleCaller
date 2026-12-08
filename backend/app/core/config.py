"""Application settings, read from environment variables (and an optional .env file).

Secrets (provider API keys) are only ever read from the environment, never committed
(NFR-28). Every tunable business value lives here so it can change without code edits.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = Field(default="local", description="local | test | demo | production")
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://marico:marico@localhost:5432/marico"

    # All calling windows, callbacks and "today" are evaluated in this time zone (plan A-1).
    business_timezone: str = "Asia/Kolkata"

    # ADR-003 / architecture 4.1: at most 3 attempts per retailer, configurable.
    max_call_attempts: int = Field(default=3, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
