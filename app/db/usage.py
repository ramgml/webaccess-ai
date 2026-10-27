"""usage_log helpers: every attempt is recorded for quotas and stats."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UsageLog


def record_attempt(
    session: AsyncSession,
    *,
    agent_token_id: int | None,
    provider_id: int | None,
    query: str,
    category: str,
    status: str,
    http_status: int | None = None,
    latency_ms: int | None = None,
) -> None:
    session.add(
        UsageLog(
            agent_token_id=agent_token_id,
            provider_id=provider_id,
            query=query,
            category=category,
            status=status,
            http_status=http_status,
            latency_ms=latency_ms,
        )
    )
