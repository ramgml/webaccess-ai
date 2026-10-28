"""Crawl4AI extractor (self-hosted docker server, /crawl endpoint).

Verified against unclecode/crawl4ai 0.8.x: the server expects
`{"urls": [...], "crawler_config": {"type": "CrawlerRunConfig", "params": {...}}}`
and returns `{"success": bool, "results": [...]}`.
"""

import asyncio
from typing import Any

import httpx

from app.adapters.base import BaseExtractor, ExtractResult
from app.config import settings

MAX_CONCURRENCY = 3

# page_timeout is the server-side deadline: without it a hung page keeps
# rendering after we stop waiting, burning CPU until the container restarts.
PAGE_TIMEOUT_MS = 30_000

_CRAWLER_CONFIG = {
    "type": "CrawlerRunConfig",
    "params": {"stream": False, "cache_mode": "bypass", "page_timeout": PAGE_TIMEOUT_MS},
}
_BROWSER_CONFIG = {"type": "BrowserConfig", "params": {"headless": True}}


def _extract_markdown(item: dict[str, Any]) -> str:
    """Markdown may be a raw string or a generation result dict."""
    markdown = item.get("markdown")
    if isinstance(markdown, dict):
        return markdown.get("fit_markdown") or markdown.get("raw_markdown") or ""
    if isinstance(markdown, str):
        return markdown
    return ""


class Crawl4AIExtractor(BaseExtractor):
    type = "crawl4ai"
    requires_api_key = False

    def __init__(self, http: httpx.AsyncClient, base_url: str | None = None) -> None:
        super().__init__(http, base_url or settings.crawl4ai_url)

    async def extract(self, urls: list[str], api_key: str) -> list[ExtractResult]:
        semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        headers: dict[str, str] = {}
        if settings.crawl4ai_token:
            headers["Authorization"] = f"Bearer {settings.crawl4ai_token}"

        async def extract_one(url: str) -> ExtractResult:
            async with semaphore:
                try:
                    response = await self.http.post(
                        f"{self._base()}/crawl",
                        json={
                            "urls": [url],
                            "browser_config": _BROWSER_CONFIG,
                            "crawler_config": _CRAWLER_CONFIG,
                        },
                        headers=headers,
                    )
                    response.raise_for_status()
                    payload: Any = response.json()
                except Exception as exc:  # noqa: BLE001 - per-URL errors are data, not crashes
                    return ExtractResult(url=url, success=False, error=str(exc)[:200])

                items = payload.get("results") if isinstance(payload, dict) else payload
                if not items:
                    return ExtractResult(url=url, success=False, error="empty crawl4ai response")

                item = items[0]
                if item.get("success") is False:
                    return ExtractResult(
                        url=url,
                        success=False,
                        error=str(item.get("error_message") or "crawl failed")[:200],
                    )

                markdown = _extract_markdown(item)
                if not markdown:
                    return ExtractResult(
                        url=url, success=False, error="no markdown in crawl4ai response"
                    )

                metadata = item.get("metadata") or {}
                title = metadata.get("title") if isinstance(metadata, dict) else None
                return ExtractResult(url=url, markdown=markdown, title=title)

        return list(await asyncio.gather(*(extract_one(url) for url in urls)))
