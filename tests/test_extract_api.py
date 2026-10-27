"""API tests for /v1/extract with mocked dependencies and provider HTTP."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_agent_token
from app.config import settings
from app.db.models import AgentToken, Provider
from app.db.session import get_session
from app.main import app
from app.routing import cooldown

CRAWL_URL = settings.crawl4ai_url


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None


def make_crawl4ai() -> Provider:
    return Provider(
        id=3,
        type="crawl4ai",
        name="Crawl4AI",
        base_url=None,
        monthly_quota=None,
        capability="extract",
        reset_day=1,
        weight=1,
        rps_limit=None,
        categories=[],
        enabled=True,
    )


def make_tavily() -> Provider:
    return Provider(
        id=2,
        type="tavily",
        name="Tavily",
        base_url=None,
        monthly_quota=1000,
        capability="search",
        reset_day=1,
        weight=1,
        rps_limit=None,
        categories=["general"],
        enabled=True,
    )


@pytest.fixture()
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession) -> Iterator[TestClient]:
    crawl = make_crawl4ai()

    async def fake_pick_extractors(session: AsyncSession) -> list[Provider]:
        return [crawl]

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return crawl if provider_type == "crawl4ai" else None

    monkeypatch.setattr("app.api.extract.pick_extractors", fake_pick_extractors)
    monkeypatch.setattr("app.api.extract.get_by_type", fake_get_by_type)
    cooldown.reset()

    async def override_session() -> AsyncIterator[FakeSession]:
        yield fake_session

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


def test_extract_ok(client: TestClient, fake_session: FakeSession) -> None:
    with respx.mock(base_url=CRAWL_URL) as mock:
        mock.post("/crawl").mock(
            return_value=httpx.Response(
                200,
                json={
                    "success": True,
                    "results": [
                        {"url": "https://example.com", "success": True, "markdown": "# Hi"}
                    ],
                },
            )
        )
        response = client.post("/v1/extract", json={"urls": ["https://example.com"]})

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "crawl4ai"
    assert body["pages"] == [
        {
            "url": "https://example.com",
            "markdown": "# Hi",
            "title": None,
            "success": True,
            "error": None,
        }
    ]
    assert body["attempts"][0]["status"] == "ok"
    assert len(fake_session.added) == 1


def test_extract_all_pages_failed_returns_pages(client: TestClient) -> None:
    with respx.mock(base_url=CRAWL_URL) as mock:
        mock.post("/crawl").mock(return_value=httpx.Response(500))
        response = client.post("/v1/extract", json={"urls": ["https://example.com"]})

    assert response.status_code == 200
    body = response.json()
    assert body["pages"][0]["success"] is False
    assert body["pages"][0]["error"]
    assert body["attempts"][0]["status"] == "error"


def test_extract_explicit_search_provider_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tavily = make_tavily()

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return tavily if provider_type == "tavily" else None

    monkeypatch.setattr("app.api.extract.get_by_type", fake_get_by_type)

    response = client.post(
        "/v1/extract", json={"urls": ["https://example.com"], "provider": "tavily"}
    )

    assert response.status_code == 400
    assert "does not support extract" in response.json()["detail"]


def test_extract_no_providers_returns_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def empty_pick(session: AsyncSession) -> list[Any]:
        return []

    monkeypatch.setattr("app.api.extract.pick_extractors", empty_pick)

    response = client.post("/v1/extract", json={"urls": ["https://example.com"]})

    assert response.status_code == 503
    assert response.json()["detail"] == "no extract providers available"


def test_extract_rejects_non_http_urls(client: TestClient) -> None:
    response = client.post("/v1/extract", json={"urls": ["ftp://example.com"]})

    assert response.status_code == 422
