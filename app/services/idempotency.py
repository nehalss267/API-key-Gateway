from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import idempotency_fingerprint
from app.models.models import IdempotencyRecord

IN_PROGRESS = "in_progress"
COMPLETED = "completed"


def fingerprint(method: str, path: str, query: str) -> str:
    return idempotency_fingerprint(f"{method} {path}?{query}")


async def find_record(
    session: AsyncSession, organization_id: UUID, key: str
) -> IdempotencyRecord | None:
    return (
        await session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.organization_id == organization_id,
                IdempotencyRecord.idempotency_key == key,
            )
        )
    ).scalar_one_or_none()


async def start_record(
    session: AsyncSession,
    *,
    organization_id: UUID,
    key: str,
    request_fingerprint: str,
    expires_at: datetime,
) -> IdempotencyRecord | None:
    """Insert an in-progress record. Return None if one already exists (race)."""
    record = IdempotencyRecord(
        organization_id=organization_id,
        idempotency_key=key,
        request_fingerprint=request_fingerprint,
        status=IN_PROGRESS,
        expires_at=expires_at,
    )
    session.add(record)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    return record


async def complete_record(
    session: AsyncSession,
    record: IdempotencyRecord,
    *,
    response_status: int,
    response_body: dict[str, Any],
    request_id: str,
) -> None:
    record.status = COMPLETED
    record.response_status = response_status
    record.response_body = response_body
    record.request_id = request_id
    await session.commit()


async def abort_record(session: AsyncSession, record: IdempotencyRecord) -> None:
    await session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == record.id))
    await session.commit()


def retention_expiry(now: datetime, ttl_seconds: int) -> datetime:
    return now + timedelta(seconds=ttl_seconds)
