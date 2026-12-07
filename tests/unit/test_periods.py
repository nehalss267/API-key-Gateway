from __future__ import annotations

from datetime import UTC, datetime

from app.services.periods import month_bounds, period_month


def test_month_bounds_wraps_year() -> None:
    moment = datetime(2026, 12, 15, 10, 30, tzinfo=UTC)
    start, end = month_bounds(moment)
    assert start == datetime(2026, 12, 1, tzinfo=UTC)
    assert end == datetime(2027, 1, 1, tzinfo=UTC)


def test_period_month_is_utc() -> None:
    moment = datetime(2026, 3, 2, 23, 59, tzinfo=UTC)
    assert period_month(moment) == "2026-03"
