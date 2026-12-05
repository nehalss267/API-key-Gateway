from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer


def _serialize_utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


UTCDateTime = Annotated[datetime, PlainSerializer(_serialize_utc, return_type=str)]


class APIModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PlanCreate(APIModel):
    name: str = Field(min_length=1, max_length=100)
    short_window_limit: int = Field(gt=0)
    short_window_seconds: int = Field(gt=0)
    monthly_allowance: int = Field(ge=0)
    is_active: bool = True


class PlanUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    short_window_limit: int | None = Field(default=None, gt=0)
    short_window_seconds: int | None = Field(default=None, gt=0)
    monthly_allowance: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


class PlanOut(APIModel):
    id: UUID
    name: str
    short_window_limit: int
    short_window_seconds: int
    monthly_allowance: int
    is_active: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class PlanSummary(APIModel):
    id: UUID
    name: str
    short_window_limit: int
    short_window_seconds: int
    monthly_allowance: int


class OrganizationCreate(APIModel):
    name: str = Field(min_length=1, max_length=200)
    plan_id: UUID


class OrganizationUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["active", "disabled"] | None = None


class OrganizationOut(APIModel):
    id: UUID
    name: str
    status: str
    plan_id: UUID
    created_at: UTCDateTime
    updated_at: UTCDateTime


class OrganizationWithPlanOut(OrganizationOut):
    plan: PlanOut


class AssignPlanRequest(APIModel):
    plan_id: UUID


class KeyCreate(APIModel):
    expires_at: datetime | None = None


class KeyCreated(APIModel):
    key: str
    key_id: str
    display_prefix: str
    organization_id: UUID
    status: str
    expires_at: UTCDateTime | None
    created_at: UTCDateTime


class KeyOut(APIModel):
    key_id: str
    display_prefix: str
    organization_id: UUID
    status: str
    created_at: UTCDateTime
    expires_at: UTCDateTime | None
    revoked_at: UTCDateTime | None
    overlap_expires_at: UTCDateTime | None
    rotated_from_key_id: UUID | None
    last_used_at: UTCDateTime | None


class RotateRequest(APIModel):
    overlap_seconds: int | None = Field(default=None, ge=0)


class RotateResult(APIModel):
    new_key: str
    new_key_id: str
    old_key_id: str
    old_key_overlap_expires_at: UTCDateTime


class RevokeRequest(APIModel):
    reason: str | None = Field(default=None, max_length=500)


class RevokeResult(APIModel):
    key_id: str
    status: str
    revoked_at: UTCDateTime


class OrganizationList(APIModel):
    items: list[OrganizationOut]
    next_cursor: str | None


class PlanList(APIModel):
    items: list[PlanOut]
    next_cursor: str | None


class KeyList(APIModel):
    items: list[KeyOut]
    next_cursor: str | None
