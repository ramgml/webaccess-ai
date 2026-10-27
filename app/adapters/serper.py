"""Serper.dev adapter (Google SERP API)."""

from typing import Any

import httpx

from app.adapters.base import BaseProvider, SearchRequest, SearchResult

DEFAULT_BASE_URL = "https://google.serper.dev"
_PATHS = {"general": "/search", "news": "/news"}


class SerperProvider(BaseProvider):
    type = "serper"
    supported_categories = ("general", "news")

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or DEFAULT_BASE_URL)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        path = _PATHS.get(request.category, _PATHS["general"])
        body: dict[str, Any] = {
            "q": request.query,
            "num": request.max_results,
            "hl": request.language,
        }

        response = await self.http.post(
            f"{self._base()}{path}",
            json=body,
            headers={"X-API-KEY": api_key},
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()

        items = payload.get("news" if request.category == "news" else "organic", [])
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
            )
            for item in items[: request.max_results]
        ]
