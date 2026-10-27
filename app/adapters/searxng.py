"""SearXNG metasearch adapter (self-hosted instance, json format)."""

from typing import Any

import httpx

from app.adapters.base import BaseProvider, SearchRequest, SearchResult
from app.config import settings


class SearxngProvider(BaseProvider):
    type = "searxng"
    supported_categories = ("general", "news", "images", "videos", "science", "it")
    requires_api_key = False

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or settings.searxng_url)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        if not self.base_url:
            raise ValueError("searxng base_url is not configured")

        params: dict[str, str | int] = {
            "q": request.query,
            "format": "json",
            "language": request.language,
            "categories": request.category,
            "pageno": 1,
        }
        if request.time_range:
            params["time_range"] = request.time_range

        response = await self.http.get(f"{self.base_url.rstrip('/')}/search", params=params)
        response.raise_for_status()
        payload: dict[str, Any] = response.json()

        results: list[SearchResult] = []
        for item in payload.get("results", [])[: request.max_results]:
            url = item.get("url")
            if not url:
                continue
            results.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=url,
                    snippet=item.get("content", ""),
                    score=item.get("score"),
                )
            )
        return results
