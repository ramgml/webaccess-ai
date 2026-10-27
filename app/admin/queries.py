"""Read helpers for the admin pages (kept separate for easy testing)."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentToken, ApiKey, Provider, UsageLog
from app.routing.quotas import usage_ratio
from app.routing.selector import used_in_period


@dataclass(slots=True)
class ProviderStat:
    provider: Provider
    used: int
    remaining: int | None
    ratio: float | None
    active_keys: int


async def provider_stats(session: AsyncSession) -> list[ProviderStat]:
    """Quota usage for every provider in the current period."""
    now = datetime.now(UTC)
    providers = (await session.scalars(select(Provider).order_by(Provider.id))).all()

    stats: list[ProviderStat] = []
    for provider in providers:
        used = await used_in_period(session, provider, now)
        active_keys = int(
            await session.scalar(
                select(func.count(ApiKey.id)).where(
                    ApiKey.provider_id == provider.id,
                    ApiKey.status == "active",
                )
            )
            or 0
        )
        quota = provider.monthly_quota
        remaining = None if quota is None else max(quota - used, 0)
        ratio = None if quota is None else usage_ratio(provider, used)
        stats.append(ProviderStat(provider, used, remaining, ratio, active_keys))
    return stats


@dataclass(slots=True)
class DailyStats:
    total: int
    ok: int
    errors: int


async def daily_stats(session: AsyncSession) -> DailyStats:
    """Attempt counters since UTC midnight."""
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total = int(
        await session.scalar(select(func.count(UsageLog.id)).where(UsageLog.created_at >= start))
        or 0
    )
    ok = int(
        await session.scalar(
            select(func.count(UsageLog.id)).where(
                UsageLog.created_at >= start,
                UsageLog.status.in_(("ok", "empty")),
            )
        )
        or 0
    )
    return DailyStats(total=total, ok=ok, errors=total - ok)


async def recent_requests(
    session: AsyncSession, limit: int = 20
) -> list[tuple[UsageLog, str | None]]:
    """Latest attempts with the provider type."""
    rows = await session.execute(
        select(UsageLog, Provider.type)
        .outerjoin(Provider, UsageLog.provider_id == Provider.id)
        .order_by(UsageLog.id.desc())
        .limit(limit)
    )
    return [(row[0], row[1]) for row in rows.all()]


async def list_keys(session: AsyncSession) -> list[tuple[ApiKey, str | None]]:
    """All API keys with the provider type (keys are never decrypted here)."""
    rows = await session.execute(
        select(ApiKey, Provider.type)
        .outerjoin(Provider, ApiKey.provider_id == Provider.id)
        .order_by(ApiKey.id.desc())
    )
    return [(row[0], row[1]) for row in rows.all()]


async def list_tokens(session: AsyncSession) -> list[AgentToken]:
    return list((await session.scalars(select(AgentToken).order_by(AgentToken.id.desc()))).all())


async def list_providers(session: AsyncSession) -> list[Provider]:
    """All providers ordered by id (for select boxes and pages)."""
    return list((await session.scalars(select(Provider).order_by(Provider.id))).all())
