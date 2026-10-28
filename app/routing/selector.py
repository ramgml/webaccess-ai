"""Provider selection: balanced quota-aware ordering with cooldowns.

Paid providers with remaining quota go first, ordered by their used/quota
ratio (lower ratio = next) — this yields weighted round-robin without state.
Unlimited providers (SearXNG) are the last resort. Explicit `provider`
overrides in the request bypass this module entirely.
"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.registry import get_adapter_class, get_extractor_class
from app.db.models import Provider, UsageLog
from app.routing.cooldown import is_cooling
from app.routing.keys import get_active_key
from app.routing.quotas import is_exhausted, period_start, usage_ratio

QUOTA_STATUSES = ("ok", "empty")


async def used_in_period(session: AsyncSession, provider: Provider, now: datetime) -> int:
    start = period_start(now, provider.reset_day)
    count = await session.scalar(
        select(func.count(UsageLog.id)).where(
            UsageLog.provider_id == provider.id,
            UsageLog.status.in_(QUOTA_STATUSES),
            UsageLog.created_at >= start,
        )
    )
    return int(count or 0)


async def get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
    """Look up a provider by its adapter type (used for explicit overrides)."""
    return await session.scalar(select(Provider).where(Provider.type == provider_type))


def order_candidates(providers: list[Provider], usage: dict[int, int]) -> list[Provider]:
    """Pure ordering: paid by used/quota ratio, unlimited at the end."""
    paid = sorted(
        (p for p in providers if p.monthly_quota is not None),
        key=lambda p: (usage_ratio(p, usage.get(p.id, 0)), -(p.weight or 1), p.id),
    )
    unlimited = sorted(
        (p for p in providers if p.monthly_quota is None),
        key=lambda p: (usage.get(p.id, 0), -(p.weight or 1), p.id),
    )
    return [*paid, *unlimited]


async def pick_candidates(session: AsyncSession, category: str) -> list[Provider]:
    """Eligible providers in attempt order (best first)."""
    now = datetime.now(UTC)
    providers = (await session.scalars(select(Provider).where(Provider.enabled.is_(True)))).all()

    eligible: list[Provider] = []
    for provider in providers:
        if category not in provider.categories:
            continue
        if is_cooling(provider.id):
            continue
        adapter_cls = get_adapter_class(provider.type)
        if adapter_cls is None:
            continue
        if adapter_cls.requires_api_key and await get_active_key(session, provider) is None:
            continue
        eligible.append(provider)

    usage: dict[int, int] = {}
    for provider in eligible:
        usage[provider.id] = await used_in_period(session, provider, now)

    eligible = [p for p in eligible if not is_exhausted(p, usage[p.id])]
    return order_candidates(eligible, usage)


def order_extractors(providers: list[Provider], usage: dict[int, int]) -> list[Provider]:
    """Cheapest first: a plain HTTP fetch outranks browser rendering.

    weight decides, usage only breaks ties, so a cheap provider is not rotated
    out of the chain just because it serves more requests than the browser.
    """
    return sorted(providers, key=lambda p: (-(p.weight or 1), usage.get(p.id, 0), p.id))


async def extract_providers(session: AsyncSession) -> list[Provider]:
    """All enabled extract providers, ignoring cooldowns (used for diagnostics only)."""
    providers = (
        await session.scalars(
            select(Provider).where(Provider.enabled.is_(True), Provider.capability == "extract")
        )
    ).all()
    return list(providers)


async def pick_extractors(session: AsyncSession) -> list[Provider]:
    """Eligible extract providers in attempt order (same quota logic as search)."""
    now = datetime.now(UTC)
    providers = (
        await session.scalars(
            select(Provider).where(Provider.enabled.is_(True), Provider.capability == "extract")
        )
    ).all()

    eligible: list[Provider] = []
    for provider in providers:
        if is_cooling(provider.id):
            continue
        extractor_cls = get_extractor_class(provider.type)
        if extractor_cls is None:
            continue
        if extractor_cls.requires_api_key and await get_active_key(session, provider) is None:
            continue
        eligible.append(provider)

    usage: dict[int, int] = {}
    for provider in eligible:
        usage[provider.id] = await used_in_period(session, provider, now)

    eligible = [p for p in eligible if not is_exhausted(p, usage[p.id])]
    return order_extractors(eligible, usage)
