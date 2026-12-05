from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def month_bounds(moment: datetime) -> tuple[datetime, datetime]:
    """Return [start, end) of the UTC calendar month containing ``moment``."""
    start = moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


def period_month(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m")


def to_epoch_seconds(moment: datetime) -> int:
    return int(moment.timestamp())
