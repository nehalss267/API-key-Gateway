from __future__ import annotations

from datetime import datetime

from app.services.periods import to_epoch_seconds


def rate_limit_headers(limit: int, remaining: int, reset_at_epoch: int) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(remaining, 0)),
        "X-RateLimit-Reset": str(reset_at_epoch),
    }


def monthly_quota_headers(allowance: int, remaining: int, reset_at: datetime) -> dict[str, str]:
    return {
        "X-MonthlyQuota-Limit": str(allowance),
        "X-MonthlyQuota-Remaining": str(max(remaining, 0)),
        "X-MonthlyQuota-Reset": reset_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def seconds_until(moment: datetime, now: datetime) -> int:
    delta = int((moment - now).total_seconds())
    return max(delta, 0)


def epoch_header(moment: datetime) -> int:
    return to_epoch_seconds(moment)
