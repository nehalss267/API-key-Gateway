from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from app.schemas.admin import PlanSummary, UTCDateTime


class QuoteData(BaseModel):
    symbol: str
    price: float
    currency: str
    as_of: UTCDateTime


class QuoteResponse(BaseModel):
    data: QuoteData
    request_id: str


class Period(BaseModel):
    start: UTCDateTime
    end: UTCDateTime


class DailyUsage(BaseModel):
    date: str
    requests: int


class UsageResponse(BaseModel):
    organization_id: UUID
    period: Period
    plan: PlanSummary
    used: int
    remaining: int
    daily: list[DailyUsage]
    request_id: str


class KeyUsage(BaseModel):
    key_id: str
    requests: int


class AdminUsageResponse(BaseModel):
    organization_id: UUID
    period: Period
    used: int
    remaining: int
    monthly_allowance: int
    daily: list[DailyUsage]
    by_key: list[KeyUsage]
    request_id: str
