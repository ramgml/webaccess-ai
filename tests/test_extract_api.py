"""API tests for /v1/extract with mocked dependencies and provider HTTP."""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_agent_token
from app.api.extract import effective_timeout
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


def make_http() -> Provider:
    return Provider(
        id=4,
        type="http",
        name="Plain HTTP fetch",
        base_url=None,
        monthly_quota=None,
        capability="extract",
        reset_day=1,
        weight=10,
        rps_limit=None,
        categories=[],
        enabled=True,
    )


@pytest.fixture()
def fake_session() -> FakeSession:
    return FakeSession()


def _install_overrides(
    monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession, providers: list[Provider]
) -> None:
    async def fake_pick_extractors(session: AsyncSession) -> list[Provider]:
        # mirror the real selector, which skips providers on cooldown
        return [p for p in providers if not cooldown.is_cooling(p.id)]

    async def fake_extract_providers(session: AsyncSession) -> list[Provider]:
        return list(providers)

    async def fake_get_by_type(session: AsyncSession, provider_type: str) -> Provider | None:
        return next((p for p in providers if p.type == provider_type), None)

    monkeypatch.setattr("app.api.extract.pick_extractors", fake_pick_extractors)
    monkeypatch.setattr("app.api.extract.extract_providers", fake_extract_providers)
    monkeypatch.setattr("app.api.extract.get_by_type", fake_get_by_type)

    async def override_session() -> AsyncIterator[FakeSession]:
        yield fake_session

    def override_auth() -> AgentToken:
        return AgentToken(id=1, token_hash="x", comment="test", enabled=True)

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[require_agent_token] = override_auth


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession) -> Iterator[TestClient]:
    _install_overrides(monkeypatch, fake_session, [make_crawl4ai()])
    cooldown.reset()
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        cooldown.reset()


@pytest.fixture()
def chain_client(
    monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession
) -> Iterator[TestClient]:
    """Plain fetch first, browser as the fallback."""
    _install_overrides(monkeypatch, fake_session, [make_http(), make_crawl4ai()])
    cooldown.reset()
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


STATIC_HTML = (
    "<html><head><title>Static page</title></head><body><article><h1>Заголовок</h1><p>"
    + "Достаточно длинный текст статьи, чтобы пройти порог читаемости. " * 12
    + "</p></article></body></html>"
)
JS_SHELL = "<html><body><div id='root'></div><script>render()</script></body></html>"


def _crawl_ok(url: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "results": [{"url": url, "success": True, "markdown": f"# rendered {url}"}],
        },
    )


def test_chain_uses_plain_fetch_and_skips_browser(chain_client: TestClient) -> None:
    with respx.mock(base_url=CRAWL_URL, assert_all_called=False) as mock:
        crawl_route = mock.post("/crawl").mock(return_value=_crawl_ok("https://example.com"))
        mock.get("https://example.com/post").mock(
            return_value=httpx.Response(
                200, text=STATIC_HTML, headers={"content-type": "text/html"}
            )
        )
        response = chain_client.post("/v1/extract", json={"urls": ["https://example.com/post"]})

    assert response.status_code == 200
    body = response.json()
    assert body["provider_used"] == "http"
    assert body["pages"][0]["success"] is True
    assert "Достаточно длинный текст" in body["pages"][0]["markdown"]
    assert [attempt["provider"] for attempt in body["attempts"]] == ["http"]
    assert crawl_route.call_count == 0


def test_chain_falls_back_to_browser_for_js_page(chain_client: TestClient) -> None:
    js_url = "https://example.com/spa"
    with respx.mock(base_url=CRAWL_URL) as mock:
        mock.post("/crawl").mock(return_value=_crawl_ok(js_url))
        mock.get(js_url).mock(
            return_value=httpx.Response(200, text=JS_SHELL, headers={"content-type": "text/html"})
        )
        response = chain_client.post("/v1/extract", json={"urls": [js_url]})

    body = response.json()
    assert body["provider_used"] == "crawl4ai"
    assert body["pages"][0]["success"] is True
    assert body["pages"][0]["markdown"] == f"# rendered {js_url}"
    assert [(a["provider"], a["status"]) for a in body["attempts"]] == [
        ("http", "error"),
        ("crawl4ai", "ok"),
    ]


def test_chain_sends_only_failed_urls_to_browser(chain_client: TestClient) -> None:
    static_url = "https://example.com/post"
    js_url = "https://example.com/spa"
    seen: list[list[str]] = []

    def crawl_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["urls"])
        return _crawl_ok(js_url)

    with respx.mock(base_url=CRAWL_URL) as mock:
        mock.post("/crawl").mock(side_effect=crawl_handler)
        mock.get(static_url).mock(
            return_value=httpx.Response(
                200, text=STATIC_HTML, headers={"content-type": "text/html"}
            )
        )
        mock.get(js_url).mock(
            return_value=httpx.Response(200, text=JS_SHELL, headers={"content-type": "text/html"})
        )
        response = chain_client.post("/v1/extract", json={"urls": [static_url, js_url]})

    body = response.json()
    by_url = {page["url"]: page for page in body["pages"]}
    assert by_url[static_url]["success"] is True
    assert by_url[js_url]["success"] is True
    assert seen == [[js_url]]
    assert [(a["provider"], a["status"]) for a in body["attempts"]] == [
        ("http", "partial"),
        ("crawl4ai", "ok"),
    ]
    assert body["provider_used"] == "http"


def test_explicit_plain_fetch_without_fallback(chain_client: TestClient) -> None:
    js_url = "https://example.com/spa"
    with respx.mock(base_url=CRAWL_URL, assert_all_called=False) as mock:
        crawl_route = mock.post("/crawl").mock(return_value=_crawl_ok(js_url))
        mock.get(js_url).mock(
            return_value=httpx.Response(200, text=JS_SHELL, headers={"content-type": "text/html"})
        )
        response = chain_client.post(
            "/v1/extract",
            json={"urls": [js_url], "provider": "http", "allow_fallback": False},
        )

    body = response.json()
    assert body["provider_used"] == "http"
    assert body["pages"][0]["success"] is False
    assert crawl_route.call_count == 0


def test_effective_timeout_scales_with_url_count() -> None:
    # a single wave pays the fixed cold-start cost for the browser launch
    assert effective_timeout(None, 1) == 60.0
    assert effective_timeout(None, 3) == 60.0
    # extra waves buy extra time instead of failing on one flat budget
    assert effective_timeout(None, 5) == 80.0
    assert effective_timeout(None, 10) == 120.0
    # an explicit value still wins, and the cap holds
    assert effective_timeout(5.0, 10) == 5.0
    assert effective_timeout(None, 999) == 120.0


def test_extract_timeout_sets_cooldown_and_reports_retry_after(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(self: object, urls: list[str], api_key: str) -> list[object]:
        raise TimeoutError

    monkeypatch.setattr("app.adapters.crawl4ai.Crawl4AIExtractor.extract", boom)

    first = client.post("/v1/extract", json={"urls": ["https://example.com"]})
    assert first.status_code == 503
    detail = first.json()["detail"]
    assert detail["message"] == "all extract providers failed"
    assert detail["attempts"][0]["status"] == "timeout"
    assert cooldown.is_cooling(3)

    second = client.post("/v1/extract", json={"urls": ["https://example.com"]})
    assert second.status_code == 503
    detail = second.json()["detail"]
    assert detail["message"] == "all extract providers are cooling down"
    assert detail["retry_after_s"] > 0
    assert int(second.headers["Retry-After"]) >= 1


def test_js_page_does_not_put_plain_fetch_into_cooldown(chain_client: TestClient) -> None:
    """A JS-only batch is a per-page miss, not a reason to send everyone to the browser."""
    js_url = "https://example.com/spa"
    with respx.mock(base_url=CRAWL_URL) as mock:
        mock.post("/crawl").mock(return_value=_crawl_ok(js_url))
        mock.get(js_url).mock(
            return_value=httpx.Response(200, text=JS_SHELL, headers={"content-type": "text/html"})
        )
        first = chain_client.post("/v1/extract", json={"urls": [js_url]})

    assert first.status_code == 200
    assert not cooldown.is_cooling(4)  # http provider id

    # the next request must still try the cheap provider first
    with respx.mock(base_url=CRAWL_URL, assert_all_called=False) as mock:
        crawl_route = mock.post("/crawl").mock(return_value=_crawl_ok(js_url))
        mock.get("https://example.com/post").mock(
            return_value=httpx.Response(
                200, text=STATIC_HTML, headers={"content-type": "text/html"}
            )
        )
        second = chain_client.post("/v1/extract", json={"urls": ["https://example.com/post"]})

    body = second.json()
    assert body["provider_used"] == "http"
    assert body["attempts"] == [{"provider": "http", "status": "ok", "detail": None}]
    assert crawl_route.call_count == 0
