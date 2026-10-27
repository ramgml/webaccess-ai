"""Tavily search API adapter."""

from typing import Any

import httpx

from app.adapters.base import BaseProvider, SearchRequest, SearchResult

DEFAULT_BASE_URL = "https://api.tavily.com"
_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}


class TavilyProvider(BaseProvider):
    type = "tavily"
    supported_categories = ("general", "news")

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or DEFAULT_BASE_URL)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        body: dict[str, Any] = {
            "query": request.query,
            "max_results": request.max_results,
            "search_depth": "basic",
            "include_answer": False,
            "topic": "news" if request.category == "news" else "general",
        }
        if request.time_range:
            body["days"] = _DAYS.get(request.time_range, 30)

        response = await self.http.post(
            f"{self._base()}/search",
            json=body,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()

        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
                score=item.get("score"),
            )
            for item in payload.get("results", [])[: request.max_results]
        ]
