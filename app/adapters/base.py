"""Base contract and data models for search provider adapters."""

from dataclasses import dataclass


@dataclass(slots=True)
class SearchResult:
    """Normalized search result, identical across all providers."""

    title: str
    url: str
    snippet: str = ""
    content: str | None = None
    score: float | None = None


@dataclass(slots=True)
class SearchRequest:
    """Normalized search request passed to every adapter."""

    query: str
    category: str = "general"
    language: str = "ru"
    max_results: int = 5
    time_range: str | None = None


class BaseProvider:
    """Contract every provider adapter implements.

    Concrete adapters set `type` (matches providers.type in DB) and
    implement `search()`. HTTP mechanics (timeouts, retries, rps limiting)
    are handled by the routing layer, not by adapters.
    """

    type: str = ""
    supported_categories: tuple[str, ...] = ("general",)

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        raise NotImplementedError
