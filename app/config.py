from __future__ import annotations

from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_PEPPER = "dev-pepper-change-me"
DEFAULT_OPERATOR_TOKEN = "dev-operator-token"
NON_PRODUCTION_ENVIRONMENTS = {"local", "test", "ci", "development"}
MIN_SECRET_LENGTH = 16


class Settings(BaseSettings):
    """Runtime configuration sourced from environment or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    redis_url: str = "redis://localhost:6379/0"

    api_key_pepper: str = Field(default=DEFAULT_PEPPER)
    operator_token: str = Field(default=DEFAULT_OPERATOR_TOKEN)

    key_rotation_overlap_seconds: int = 86_400
    idempotency_ttl_seconds: int = 86_400
    monthly_usage_retention_days: int = 400
    auth_cache_ttl_seconds: int = 30

    environment: str = "local"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _reject_insecure_production_defaults(self) -> Self:
        """Refuse to start outside local/test with placeholder secrets."""
        if self.environment.strip().lower() in NON_PRODUCTION_ENVIRONMENTS:
            return self
        if self.api_key_pepper == DEFAULT_PEPPER or len(self.api_key_pepper) < MIN_SECRET_LENGTH:
            raise ValueError(
                "API_KEY_PEPPER must be set to a non-default value of at least "
                f"{MIN_SECRET_LENGTH} characters outside local/test environments."
            )
        if (
            self.operator_token == DEFAULT_OPERATOR_TOKEN
            or len(self.operator_token) < MIN_SECRET_LENGTH
        ):
            raise ValueError(
                "OPERATOR_TOKEN must be set to a non-default value of at least "
                f"{MIN_SECRET_LENGTH} characters outside local/test environments."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
