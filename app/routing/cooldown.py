"""In-memory provider cooldowns (single-process; move to DB/redis when scaling out)."""

import time
from collections.abc import Iterable

BASE_RATE_LIMIT_TTL = 60.0
MAX_RATE_LIMIT_TTL = 900.0
ERROR_TTL = 30.0
# geo/Cloudflare block pages: retry rarely, the key itself is fine
BLOCKED_TTL = 300.0

_cooldowns: dict[int, float] = {}
_fail_streaks: dict[int, int] = {}


def is_cooling(provider_id: int) -> bool:
    until = _cooldowns.get(provider_id)
    if until is None:
        return False
    if time.monotonic() >= until:
        _cooldowns.pop(provider_id, None)
        return False
    return True


def penalize(provider_id: int, status: str) -> None:
    """Apply a cooldown after a failed attempt (no-op for non-transient statuses)."""
    if status == "rate_limited":
        streak = _fail_streaks.get(provider_id, 0) + 1
        _fail_streaks[provider_id] = streak
        ttl = min(BASE_RATE_LIMIT_TTL * (2 ** (streak - 1)), MAX_RATE_LIMIT_TTL)
        _cooldowns[provider_id] = time.monotonic() + ttl
    elif status in ("timeout", "http_error", "error"):
        _cooldowns[provider_id] = time.monotonic() + ERROR_TTL
    elif status == "blocked":
        _cooldowns[provider_id] = time.monotonic() + BLOCKED_TTL


def clear(provider_id: int) -> None:
    _cooldowns.pop(provider_id, None)
    _fail_streaks.pop(provider_id, None)


def retry_after(provider_ids: Iterable[int]) -> float | None:
    """Seconds until the soonest of `provider_ids` leaves cooldown (None if all free)."""
    now = time.monotonic()
    waits = [
        until - now
        for provider_id in set(provider_ids)
        if (until := _cooldowns.get(provider_id)) is not None and until > now
    ]
    return round(min(waits), 1) if waits else None


def reset() -> None:
    """Test helper: clear all cooldown state."""
    _cooldowns.clear()
    _fail_streaks.clear()
