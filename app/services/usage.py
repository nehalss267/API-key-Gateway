from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import ApiKey, UsageEvent


async def daily_counts(
    session: AsyncSession, organization_id: UUID, start: datetime, end: datetime
) -> dict[date, int]:
    day_column = func.date(UsageEvent.served_at)
    rows = (
        await session.execute(
            select(day_column, func.count())
            .where(
                UsageEvent.organization_id == organization_id,
                UsageEvent.served_at >= start,
                UsageEvent.served_at < end,
            )
            .group_by(day_column)
            .order_by(day_column)
        )
    ).all()
    return {row[0]: int(row[1]) for row in rows}


async def by_key_counts(
    session: AsyncSession, organization_id: UUID, start: datetime, end: datetime
) -> list[tuple[str, int]]:
    rows = (
        await session.execute(
            select(ApiKey.public_key_id, func.count())
            .join(UsageEvent, UsageEvent.api_key_id == ApiKey.id)
            .where(
                UsageEvent.organization_id == organization_id,
                UsageEvent.served_at >= start,
                UsageEvent.served_at < end,
            )
            .group_by(ApiKey.public_key_id)
            .order_by(ApiKey.public_key_id)
        )
    ).all()
    return [(row[0], int(row[1])) for row in rows]
