"""Agent token authentication (X-Search-Token)."""

from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AgentToken
from app.db.session import get_session
from app.security import hash_token


async def require_agent_token(
    session: Annotated[AsyncSession, Depends(get_session)],
    x_search_token: Annotated[str | None, Header(alias=settings.auth_header)] = None,
) -> AgentToken:
    if not x_search_token:
        raise HTTPException(status_code=401, detail="missing search token")

    token = await session.scalar(
        select(AgentToken).where(
            AgentToken.token_hash == hash_token(x_search_token),
            AgentToken.enabled.is_(True),
        )
    )
    if token is None:
        raise HTTPException(status_code=401, detail="invalid search token")
    return token
