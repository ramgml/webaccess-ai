"""Tests for paid provider adapters (HTTP mocked with respx)."""

import httpx
import respx

from app.adapters.base import SearchRequest
from app.adapters.brave import BraveProvider
from app.adapters.exa import ExaProvider
from app.adapters.serper import SerperProvider
from app.adapters.tavily import TavilyProvider


async def test_tavily_maps_results_and_sends_auth() -> None:
    with respx.mock(base_url="https://api.tavily.com") as mock:
        route = mock.post("/search").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [{"title": "T", "url": "https://a", "content": "C", "score": 0.9}]
                },
            )
        )
        async with httpx.AsyncClient() as http:
            results = await TavilyProvider(http).search(SearchRequest(query="q"), api_key="tvly-k")

    assert results[0].url == "https://a"
    assert results[0].snippet == "C"
    assert route.calls[0].request.headers["Authorization"] == "Bearer tvly-k"


async def test_serper_maps_organic_results() -> None:
    with respx.mock(base_url="https://google.serper.dev") as mock:
        route = mock.post("/search").mock(
            return_value=httpx.Response(
                200,
                json={"organic": [{"title": "S", "link": "https://s", "snippet": "SN"}]},
            )
        )
        async with httpx.AsyncClient() as http:
            results = await SerperProvider(http).search(SearchRequest(query="q"), api_key="sk")

    assert results[0].url == "https://s"
    assert results[0].snippet == "SN"
    assert route.calls[0].request.headers["X-API-KEY"] == "sk"


async def test_serper_uses_news_endpoint_for_news() -> None:
    with respx.mock(base_url="https://google.serper.dev") as mock:
        route = mock.post("/news").mock(
            return_value=httpx.Response(
                200, json={"news": [{"title": "N", "link": "https://n", "snippet": "NS"}]}
            )
        )
        async with httpx.AsyncClient() as http:
            results = await SerperProvider(http).search(
                SearchRequest(query="q", category="news"), api_key="sk"
            )

    assert route.called
    assert results[0].title == "N"


async def test_brave_maps_web_results() -> None:
    with respx.mock(base_url="https://api.search.brave.com") as mock:
        route = mock.get("/res/v1/web/search").mock(
            return_value=httpx.Response(
                200, json={"web": {"results": [{"title": "B", "url": "https://b"}]}}
            )
        )
        async with httpx.AsyncClient() as http:
            results = await BraveProvider(http).search(SearchRequest(query="q"), api_key="bk")

    assert results[0].url == "https://b"
    assert route.calls[0].request.headers["X-Subscription-Token"] == "bk"


async def test_exa_returns_page_text() -> None:
    long_text = "x" * 2000
    with respx.mock(base_url="https://api.exa.ai") as mock:
        route = mock.post("/search").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [{"title": "E", "url": "https://e", "text": long_text, "score": 0.5}]
                },
            )
        )
        async with httpx.AsyncClient() as http:
            results = await ExaProvider(http).search(SearchRequest(query="q"), api_key="ek")

    assert results[0].content == long_text
    assert results[0].snippet == long_text[:300]
    assert route.calls[0].request.headers["x-api-key"] == "ek"


async def test_paid_adapter_raises_on_quota_error() -> None:
    with respx.mock(base_url="https://api.tavily.com") as mock:
        mock.post("/search").mock(return_value=httpx.Response(402))
        async with httpx.AsyncClient() as http:
            try:
                await TavilyProvider(http).search(SearchRequest(query="q"), api_key="k")
            except httpx.HTTPStatusError:
                pass
            else:  # pragma: no cover
                raise AssertionError("HTTPStatusError was not raised")
