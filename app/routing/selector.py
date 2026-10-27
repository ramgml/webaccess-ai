"""Provider selection.

M2: enabled providers supporting the requested category, best weight first.
M3 adds quota-aware weighted round-robin on top of this.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Provider


async def list_candidates(session: AsyncSession, category: str) -> list[Provider]:
    """Enabled providers that support `category`, ordered by weight."""
    providers = (
        await session.scalars(
            select(Provider)
            .where(Provider.enabled.is_(True))
            .order_by(Provider.weight.desc(), Provider.id)
        )
    ).all()
    return [p for p in providers if category in p.categories]


async def get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
    """Look up a provider by its adapter type (used for explicit overrides)."""
    return await session.scalar(select(Provider).where(Provider.type == provider_type))
