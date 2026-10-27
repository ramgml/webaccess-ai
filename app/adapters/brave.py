"""Brave Search API adapter."""

from typing import Any

import httpx

from app.adapters.base import BaseProvider, SearchRequest, SearchResult

DEFAULT_BASE_URL = "https://api.search.brave.com"
_PATHS = {"general": "/res/v1/web/search", "news": "/res/v1/news/search"}


class BraveProvider(BaseProvider):
    type = "brave"
    supported_categories = ("general", "news")

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or DEFAULT_BASE_URL)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        path = _PATHS.get(request.category, _PATHS["general"])
        params = {
            "q": request.query,
            "count": request.max_results,
            "search_lang": request.language,
        }

        response = await self.http.get(
            f"{self._base()}{path}",
            params=params,
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()

        if request.category == "news":
            items = payload.get("results", [])
        else:
            items = payload.get("web", {}).get("results", [])

        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("description", ""),
            )
            for item in items[: request.max_results]
        ]
