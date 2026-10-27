"""Exa search API adapter (neural search, returns page text)."""

from typing import Any

import httpx

from app.adapters.base import BaseProvider, SearchRequest, SearchResult

DEFAULT_BASE_URL = "https://api.exa.ai"


class ExaProvider(BaseProvider):
    type = "exa"
    supported_categories = ("general",)

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or DEFAULT_BASE_URL)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        body: dict[str, Any] = {
            "query": request.query,
            "numResults": request.max_results,
            "type": "auto",
            "contents": {"text": {"maxCharacters": 1000}},
        }

        response = await self.http.post(
            f"{self._base()}/search",
            json=body,
            headers={"x-api-key": api_key},
        )
        response.raise_for_status()
        payload: dict[str, Any] = response.json()

        results: list[SearchResult] = []
        for item in payload.get("results", [])[: request.max_results]:
            text = item.get("text") or ""
            results.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    snippet=text[:300],
                    content=text or None,
                    score=item.get("score"),
                )
            )
        return results
