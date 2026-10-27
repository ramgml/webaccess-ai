"""Tests for quota math (period boundaries, ratios, exhaustion)."""

from datetime import UTC, datetime

from app.db.models import Provider
from app.routing.quotas import is_exhausted, next_reset, period_start, usage_ratio


def make_provider(quota: int | None, weight: int = 1) -> Provider:
    return Provider(monthly_quota=quota, weight=weight, reset_day=1)


def test_period_start_same_month() -> None:
    now = datetime(2026, 10, 27, 12, tzinfo=UTC)
    assert period_start(now, 1) == datetime(2026, 10, 1, tzinfo=UTC)


def test_period_start_previous_month() -> None:
    now = datetime(2026, 10, 27, tzinfo=UTC)
    assert period_start(now, 28) == datetime(2026, 9, 28, tzinfo=UTC)


def test_period_start_on_reset_day() -> None:
    now = datetime(2026, 10, 27, 9, tzinfo=UTC)
    assert period_start(now, 27) == datetime(2026, 10, 27, tzinfo=UTC)


def test_next_reset_wraps_year() -> None:
    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert next_reset(now, 1) == datetime(2027, 1, 1, tzinfo=UTC)


def test_next_reset_mid_month() -> None:
    now = datetime(2026, 10, 27, tzinfo=UTC)
    assert next_reset(now, 28) == datetime(2026, 10, 28, tzinfo=UTC)


def test_usage_ratio() -> None:
    provider = make_provider(quota=1000)
    assert usage_ratio(provider, 0) == 0.0
    assert usage_ratio(provider, 500) == 0.5
    assert usage_ratio(provider, 1000) == 1.0


def test_usage_ratio_respects_weight() -> None:
    light = make_provider(quota=1000, weight=1)
    heavy = make_provider(quota=1000, weight=2)
    assert usage_ratio(heavy, 500) == usage_ratio(light, 250)


def test_is_exhausted() -> None:
    limited = make_provider(quota=10)
    assert not is_exhausted(limited, 9)
    assert is_exhausted(limited, 10)
    assert is_exhausted(limited, 11)

    unlimited = make_provider(quota=None)
    assert not is_exhausted(unlimited, 10_000_000)
