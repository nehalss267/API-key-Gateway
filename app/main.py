from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import routes_admin, routes_health, routes_metrics, routes_quote, routes_usage
from app.core import metrics
from app.core.errors import ApiError
from app.core.logging import configure_logging
from app.core.redis_client import close_redis
from app.core.request_context import current_request_id, request_id_ctx, sanitize_request_id

configure_logging()
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await close_redis()


app = FastAPI(title="API Key Gateway", version="0.1.0", lifespan=lifespan)

app.include_router(routes_health.router)
app.include_router(routes_metrics.router)
app.include_router(routes_quote.router)
app.include_router(routes_usage.router)
app.include_router(routes_admin.router)


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else request.url.path


@app.middleware("http")
async def request_id_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = sanitize_request_id(request.headers.get("x-request-id"))
    token = request_id_ctx.set(request_id)
    try:
        response = await call_next(request)
    except Exception:
        metrics.record_request(request.method, _route_template(request), 500)
        raise
    finally:
        request_id_ctx.reset(token)
    response.headers["X-Request-Id"] = request_id
    metrics.record_request(request.method, _route_template(request), response.status_code)
    return response


def _error_response(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    request_id = current_request_id()
    body = {"error": {"code": code, "message": message}, "request_id": request_id}
    merged = dict(headers or {})
    merged.setdefault("X-Request-Id", request_id)
    return JSONResponse(status_code=status_code, content=body, headers=merged)


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    request_id = current_request_id()
    error: dict[str, object] = {"code": exc.code, "message": exc.message}
    if exc.retry_after_seconds is not None:
        error["retry_after_seconds"] = exc.retry_after_seconds
    error.update(exc.extra)
    body = {"error": error, "request_id": request_id}
    headers = dict(exc.headers)
    headers.setdefault("X-Request-Id", request_id)
    return JSONResponse(status_code=exc.status_code, content=body, headers=headers)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return _error_response(
        422, "VALIDATION_ERROR", "The request payload or parameters are invalid."
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code_by_status = {401: "INVALID_API_KEY", 403: "FORBIDDEN", 404: "NOT_FOUND"}
    code = code_by_status.get(exc.status_code, "INTERNAL_ERROR")
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return _error_response(exc.status_code, code, detail)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error request_id=%s", current_request_id())
    return _error_response(500, "INTERNAL_ERROR", "An unexpected server error occurred.")
