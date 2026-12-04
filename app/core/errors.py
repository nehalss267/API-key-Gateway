from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """An error that maps directly onto the documented JSON error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        retry_after_seconds: int | None = None,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after_seconds = retry_after_seconds
        self.headers = headers or {}
        self.extra = extra or {}


def invalid_api_key(
    message: str = "The API key is missing, invalid, revoked, or expired.",
) -> ApiError:
    return ApiError(401, "INVALID_API_KEY", message)


def organization_disabled() -> ApiError:
    return ApiError(403, "ORGANIZATION_DISABLED", "The organization is disabled.")


def forbidden(message: str = "The credential is not valid for this route.") -> ApiError:
    return ApiError(403, "FORBIDDEN", message)


def not_found(message: str = "The requested resource does not exist.") -> ApiError:
    return ApiError(404, "NOT_FOUND", message)


def validation_error(message: str = "The request payload or parameters are invalid.") -> ApiError:
    return ApiError(422, "VALIDATION_ERROR", message)
