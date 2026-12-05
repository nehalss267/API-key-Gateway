from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import MonthlyUsage


@dataclass(frozen=True)
class ReservationResult:
    allowed: bool
    used: int
    allowance: int
    retry_at: datetime | None


async def reserve_monthly_usage(
    session: AsyncSession,
    *,
    organization_id: UUID,
    api_key_id: UUID,
    plan_id: UUID,
    period: str,
    allowance: int,
    short_window_limit: int,
    short_window_seconds: int,
    request_id: str,
    served_at: datetime,
    endpoint: str,
) -> ReservationResult:
    """Atomically reserve one monthly unit and append a usage event.

    One conditional DML statement increments the monthly projection only when
    allowance remains; the usage event and key touch are part of the same
    statement/transaction. This removes the extra SELECT FOR UPDATE round trip.
    """
    if allowance <= 0:
        return ReservationResult(allowed=False, used=0, allowance=allowance, retry_at=None)

    event_id = uuid4()
    result = await session.execute(
        text(
            """
            WITH reserved AS (
                INSERT INTO monthly_usage (organization_id, period_month, used_count, updated_at)
                VALUES (:organization_id, :period, 1, now())
                ON CONFLICT (organization_id, period_month) DO UPDATE
                    SET used_count = monthly_usage.used_count + 1,
                        updated_at = now()
                    WHERE monthly_usage.used_count < :allowance
                RETURNING used_count
            ), event AS (
                INSERT INTO usage_events (
                    id, request_id, organization_id, api_key_id, endpoint,
                    served_at, period_month, plan_id, short_window_limit,
                    short_window_seconds, monthly_allowance
                )
                SELECT
                    :event_id, :request_id, :organization_id, :api_key_id, :endpoint,
                    :served_at, :period, :plan_id, :short_window_limit,
                    :short_window_seconds, :allowance
                FROM reserved
                RETURNING 1
            ), touched AS (
                UPDATE api_keys
                SET last_used_at = :served_at
                WHERE id = :api_key_id AND EXISTS (SELECT 1 FROM reserved)
                RETURNING 1
            )
            SELECT used_count FROM reserved
            """
        ),
        {
            "organization_id": organization_id,
            "period": period,
            "allowance": allowance,
            "event_id": event_id,
            "request_id": request_id,
            "api_key_id": api_key_id,
            "endpoint": endpoint,
            "served_at": served_at,
            "plan_id": plan_id,
            "short_window_limit": short_window_limit,
            "short_window_seconds": short_window_seconds,
        },
    )
    used = result.scalar_one_or_none()
    await session.commit()
    if used is None:
        return ReservationResult(allowed=False, used=allowance, allowance=allowance, retry_at=None)
    return ReservationResult(allowed=True, used=int(used), allowance=allowance, retry_at=None)


async def get_monthly_used(session: AsyncSession, organization_id: UUID, period: str) -> int:
    used = (
        await session.execute(
            select(MonthlyUsage.used_count).where(
                MonthlyUsage.organization_id == organization_id,
                MonthlyUsage.period_month == period,
            )
        )
    ).scalar_one_or_none()
    return int(used or 0)
