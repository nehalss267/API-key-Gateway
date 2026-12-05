from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.models import ApiKey


@dataclass(frozen=True)
class CachedAuth:
    key_id: UUID
    public_key_id: str
    secret_digest: str
    status: str
    revoked_at: str | None
    expires_at: str | None
    overlap_expires_at: str | None
    organization_id: UUID
    organization_status: str
    plan_id: UUID
    plan_is_active: bool
    short_window_limit: int
    short_window_seconds: int
    monthly_allowance: int


def _cache_key(public_key_id: str) -> str:
    return f"auth:key:{public_key_id}"


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value)


def serialize(auth: CachedAuth) -> str:
    return json.dumps(
        {
            "key_id": str(auth.key_id),
            "public_key_id": auth.public_key_id,
            "secret_digest": auth.secret_digest,
            "status": auth.status,
            "revoked_at": auth.revoked_at,
            "expires_at": auth.expires_at,
            "overlap_expires_at": auth.overlap_expires_at,
            "organization_id": str(auth.organization_id),
            "organization_status": auth.organization_status,
            "plan_id": str(auth.plan_id),
            "plan_is_active": auth.plan_is_active,
            "short_window_limit": auth.short_window_limit,
            "short_window_seconds": auth.short_window_seconds,
            "monthly_allowance": auth.monthly_allowance,
        },
        separators=(",", ":"),
    )


def deserialize(raw: str) -> CachedAuth:
    data: dict[str, Any] = json.loads(raw)
    return CachedAuth(
        key_id=UUID(data["key_id"]),
        public_key_id=data["public_key_id"],
        secret_digest=data["secret_digest"],
        status=data["status"],
        revoked_at=data.get("revoked_at"),
        expires_at=data.get("expires_at"),
        overlap_expires_at=data.get("overlap_expires_at"),
        organization_id=UUID(data["organization_id"]),
        organization_status=data["organization_status"],
        plan_id=UUID(data["plan_id"]),
        plan_is_active=bool(data["plan_is_active"]),
        short_window_limit=int(data["short_window_limit"]),
        short_window_seconds=int(data["short_window_seconds"]),
        monthly_allowance=int(data["monthly_allowance"]),
    )


def from_models(api_key: ApiKey) -> CachedAuth:
    org = api_key.organization
    plan = org.plan
    return CachedAuth(
        key_id=api_key.id,
        public_key_id=api_key.public_key_id,
        secret_digest=api_key.secret_digest,
        status=api_key.status,
        revoked_at=_dt(api_key.revoked_at),
        expires_at=_dt(api_key.expires_at),
        overlap_expires_at=_dt(api_key.overlap_expires_at),
        organization_id=org.id,
        organization_status=org.status,
        plan_id=plan.id,
        plan_is_active=plan.is_active,
        short_window_limit=plan.short_window_limit,
        short_window_seconds=plan.short_window_seconds,
        monthly_allowance=plan.monthly_allowance,
    )


def parse_cached_datetimes(
    auth: CachedAuth,
) -> tuple[datetime | None, datetime | None, datetime | None]:
    return (
        _parse_dt(auth.revoked_at),
        _parse_dt(auth.expires_at),
        _parse_dt(auth.overlap_expires_at),
    )


async def get_cached(redis: Redis, public_key_id: str) -> CachedAuth | None:
    raw = await redis.get(_cache_key(public_key_id))
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return deserialize(raw)


async def set_cached(redis: Redis, auth: CachedAuth) -> None:
    ttl = max(get_settings().auth_cache_ttl_seconds, 1)
    await redis.set(_cache_key(auth.public_key_id), serialize(auth), ex=ttl)


async def invalidate_public_key(redis: Redis, public_key_id: str) -> None:
    await redis.delete(_cache_key(public_key_id))


async def invalidate_public_keys(redis: Redis, public_key_ids: list[str]) -> None:
    if public_key_ids:
        await redis.delete(*(_cache_key(key_id) for key_id in public_key_ids))


async def invalidate_organization_keys(
    session: AsyncSession, redis: Redis, organization_id: UUID
) -> None:
    rows = (
        await session.execute(
            select(ApiKey.public_key_id).where(ApiKey.organization_id == organization_id)
        )
    ).all()
    await invalidate_public_keys(redis, [row[0] for row in rows])


async def invalidate_plan_keys(session: AsyncSession, redis: Redis, plan_id: UUID) -> None:
    from app.models.models import Organization  # local import to avoid cycles

    rows = (
        await session.execute(
            select(ApiKey.public_key_id)
            .join(Organization, Organization.id == ApiKey.organization_id)
            .where(Organization.plan_id == plan_id)
        )
    ).all()
    await invalidate_public_keys(redis, [row[0] for row in rows])
