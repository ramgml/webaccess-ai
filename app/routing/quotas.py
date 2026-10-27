"""Monthly quota math: period boundaries and usage ratios.

Quota periods start on `provider.reset_day` (day of month, clamped to 28).
"""

from datetime import UTC, datetime

from app.db.models import Provider


def _clamp_day(reset_day: int) -> int:
    return min(max(reset_day, 1), 28)


def period_start(now: datetime, reset_day: int) -> datetime:
    """Start of the current quota period (UTC midnight of reset day)."""
    day = _clamp_day(reset_day)
    if now.day >= day:
        start = now.replace(day=day)
    else:
        year = now.year if now.month > 1 else now.year - 1
        month = now.month - 1 if now.month > 1 else 12
        start = now.replace(year=year, month=month, day=day)
    return start.replace(hour=0, minute=0, second=0, microsecond=0)


def next_reset(now: datetime, reset_day: int) -> datetime:
    """Start of the next quota period."""
    day = _clamp_day(reset_day)
    start = period_start(now, reset_day)
    year = start.year if start.month < 12 else start.year + 1
    month = start.month + 1 if start.month < 12 else 1
    return start.replace(year=year, month=month, day=day)


def usage_ratio(provider: Provider, used: int) -> float:
    """Used fraction of the provider quota, adjusted by weight (lower is better)."""
    quota = provider.monthly_quota or 0
    weight = provider.weight or 1
    return used / max(quota, 1) / max(weight, 1)


def is_exhausted(provider: Provider, used: int) -> bool:
    """True when the local quota counter says the provider has no budget left."""
    return provider.monthly_quota is not None and used >= provider.monthly_quota


def utc_now() -> datetime:
    return datetime.now(UTC)
