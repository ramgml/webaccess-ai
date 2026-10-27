"""GET /v1/stats: quota usage and provider health for agents and monitoring."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.queries import daily_stats, provider_stats
from app.api.auth import require_agent_token
from app.api.schemas import ProviderStatusModel, StatsResponse
from app.db.models import AgentToken
from app.db.session import get_session
from app.routing.cooldown import is_cooling

router = APIRouter()


@router.get("/v1/stats", response_model=StatsResponse)
async def stats(
    token: Annotated[AgentToken, Depends(require_agent_token)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StatsResponse:
    stats_rows = await provider_stats(session)
    daily = await daily_stats(session)

    return StatsResponse(
        providers=[
            ProviderStatusModel(
                type=row.provider.type,
                capability=row.provider.capability,
                enabled=row.provider.enabled,
                used=row.used,
                quota=row.provider.monthly_quota,
                remaining=row.remaining,
                cooling=is_cooling(row.provider.id),
            )
            for row in stats_rows
        ],
        today_total=daily.total,
        today_ok=daily.ok,
        today_errors=daily.errors,
    )
