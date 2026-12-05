from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.core.errors import forbidden, invalid_api_key, organization_disabled
from app.core.security import InvalidKeyFormat, constant_time_equals, parse_key, verify_secret
from app.models.models import ACTIVE, ApiKey, Organization, Plan
from app.services import auth_cache
from app.services.periods import utcnow


@dataclass(frozen=True)
class AuthIdentity:
    api_key_id: UUID
    organization_id: UUID
    plan_id: UUID
    short_window_limit: int
    short_window_seconds: int
    monthly_allowance: int


@dataclass(frozen=True)
class AuthContext:
    api_key: ApiKey
    organization: Organization
    plan: Plan


def extract_credential(request: Request) -> str:
    authorization = request.headers.get("authorization")
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise invalid_api_key("The Authorization header must use the Bearer scheme.")
        return token.strip()
    header_key = request.headers.get("x-api-key")
    if header_key:
        return header_key.strip()
    raise invalid_api_key("No API key was supplied.")


def is_key_expired(
    *,
    status: str,
    revoked_at: datetime | None,
    expires_at: datetime | None,
    overlap: datetime | None,
) -> bool:
    now = utcnow()
    if status != ACTIVE or revoked_at is not None:
        return True
    if expires_at is not None and expires_at <= now:
        return True
    return overlap is not None and overlap <= now


async def authenticate(session: AsyncSession, credential: str) -> AuthContext:
    settings = get_settings()
    try:
        public_key_id, secret = parse_key(credential)
    except InvalidKeyFormat as exc:
        raise invalid_api_key() from exc

    api_key = (
        await session.execute(
            select(ApiKey)
            .where(ApiKey.public_key_id == public_key_id)
            .options(selectinload(ApiKey.organization).selectinload(Organization.plan))
        )
    ).scalar_one_or_none()

    if api_key is None or not verify_secret(secret, settings.api_key_pepper, api_key.secret_digest):
        raise invalid_api_key()
    if is_key_expired(
        status=api_key.status,
        revoked_at=api_key.revoked_at,
        expires_at=api_key.expires_at,
        overlap=api_key.overlap_expires_at,
    ):
        raise invalid_api_key()
    if api_key.organization.status != ACTIVE or not api_key.organization.plan.is_active:
        raise organization_disabled()

    return AuthContext(
        api_key=api_key, organization=api_key.organization, plan=api_key.organization.plan
    )


def _identity_from_cache(cached: auth_cache.CachedAuth) -> AuthIdentity:
    return AuthIdentity(
        api_key_id=cached.key_id,
        organization_id=cached.organization_id,
        plan_id=cached.plan_id,
        short_window_limit=cached.short_window_limit,
        short_window_seconds=cached.short_window_seconds,
        monthly_allowance=cached.monthly_allowance,
    )


async def authenticate_fast(session: AsyncSession, redis: Redis, credential: str) -> AuthIdentity:
    settings = get_settings()
    try:
        public_key_id, secret = parse_key(credential)
    except InvalidKeyFormat as exc:
        raise invalid_api_key() from exc

    cached = await auth_cache.get_cached(redis, public_key_id)
    if cached is not None:
        if not verify_secret(secret, settings.api_key_pepper, cached.secret_digest):
            raise invalid_api_key()
        revoked_at, expires_at, overlap = auth_cache.parse_cached_datetimes(cached)
        if is_key_expired(
            status=cached.status,
            revoked_at=revoked_at,
            expires_at=expires_at,
            overlap=overlap,
        ):
            raise invalid_api_key()
        if cached.organization_status != ACTIVE or not cached.plan_is_active:
            raise organization_disabled()
        return _identity_from_cache(cached)

    api_key = (
        await session.execute(
            select(ApiKey)
            .where(ApiKey.public_key_id == public_key_id)
            .options(selectinload(ApiKey.organization).selectinload(Organization.plan))
        )
    ).scalar_one_or_none()

    if api_key is None or not verify_secret(secret, settings.api_key_pepper, api_key.secret_digest):
        raise invalid_api_key()
    if is_key_expired(
        status=api_key.status,
        revoked_at=api_key.revoked_at,
        expires_at=api_key.expires_at,
        overlap=api_key.overlap_expires_at,
    ):
        raise invalid_api_key()
    if api_key.organization.status != ACTIVE or not api_key.organization.plan.is_active:
        raise organization_disabled()

    cached_auth = auth_cache.from_models(api_key)
    await auth_cache.set_cached(redis, cached_auth)
    return _identity_from_cache(cached_auth)


def require_operator(request: Request) -> str:
    settings = get_settings()
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise forbidden("Operator authentication is required.")
    if not constant_time_equals(token.strip(), settings.operator_token):
        raise forbidden("Operator authentication failed.")
    return "operator"
