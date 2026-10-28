"""Base contract and data models for search provider adapters."""

from dataclasses import dataclass

import httpx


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
    implement `search()`. Routing concerns (quotas, cooldowns, round-robin)
    live in app/routing, not in adapters.
    """

    type: str = ""
    supported_categories: tuple[str, ...] = ("general",)
    # providers that work without a key (self-hosted searxng, crawl4ai)
    requires_api_key: bool = True

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        self.http = http
        self.base_url = base_url

    def _base(self) -> str:
        """Normalized base URL; raises ValueError when the adapter is misconfigured."""
        if not self.base_url:
            raise ValueError(f"{self.type}: base_url is not configured")
        return self.base_url.rstrip("/")

    async def search(self, request: SearchRequest, api_key: str) -> list[SearchResult]:
        raise NotImplementedError


@dataclass(slots=True)
class ExtractResult:
    """Extracted page content (markdown) or a per-URL error."""

    url: str
    markdown: str = ""
    title: str | None = None
    success: bool = True
    error: str | None = None


class BaseExtractor:
    """Contract for content extractors (crawl4ai, ...).

    Extraction providers are selected by providers.capability == 'extract'
    and share the same quota/cooldown machinery as search providers.
    """

    type: str = ""
    requires_api_key: bool = False
    # True when per-URL failures are a normal outcome (a plain fetch cannot read
    # every page), so they must not put the whole provider into cooldown.
    page_errors_are_normal: bool = False

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        self.http = http
        self.base_url = base_url

    def _base(self) -> str:
        if not self.base_url:
            raise ValueError(f"{self.type}: base_url is not configured")
        return self.base_url.rstrip("/")

    async def extract(self, urls: list[str], api_key: str) -> list[ExtractResult]:
        raise NotImplementedError
