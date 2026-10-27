"""API key lifecycle: active key selection, exhausted marking, revival."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, Provider


async def get_active_key(session: AsyncSession, provider: Provider) -> ApiKey | None:
    """First active key of the provider; revives keys whose exhausted_until passed."""
    now = datetime.now(UTC)

    keys = (
        await session.scalars(
            select(ApiKey)
            .where(ApiKey.provider_id == provider.id, ApiKey.status == "active")
            .order_by(ApiKey.id)
        )
    ).all()
    if keys:
        return keys[0]

    revivable = (
        await session.scalars(
            select(ApiKey)
            .where(
                ApiKey.provider_id == provider.id,
                ApiKey.status == "exhausted",
                ApiKey.exhausted_until.is_not(None),
                ApiKey.exhausted_until <= now,
            )
            .order_by(ApiKey.id)
        )
    ).all()
    for key in revivable:
        key.status = "active"
        key.exhausted_until = None
    return revivable[0] if revivable else None


def mark_exhausted(key: ApiKey, until: datetime) -> None:
    """Exclude the key until the next quota reset (402/403 from the provider)."""
    key.status = "exhausted"
    key.exhausted_until = until
