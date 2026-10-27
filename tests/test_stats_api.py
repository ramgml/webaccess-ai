"""API tests for GET /v1/stats."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.queries import DailyStats, ProviderStat
from app.api.auth import require_agent_token
from app.db.models import AgentToken, Provider
from app.db.session import get_session
from app.main import app
from app.routing import cooldown


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    provider = Provider(
        id=1,
        type="tavily",
        name="Tavily",
        monthly_quota=1000,
        capability="search",
        reset_day=1,
        weight=1,
        categories=["general"],
        enabled=True,
    )

    async def fake_provider_stats(session: AsyncSession) -> list[ProviderStat]:
        return [ProviderStat(provider, used=250, remaining=750, ratio=0.25, active_keys=1)]

    async def fake_daily_stats(session: AsyncSession) -> DailyStats:
        return DailyStats(total=10, ok=9, errors=1)

    monkeypatch.setattr("app.api.stats.provider_stats", fake_provider_stats)
    monkeypatch.setattr("app.api.stats.daily_stats", fake_daily_stats)
    cooldown.reset()

    async def override_session() -> AsyncIterator[Any]:
        yield None

    def override_auth() -> AgentToken:
        return AgentToken(id=1, token_hash="x", comment="test", enabled=True)

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[require_agent_token] = override_auth
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        cooldown.reset()


def test_stats_returns_providers_and_today(client: TestClient) -> None:
    response = client.get("/v1/stats")

    assert response.status_code == 200
    body = response.json()
    assert body["today_total"] == 10
    assert body["today_ok"] == 9
    assert body["today_errors"] == 1
    assert body["providers"] == [
        {
            "type": "tavily",
            "capability": "search",
            "enabled": True,
            "used": 250,
            "quota": 1000,
            "remaining": 750,
            "cooling": False,
        }
    ]


def test_stats_requires_token() -> None:
    with TestClient(app) as test_client:
        response = test_client.get("/v1/stats")

    assert response.status_code == 401
