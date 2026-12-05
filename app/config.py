from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration sourced from environment or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    redis_url: str = "redis://localhost:6379/0"

    api_key_pepper: str = Field(default="dev-pepper-change-me")
    operator_token: str = Field(default="dev-operator-token")

    key_rotation_overlap_seconds: int = 86_400
    idempotency_ttl_seconds: int = 86_400
    monthly_usage_retention_days: int = 400
    auth_cache_ttl_seconds: int = 30

    environment: str = "local"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
