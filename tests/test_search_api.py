"""API tests for /v1/search with mocked dependencies and mocked provider HTTP."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_agent_token
from app.config import settings
from app.db.models import AgentToken, ApiKey, Provider
from app.db.session import get_session
from app.main import app
from app.routing import cooldown

SEARCH_URL = settings.searxng_url


class FakeSession:
    """Minimal AsyncSession stand-in: collects rows, no I/O."""

    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None


def make_searxng() -> Provider:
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


def make_tavily() -> Provider:
    return Provider(
        id=2,
        type="tavily",
        name="Tavily",
        base_url=None,
        monthly_quota=1000,
        reset_day=1,
        weight=1,
        rps_limit=None,
        categories=["general", "news"],
        enabled=True,
    )


@pytest.fixture()
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession) -> Iterator[TestClient]:
    searxng = make_searxng()

    async def fake_pick_candidates(session: AsyncSession, category: str) -> list[Provider]:
        return [searxng]

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return searxng if provider_type == searxng.type else None

    async def fake_get_active_key(session: AsyncSession, provider: Provider) -> ApiKey | None:
        return None

    monkeypatch.setattr("app.api.search.pick_candidates", fake_pick_candidates)
    monkeypatch.setattr("app.api.search.get_by_type", fake_get_by_type)
    monkeypatch.setattr("app.api.search.get_active_key", fake_get_active_key)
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


def test_search_explicit_paid_provider_without_key_returns_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tavily = make_tavily()

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return tavily if provider_type == "tavily" else None

    async def fake_get_active_key(session: AsyncSession, provider: Provider) -> ApiKey | None:
        return None

    monkeypatch.setattr("app.api.search.get_by_type", fake_get_by_type)
    monkeypatch.setattr("app.api.search.get_active_key", fake_get_active_key)

    response = client.post(
        "/v1/search",
        json={"query": "hello", "provider": "tavily", "allow_fallback": False},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["attempts"][0]["status"] == "no_key"
    assert detail["attempts"][0]["provider"] == "tavily"


def test_search_explicit_paid_provider_without_key_falls_back(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tavily = make_tavily()

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return tavily if provider_type == "tavily" else None

    async def fake_get_active_key(session: AsyncSession, provider: Provider) -> ApiKey | None:
        return None

    monkeypatch.setattr("app.api.search.get_by_type", fake_get_by_type)
    monkeypatch.setattr("app.api.search.get_active_key", fake_get_active_key)

    with respx.mock(base_url=SEARCH_URL) as mock:
        mock.get("/search").mock(
            return_value=httpx.Response(
                200, json={"results": [{"title": "T", "url": "https://a", "content": "S"}]}
            )
        )
        response = client.post("/v1/search", json={"query": "hello", "provider": "tavily"})

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "searxng"
    assert [a["status"] for a in body["attempts"]] == ["no_key", "ok"]


def test_search_unknown_explicit_provider_returns_400(client: TestClient) -> None:
    response = client.post("/v1/search", json={"query": "hello", "provider": "nope"})

    assert response.status_code == 400
    assert "unknown provider" in response.json()["detail"]


def test_search_requires_token() -> None:
    with TestClient(app) as test_client:
        response = test_client.post("/v1/search", json={"query": "hello"})

    assert response.status_code == 401
    assert response.json()["detail"] == "missing search token"
