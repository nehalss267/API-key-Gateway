from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_local_environment_allows_placeholder_secrets() -> None:
    settings = Settings(
        environment="local",
        api_key_pepper="dev-pepper-change-me",
        operator_token="dev-operator-token",
    )
    assert settings.environment == "local"


@pytest.mark.parametrize("environment", ["production", "staging", "prod"])
def test_production_rejects_default_pepper(environment: str) -> None:
    with pytest.raises(ValidationError, match="API_KEY_PEPPER"):
        Settings(
            environment=environment,
            api_key_pepper="dev-pepper-change-me",
            operator_token="a-sufficiently-long-operator-token",
        )


@pytest.mark.parametrize("environment", ["production", "staging", "prod"])
def test_production_rejects_short_operator_token(environment: str) -> None:
    with pytest.raises(ValidationError, match="OPERATOR_TOKEN"):
        Settings(
            environment=environment,
            api_key_pepper="a-sufficiently-long-pepper-value",
            operator_token="short",
        )


def test_production_accepts_strong_secrets() -> None:
    settings = Settings(
        environment="production",
        api_key_pepper="a-sufficiently-long-pepper-value",
        operator_token="a-sufficiently-long-operator-token",
    )
    assert settings.environment == "production"
