"""Tests for the SearXNG adapter (HTTP mocked with respx)."""

import httpx
import respx

from app.adapters.base import SearchRequest
from app.adapters.searxng import SearxngProvider

BASE_URL = "http://searx.test"


async def test_searxng_search_maps_results() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get("/search").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "T1",
                            "url": "https://a.example",
                            "content": "S1",
                            "score": 1.5,
                        },
                        {"title": "T2", "url": "https://b.example", "content": "S2"},
                        {"title": "no url", "content": "skipped"},
                    ]
                },
            )
        )
        async with httpx.AsyncClient() as http:
            provider = SearxngProvider(http, base_url=BASE_URL)
            results = await provider.search(SearchRequest(query="q"), api_key="")

    assert [r.url for r in results] == ["https://a.example", "https://b.example"]
    assert results[0].title == "T1"
    assert results[0].snippet == "S1"


async def test_searxng_respects_max_results() -> None:
    items = [{"title": f"T{i}", "url": f"https://x{i}.example"} for i in range(10)]
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get("/search").mock(return_value=httpx.Response(200, json={"results": items}))
        async with httpx.AsyncClient() as http:
            provider = SearxngProvider(http, base_url=BASE_URL)
            results = await provider.search(SearchRequest(query="q", max_results=3), api_key="")

    assert len(results) == 3


async def test_searxng_raises_on_http_error() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get("/search").mock(return_value=httpx.Response(500))
        async with httpx.AsyncClient() as http:
            provider = SearxngProvider(http, base_url=BASE_URL)
            try:
                await provider.search(SearchRequest(query="q"), api_key="")
            except httpx.HTTPStatusError:
                pass
            else:  # pragma: no cover
                raise AssertionError("HTTPStatusError was not raised")
