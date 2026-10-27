"""API tests for /v1/search with mocked dependencies and mocked provider HTTP."""

from collections.abc import AsyncIterator, Iterator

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

SEARCH_URL = settings.searxng_url


class FakeSession:
    """Minimal AsyncSession stand-in: collects rows, no I/O."""

    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None


def make_provider() -> Provider:
    return Provider(
        id=1,
        type="searxng",
        name="SearXNG",
        base_url=None,
        monthly_quota=None,
        reset_day=1,
        weight=1,
        rps_limit=None,
        categories=["general", "news", "images", "videos", "science", "it"],
        enabled=True,
    )


@pytest.fixture()
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession) -> Iterator[TestClient]:
    provider = make_provider()

    async def fake_list_candidates(session: AsyncSession, category: str) -> list[Provider]:
        return [provider]

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return provider if provider_type == provider.type else None

    monkeypatch.setattr("app.api.search.list_candidates", fake_list_candidates)
    monkeypatch.setattr("app.api.search.get_by_type", fake_get_by_type)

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


def test_search_returns_results(client: TestClient, fake_session: FakeSession) -> None:
    with respx.mock(base_url=SEARCH_URL) as mock:
        mock.get("/search").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "T1", "url": "https://a.example", "content": "S1"},
                    ]
                },
            )
        )
        response = client.post("/v1/search", json={"query": "hello"})

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "searxng"
    assert body["results"] == [
        {"title": "T1", "url": "https://a.example", "snippet": "S1", "content": None, "score": None}
    ]
    assert body["attempts"][0]["status"] == "ok"
    assert len(fake_session.added) == 1


def test_search_empty_results_still_ok(client: TestClient) -> None:
    with respx.mock(base_url=SEARCH_URL) as mock:
        mock.get("/search").mock(return_value=httpx.Response(200, json={"results": []}))
        response = client.post("/v1/search", json={"query": "nothing"})

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "searxng"
    assert body["results"] == []
    assert body["attempts"][0]["status"] == "empty"


def test_search_provider_error_returns_503(client: TestClient) -> None:
    with respx.mock(base_url=SEARCH_URL) as mock:
        mock.get("/search").mock(return_value=httpx.Response(500))
        response = client.post("/v1/search", json={"query": "hello"})

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["message"] == "all providers failed"
    assert detail["attempts"][0]["status"] == "http_error"


def test_search_unknown_explicit_provider_returns_400(client: TestClient) -> None:
    response = client.post("/v1/search", json={"query": "hello", "provider": "nope"})

    assert response.status_code == 400
    assert "unknown provider" in response.json()["detail"]


def test_search_requires_token() -> None:
    with TestClient(app) as test_client:
        response = test_client.post("/v1/search", json={"query": "hello"})

    assert response.status_code == 401
    assert response.json()["detail"] == "missing search token"
