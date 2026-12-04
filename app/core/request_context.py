from __future__ import annotations

import secrets
from contextvars import ContextVar

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="")
limiter_ms_ctx: ContextVar[float] = ContextVar("limiter_ms", default=0.0)


def new_request_id() -> str:
    return f"req_{secrets.token_hex(12)}"


def sanitize_request_id(candidate: str | None) -> str:
    """Echo a client request id only when it is short and contains safe characters."""
    if not candidate or len(candidate) > 80:
        return new_request_id()
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
    if not set(candidate) <= allowed:
        return new_request_id()
    return candidate


def current_request_id() -> str:
    value = request_id_ctx.get()
    return value or new_request_id()
