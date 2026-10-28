"""Tests for the Crawl4AI extractor adapter (HTTP mocked with respx)."""

import json

import httpx
import respx

from app.adapters.crawl4ai import Crawl4AIExtractor

BASE_URL = "http://crawl4ai.test"


def _handler(request: httpx.Request) -> httpx.Response:
    payload = json.loads(request.content)
    url = payload["urls"][0]
    if "bad" in url:
        return httpx.Response(500)
    if "nomd" in url:
        return httpx.Response(200, json={"success": True, "results": [{"url": url}]})
    return httpx.Response(
        200,
        json={
            "success": True,
            "results": [
                {
                    "url": url,
                    "success": True,
                    "markdown": {"fit_markdown": f"# content of {url}"},
                    "metadata": {"title": "Example"},
                }
            ],
        },
    )


async def test_extract_success() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        route = mock.post("/crawl").mock(side_effect=_handler)
        async with httpx.AsyncClient() as http:
            results = await Crawl4AIExtractor(http, base_url=BASE_URL).extract(
                ["https://ok.example"], api_key=""
            )

    assert len(results) == 1
    assert results[0].success is True
    assert "content of https://ok.example" in results[0].markdown
    assert results[0].title == "Example"
    # the server must give up on a hung page on its own: our timeout only
    # abandons the HTTP call, while the render keeps burning CPU
    sent = json.loads(route.calls[0].request.content)
    assert sent["crawler_config"]["params"]["page_timeout"] == 30_000


async def test_extract_partial_failure_keeps_order() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.post("/crawl").mock(side_effect=_handler)
        async with httpx.AsyncClient() as http:
            results = await Crawl4AIExtractor(http, base_url=BASE_URL).extract(
                ["https://ok.example", "https://bad.example"], api_key=""
            )

    assert [r.url for r in results] == ["https://ok.example", "https://bad.example"]
    assert results[0].success is True
    assert results[1].success is False
    assert results[1].error


async def test_extract_missing_markdown_is_error() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.post("/crawl").mock(side_effect=_handler)
        async with httpx.AsyncClient() as http:
            results = await Crawl4AIExtractor(http, base_url=BASE_URL).extract(
                ["https://nomd.example"], api_key=""
            )

    assert results[0].success is False
    assert results[0].error == "no markdown in crawl4ai response"


async def test_extract_sends_bearer_token_when_configured(monkeypatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "crawl4ai_token", "secret-token")

    with respx.mock(base_url=BASE_URL) as mock:
        route = mock.post("/crawl").mock(side_effect=_handler)
        async with httpx.AsyncClient() as http:
            await Crawl4AIExtractor(http, base_url=BASE_URL).extract(
                ["https://ok.example"], api_key=""
            )

    assert route.calls[0].request.headers["Authorization"] == "Bearer secret-token"
