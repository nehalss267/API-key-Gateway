from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import OperatorDep, RedisDep, SessionDep
from app.config import get_settings
from app.core.errors import not_found, validation_error
from app.core.security import digest_secret, generate_key
from app.models.models import (
    ACTIVE,
    EXPIRED,
    REVOKED,
    ApiKey,
    AuditEvent,
    Organization,
    Plan,
)
from app.schemas.admin import (
    AssignPlanRequest,
    KeyCreate,
    KeyCreated,
    KeyList,
    KeyOut,
    OrganizationCreate,
    OrganizationList,
    OrganizationOut,
    OrganizationUpdate,
    OrganizationWithPlanOut,
    PlanCreate,
    PlanList,
    PlanOut,
    PlanUpdate,
    RevokeRequest,
    RevokeResult,
    RotateRequest,
    RotateResult,
)
from app.services import auth_cache
from app.services.periods import utcnow

router = APIRouter(prefix="/admin")

LimitQuery = Query(default=50, ge=1, le=200)
CursorQuery = Query(default=None)


def _parse_uuid(value: str, label: str = "identifier") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise validation_error(f"Invalid {label}.") from exc


def _encode_cursor(value: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(str(value).encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str | None) -> uuid.UUID | None:
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        return uuid.UUID(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise validation_error("Invalid pagination cursor.") from exc


async def _audit(
    session: AsyncSession,
    *,
    actor: str,
    action: str,
    organization_id: uuid.UUID | None = None,
    target_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditEvent(
            actor=actor,
            action=action,
            organization_id=organization_id,
            target_id=target_id,
            event_metadata=metadata,
        )
    )


async def _get_organization(session: AsyncSession, org_id: uuid.UUID) -> Organization:
    organization = (
        await session.execute(
            select(Organization)
            .where(Organization.id == org_id)
            .options(selectinload(Organization.plan))
        )
    ).scalar_one_or_none()
    if organization is None:
        raise not_found("Unknown organization.")
    return organization


async def _get_plan(session: AsyncSession, plan_id: uuid.UUID) -> Plan:
    plan = (await session.execute(select(Plan).where(Plan.id == plan_id))).scalar_one_or_none()
    if plan is None:
        raise not_found("Unknown plan.")
    return plan


async def _get_key(session: AsyncSession, key_id: str) -> ApiKey:
    key = (
        await session.execute(select(ApiKey).where(ApiKey.public_key_id == key_id))
    ).scalar_one_or_none()
    if key is None:
        raise not_found("Unknown key.")
    return key


def _effective_status(key: ApiKey, now: datetime) -> str:
    if key.status == REVOKED or key.revoked_at is not None:
        return REVOKED
    if key.expires_at is not None and key.expires_at <= now:
        return EXPIRED
    if key.overlap_expires_at is not None and key.overlap_expires_at <= now:
        return EXPIRED
    return key.status


def _key_out(key: ApiKey, now: datetime) -> KeyOut:
    return KeyOut(
        key_id=key.public_key_id,
        display_prefix=key.display_prefix,
        organization_id=key.organization_id,
        status=_effective_status(key, now),
        created_at=key.created_at,
        expires_at=key.expires_at,
        revoked_at=key.revoked_at,
        overlap_expires_at=key.overlap_expires_at,
        rotated_from_key_id=key.rotated_from_key_id,
        last_used_at=key.last_used_at,
    )


# --------------------------------------------------------------------------- plans


@router.post("/plans", response_model=PlanOut, status_code=201)
async def create_plan(payload: PlanCreate, session: SessionDep, actor: OperatorDep) -> PlanOut:
    plan = Plan(
        name=payload.name,
        short_window_limit=payload.short_window_limit,
        short_window_seconds=payload.short_window_seconds,
        monthly_allowance=payload.monthly_allowance,
        is_active=payload.is_active,
    )
    session.add(plan)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise validation_error("A plan with this name already exists.") from exc
    await _audit(
        session,
        actor=actor,
        action="plan.created",
        target_id=str(plan.id),
        metadata={"name": plan.name},
    )
    await session.commit()
    return PlanOut.model_validate(plan)


@router.get("/plans", response_model=PlanList)
async def list_plans(
    session: SessionDep,
    actor: OperatorDep,
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
) -> PlanList:
    stmt = select(Plan).order_by(Plan.id).limit(limit + 1)
    after = _decode_cursor(cursor)
    if after is not None:
        stmt = stmt.where(Plan.id > after)
    rows = list((await session.execute(stmt)).scalars().all())
    next_cursor = _encode_cursor(rows[limit - 1].id) if len(rows) > limit else None
    return PlanList(
        items=[PlanOut.model_validate(row) for row in rows[:limit]], next_cursor=next_cursor
    )


@router.get("/plans/{plan_id}", response_model=PlanOut)
async def get_plan(plan_id: str, session: SessionDep, actor: OperatorDep) -> PlanOut:
    return PlanOut.model_validate(await _get_plan(session, _parse_uuid(plan_id, "plan id")))


@router.patch("/plans/{plan_id}", response_model=PlanOut)
async def update_plan(
    plan_id: str,
    payload: PlanUpdate,
    session: SessionDep,
    redis: RedisDep,
    actor: OperatorDep,
) -> PlanOut:
    plan = await _get_plan(session, _parse_uuid(plan_id, "plan id"))
    data = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    for field, value in data.items():
        setattr(plan, field, value)
    await _audit(
        session,
        actor=actor,
        action="plan.updated",
        target_id=str(plan.id),
        metadata={"fields": sorted(data)},
    )
    await session.commit()
    await session.refresh(plan)
    await auth_cache.invalidate_plan_keys(session, redis, plan.id)
    return PlanOut.model_validate(plan)


# --------------------------------------------------------------- organizations


@router.post("/organizations", response_model=OrganizationOut, status_code=201)
async def create_organization(
    payload: OrganizationCreate, session: SessionDep, actor: OperatorDep
) -> OrganizationOut:
    plan = await _get_plan(session, payload.plan_id)
    if not plan.is_active:
        raise validation_error("The selected plan is not active.")
    organization = Organization(name=payload.name, status=ACTIVE, plan_id=plan.id)
    session.add(organization)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise validation_error("An organization with this name already exists.") from exc
    await _audit(
        session,
        actor=actor,
        action="organization.created",
        organization_id=organization.id,
        target_id=str(organization.id),
        metadata={"name": organization.name, "plan_id": str(plan.id)},
    )
    await session.commit()
    return OrganizationOut.model_validate(organization)


@router.get("/organizations", response_model=OrganizationList)
async def list_organizations(
    session: SessionDep,
    actor: OperatorDep,
    status: str | None = Query(default=None),
    plan_id: str | None = Query(default=None),
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
) -> OrganizationList:
    stmt = select(Organization).order_by(Organization.id).limit(limit + 1)
    if status is not None:
        if status not in (ACTIVE, "disabled"):
            raise validation_error("Invalid status filter.")
        stmt = stmt.where(Organization.status == status)
    if plan_id is not None:
        stmt = stmt.where(Organization.plan_id == _parse_uuid(plan_id, "plan id"))
    after = _decode_cursor(cursor)
    if after is not None:
        stmt = stmt.where(Organization.id > after)
    rows = list((await session.execute(stmt)).scalars().all())
    next_cursor = _encode_cursor(rows[limit - 1].id) if len(rows) > limit else None
    return OrganizationList(
        items=[OrganizationOut.model_validate(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get("/organizations/{org_id}", response_model=OrganizationWithPlanOut)
async def get_organization(
    org_id: str, session: SessionDep, actor: OperatorDep
) -> OrganizationWithPlanOut:
    return OrganizationWithPlanOut.model_validate(
        await _get_organization(session, _parse_uuid(org_id, "organization id"))
    )


@router.patch("/organizations/{org_id}", response_model=OrganizationOut)
async def update_organization(
    org_id: str,
    payload: OrganizationUpdate,
    session: SessionDep,
    redis: RedisDep,
    actor: OperatorDep,
) -> OrganizationOut:
    organization = await _get_organization(session, _parse_uuid(org_id, "organization id"))
    data = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    for field, value in data.items():
        setattr(organization, field, value)
    await _audit(
        session,
        actor=actor,
        action="organization.updated",
        organization_id=organization.id,
        target_id=str(organization.id),
        metadata={"fields": sorted(data)},
    )
    await session.commit()
    await session.refresh(organization)
    await auth_cache.invalidate_organization_keys(session, redis, organization.id)
    return OrganizationOut.model_validate(organization)


@router.put("/organizations/{org_id}/plan", response_model=OrganizationWithPlanOut)
async def assign_plan(
    org_id: str,
    payload: AssignPlanRequest,
    session: SessionDep,
    redis: RedisDep,
    actor: OperatorDep,
) -> OrganizationWithPlanOut:
    organization = await _get_organization(session, _parse_uuid(org_id, "organization id"))
    plan = await _get_plan(session, payload.plan_id)
    if not plan.is_active:
        raise validation_error("The selected plan is not active.")
    previous_plan_id = organization.plan_id
    organization.plan_id = plan.id
    await session.flush()
    await _audit(
        session,
        actor=actor,
        action="organization.plan_changed",
        organization_id=organization.id,
        target_id=str(organization.id),
        metadata={"from_plan_id": str(previous_plan_id), "to_plan_id": str(plan.id)},
    )
    await session.commit()
    refreshed = await _get_organization(session, organization.id)
    await auth_cache.invalidate_organization_keys(session, redis, organization.id)
    return OrganizationWithPlanOut.model_validate(refreshed)


# ------------------------------------------------------------------------- keys


@router.post("/organizations/{org_id}/keys", response_model=KeyCreated, status_code=201)
async def create_key(
    org_id: str,
    session: SessionDep,
    actor: OperatorDep,
    payload: KeyCreate | None = None,
) -> KeyCreated:
    organization = await _get_organization(session, _parse_uuid(org_id, "organization id"))
    generated = generate_key()
    settings = get_settings()
    key = ApiKey(
        public_key_id=generated.public_key_id,
        display_prefix=generated.display_prefix,
        organization_id=organization.id,
        secret_digest=digest_secret(generated.secret, settings.api_key_pepper),
        status=ACTIVE,
        expires_at=payload.expires_at if payload else None,
    )
    session.add(key)
    await session.flush()
    await _audit(
        session,
        actor=actor,
        action="key.created",
        organization_id=organization.id,
        target_id=generated.public_key_id,
        metadata={"expires_at": key.expires_at.isoformat() if key.expires_at else None},
    )
    await session.commit()
    return KeyCreated(
        key=generated.credential,
        key_id=generated.public_key_id,
        display_prefix=generated.display_prefix,
        organization_id=organization.id,
        status=ACTIVE,
        expires_at=key.expires_at,
        created_at=key.created_at,
    )


@router.get("/organizations/{org_id}/keys", response_model=KeyList)
async def list_keys(
    org_id: str,
    session: SessionDep,
    actor: OperatorDep,
    limit: int = LimitQuery,
    cursor: str | None = CursorQuery,
) -> KeyList:
    organization = await _get_organization(session, _parse_uuid(org_id, "organization id"))
    stmt = (
        select(ApiKey)
        .where(ApiKey.organization_id == organization.id)
        .order_by(ApiKey.id)
        .limit(limit + 1)
    )
    after = _decode_cursor(cursor)
    if after is not None:
        stmt = stmt.where(ApiKey.id > after)
    rows = list((await session.execute(stmt)).scalars().all())
    now = utcnow()
    next_cursor = _encode_cursor(rows[limit - 1].id) if len(rows) > limit else None
    return KeyList(items=[_key_out(row, now) for row in rows[:limit]], next_cursor=next_cursor)


@router.get("/keys/{key_id}", response_model=KeyOut)
async def get_key(key_id: str, session: SessionDep, actor: OperatorDep) -> KeyOut:
    return _key_out(await _get_key(session, key_id), utcnow())


@router.post("/keys/{key_id}/rotate", response_model=RotateResult)
async def rotate_key(
    key_id: str,
    session: SessionDep,
    redis: RedisDep,
    actor: OperatorDep,
    payload: RotateRequest | None = None,
) -> RotateResult:
    old_key = await _get_key(session, key_id)
    now = utcnow()
    if _effective_status(old_key, now) != ACTIVE:
        raise validation_error("Only an active key can be rotated.")

    settings = get_settings()
    overlap_seconds = (
        payload.overlap_seconds
        if payload is not None and payload.overlap_seconds is not None
        else settings.key_rotation_overlap_seconds
    )
    overlap_expires_at = now + timedelta(seconds=overlap_seconds)

    generated = generate_key()
    new_key = ApiKey(
        public_key_id=generated.public_key_id,
        display_prefix=generated.display_prefix,
        organization_id=old_key.organization_id,
        secret_digest=digest_secret(generated.secret, settings.api_key_pepper),
        status=ACTIVE,
        expires_at=None,
        rotated_from_key_id=old_key.id,
    )
    session.add(new_key)

    if overlap_seconds <= 0:
        old_key.status = REVOKED
        old_key.revoked_at = now
        old_key.overlap_expires_at = now
    else:
        old_key.overlap_expires_at = overlap_expires_at

    await session.flush()
    await _audit(
        session,
        actor=actor,
        action="key.rotated",
        organization_id=old_key.organization_id,
        target_id=generated.public_key_id,
        metadata={
            "old_key_id": old_key.public_key_id,
            "overlap_seconds": overlap_seconds,
        },
    )
    await session.commit()
    await auth_cache.invalidate_public_key(redis, old_key.public_key_id)
    return RotateResult(
        new_key=generated.credential,
        new_key_id=generated.public_key_id,
        old_key_id=old_key.public_key_id,
        old_key_overlap_expires_at=overlap_expires_at,
    )


@router.delete("/keys/{key_id}", response_model=RevokeResult)
async def revoke_key(
    key_id: str,
    session: SessionDep,
    redis: RedisDep,
    actor: OperatorDep,
    payload: RevokeRequest | None = None,
) -> RevokeResult:
    key = await _get_key(session, key_id)
    now = utcnow()
    if key.status != REVOKED:
        key.status = REVOKED
        key.revoked_at = now
        key.overlap_expires_at = None
        await _audit(
            session,
            actor=actor,
            action="key.revoked",
            organization_id=key.organization_id,
            target_id=key.public_key_id,
            metadata={"reason": payload.reason if payload else None},
        )
        await session.commit()
        await auth_cache.invalidate_public_key(redis, key.public_key_id)
    return RevokeResult(
        key_id=key.public_key_id,
        status=REVOKED,
        revoked_at=key.revoked_at or now,
    )
