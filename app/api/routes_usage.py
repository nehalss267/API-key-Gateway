from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import SessionDep
from app.api.headers import monthly_quota_headers
from app.core.errors import ApiError, not_found, validation_error
from app.core.request_context import current_request_id
from app.models.models import Organization
from app.schemas.admin import PlanSummary
from app.schemas.usage import (
    AdminUsageResponse,
    DailyUsage,
    KeyUsage,
    Period,
    UsageResponse,
)
from app.services.auth import authenticate, extract_credential
from app.services.periods import month_bounds, period_month, utcnow
from app.services.quota import get_monthly_used
from app.services.usage import by_key_counts, daily_counts

router = APIRouter()

FromQuery = Annotated[datetime | None, Query(alias="from")]
ToQuery = Annotated[datetime | None, Query()]
BucketQuery = Annotated[Literal["day"], Query()]


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _resolve_range(
    from_value: datetime | None, to_value: datetime | None, now: datetime
) -> tuple[datetime, datetime, datetime, datetime]:
    month_start, month_end = month_bounds(now)
    start = _as_utc(from_value) if from_value is not None else month_start
    end = _as_utc(to_value) if to_value is not None else now
    if start < month_start or start >= month_end:
        raise validation_error("'from' must fall within the current UTC month.")
    if end <= start:
        raise validation_error("'to' must be after 'from'.")
    if end > month_end:
        end = month_end
    return start, end, month_start, month_end


def _daily(start: datetime, end: datetime, counts: dict[date, int]) -> list[DailyUsage]:
    return [
        DailyUsage(date=day.isoformat(), requests=count)
        for day, count in sorted(counts.items())
        if start.date() <= day <= end.date()
    ]


@router.get("/usage", response_model=UsageResponse)
async def get_usage(
    request: Request,
    response: Response,
    session: SessionDep,
    from_: FromQuery = None,
    to: ToQuery = None,
    bucket: BucketQuery = "day",
) -> UsageResponse:
    credential = extract_credential(request)
    ctx = await authenticate(session, credential)
    now = utcnow()
    start, end, month_start, month_end = _resolve_range(from_, to, now)
    period = period_month(now)
    used = await get_monthly_used(session, ctx.organization.id, period)
    counts = await daily_counts(session, ctx.organization.id, start, end)
    remaining = max(ctx.plan.monthly_allowance - used, 0)

    response.headers.update(monthly_quota_headers(ctx.plan.monthly_allowance, remaining, month_end))
    return UsageResponse(
        organization_id=ctx.organization.id,
        period=Period(start=month_start, end=month_end),
        plan=PlanSummary(
            id=ctx.plan.id,
            name=ctx.plan.name,
            short_window_limit=ctx.plan.short_window_limit,
            short_window_seconds=ctx.plan.short_window_seconds,
            monthly_allowance=ctx.plan.monthly_allowance,
        ),
        used=used,
        remaining=remaining,
        daily=_daily(start, end, counts),
        request_id=current_request_id(),
    )


@router.get("/admin/organizations/{org_id}/usage", response_model=AdminUsageResponse)
async def get_organization_usage(
    request: Request,
    response: Response,
    session: SessionDep,
    org_id: str,
    from_: FromQuery = None,
    to: ToQuery = None,
    bucket: BucketQuery = "day",
) -> AdminUsageResponse:
    organization = (
        await session.execute(
            select(Organization)
            .where(Organization.id == _parse_uuid(org_id))
            .options(selectinload(Organization.plan))
        )
    ).scalar_one_or_none()
    if organization is None:
        raise not_found("Unknown organization.")

    now = utcnow()
    start, end, month_start, month_end = _resolve_range(from_, to, now)
    period = period_month(now)
    used = await get_monthly_used(session, organization.id, period)
    counts = await daily_counts(session, organization.id, start, end)
    per_key = await by_key_counts(session, organization.id, start, end)
    allowance = organization.plan.monthly_allowance

    response.headers.update(monthly_quota_headers(allowance, max(allowance - used, 0), month_end))
    return AdminUsageResponse(
        organization_id=organization.id,
        period=Period(start=month_start, end=month_end),
        used=used,
        remaining=max(allowance - used, 0),
        monthly_allowance=allowance,
        daily=_daily(start, end, counts),
        by_key=[KeyUsage(key_id=key_id, requests=count) for key_id, count in per_key],
        request_id=current_request_id(),
    )


def _parse_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ApiError(422, "VALIDATION_ERROR", "Invalid organization identifier.") from exc
