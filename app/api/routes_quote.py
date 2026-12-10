from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import RedisDep, SessionDep
from app.api.headers import monthly_quota_headers, rate_limit_headers, seconds_until
from app.config import get_settings
from app.core import metrics
from app.core.errors import ApiError
from app.core.request_context import current_request_id
from app.schemas.usage import QuoteData, QuoteResponse
from app.services import idempotency
from app.services.auth import authenticate_fast, extract_credential
from app.services.periods import month_bounds, period_month, utcnow
from app.services.quota import get_monthly_used, reserve_monthly_usage
from app.services.rate_limit import consume_token

logger = logging.getLogger("app.limiter")
router = APIRouter()


def _idempotency_conflict(message: str) -> ApiError:
    return ApiError(409, "IDEMPOTENCY_CONFLICT", message)


def _limiter_unavailable(exc: Exception) -> ApiError:
    logger.warning("enforcement dependency unavailable: %s", type(exc).__name__)
    return ApiError(
        503,
        "LIMITER_UNAVAILABLE",
        "Access control is temporarily unavailable. Retry later.",
        retry_after_seconds=5,
        headers={"Retry-After": "5"},
    )


def _record_decision(decision: str, started: float) -> float:
    elapsed_ms = (time.perf_counter() - started) * 1000
    metrics.observe_limiter_ms(elapsed_ms)
    metrics.record_decision(decision)
    return elapsed_ms


@router.get("/v1/quote", response_model=QuoteResponse)
async def get_quote(
    request: Request, response: Response, session: SessionDep, redis: RedisDep
) -> Response | QuoteResponse:
    started = time.perf_counter()
    request_id = current_request_id()
    now = utcnow()
    _, month_end = month_bounds(now)
    period = period_month(now)

    credential = extract_credential(request)
    try:
        ctx = await authenticate_fast(session, redis, credential)
    except (SQLAlchemyError, RedisError) as exc:
        _record_decision("limiter_unavailable", started)
        raise _limiter_unavailable(exc) from exc

    idem_key = request.headers.get("idempotency-key")
    record = None
    if idem_key:
        request_fingerprint = idempotency.fingerprint(
            request.method, request.url.path, request.url.query
        )
        existing = await idempotency.find_record(session, ctx.organization_id, idem_key)
        if existing is not None:
            if existing.request_fingerprint != request_fingerprint:
                raise _idempotency_conflict(
                    "This idempotency key was already used for a different request."
                )
            if existing.status == idempotency.IN_PROGRESS:
                if existing.expires_at > now:
                    raise _idempotency_conflict(
                        "A request with this idempotency key is still in progress; retry shortly."
                    )
                await idempotency.abort_record(session, existing)
            elif existing.response_body is not None:
                return JSONResponse(
                    status_code=existing.response_status or 200,
                    content=existing.response_body,
                )
        record = await idempotency.start_record(
            session,
            organization_id=ctx.organization_id,
            key=idem_key,
            request_fingerprint=request_fingerprint,
            expires_at=idempotency.retention_expiry(now, get_settings().idempotency_ttl_seconds),
        )
        if record is None:
            raise _idempotency_conflict(
                "A request with this idempotency key is already in progress; retry shortly."
            )

    try:
        rate = await consume_token(
            redis,
            str(ctx.organization_id),
            ctx.short_window_limit,
            ctx.short_window_seconds,
        )
    except RedisError as exc:
        if record is not None:
            await idempotency.abort_record(session, record)
        _record_decision("limiter_unavailable", started)
        raise _limiter_unavailable(exc) from exc

    rate_headers = rate_limit_headers(rate.limit, rate.remaining, rate.reset_at_epoch)
    monthly_headers = monthly_quota_headers(ctx.monthly_allowance, ctx.monthly_allowance, month_end)

    if not rate.allowed:
        used = await get_monthly_used(session, ctx.organization_id, period)
        monthly_exhausted = used >= ctx.monthly_allowance
        if record is not None:
            await idempotency.abort_record(session, record)
        if monthly_exhausted:
            retry = seconds_until(month_end, now)
            headers = {
                **rate_headers,
                **monthly_quota_headers(ctx.monthly_allowance, 0, month_end),
                "Retry-After": str(retry),
            }
            _record_decision("monthly_quota_exceeded", started)
            raise ApiError(
                429,
                "MONTHLY_QUOTA_EXCEEDED",
                "Both the short-term limit and the monthly allowance are exhausted.",
                retry_after_seconds=retry,
                headers=headers,
                extra={
                    "reset_at": month_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "limit": {"monthly_allowance": ctx.monthly_allowance},
                },
            )
        headers = {**rate_headers, **monthly_headers, "Retry-After": str(rate.retry_after_seconds)}
        _record_decision("rate_limited", started)
        raise ApiError(
            429,
            "RATE_LIMIT_EXCEEDED",
            "The organization's short-term request limit has been reached.",
            retry_after_seconds=rate.retry_after_seconds,
            headers=headers,
            extra={
                "limit": {
                    "short_window_limit": ctx.short_window_limit,
                    "short_window_seconds": ctx.short_window_seconds,
                }
            },
        )

    try:
        reservation = await reserve_monthly_usage(
            session,
            organization_id=ctx.organization_id,
            api_key_id=ctx.api_key_id,
            plan_id=ctx.plan_id,
            period=period,
            allowance=ctx.monthly_allowance,
            short_window_limit=ctx.short_window_limit,
            short_window_seconds=ctx.short_window_seconds,
            request_id=request_id,
            served_at=now,
            endpoint="/v1/quote",
        )
    except SQLAlchemyError as exc:
        if record is not None:
            await idempotency.abort_record(session, record)
        _record_decision("limiter_unavailable", started)
        raise _limiter_unavailable(exc) from exc

    if not reservation.allowed:
        if record is not None:
            await idempotency.abort_record(session, record)
        _record_decision("monthly_quota_exceeded", started)
        retry = seconds_until(month_end, now)
        headers = {
            **rate_headers,
            **monthly_quota_headers(ctx.monthly_allowance, 0, month_end),
            "Retry-After": str(retry),
        }
        raise ApiError(
            429,
            "MONTHLY_QUOTA_EXCEEDED",
            "The organization's monthly request allowance is exhausted.",
            retry_after_seconds=retry,
            headers=headers,
            extra={
                "reset_at": month_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "limit": {"monthly_allowance": ctx.monthly_allowance},
            },
        )

    remaining = max(ctx.monthly_allowance - reservation.used, 0)
    response.headers.update(rate_headers)
    response.headers.update(monthly_quota_headers(ctx.monthly_allowance, remaining, month_end))

    body = QuoteResponse(
        data=QuoteData(
            symbol="ACME",
            price=123.45,
            currency="USD",
            as_of=now,
        ),
        request_id=request_id,
    )
    if record is not None:
        await idempotency.complete_record(
            session,
            record,
            response_status=200,
            response_body=body.model_dump(mode="json"),
            request_id=request_id,
        )

    limiter_ms = _record_decision("allowed", started)
    response.headers["Server-Timing"] = f"limiter;dur={limiter_ms:.3f}"
    logger.info(
        "limiter_decision request_id=%s org_id=%s allowed=true limiter_ms=%.3f",
        request_id,
        ctx.organization_id,
        limiter_ms,
    )
    return body
