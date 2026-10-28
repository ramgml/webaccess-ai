"""Plain HTTP extractor: fetch without a browser, convert HTML to markdown.

This is the cheap first link of the extract chain: a request costs 0.3-2s
instead of 9-70s for a browser render. It gives up (per URL) on anti-bot
answers, non-HTML payloads and JS-only pages, so the router falls through to
Crawl4AI which does render the page.

trafilatura extracts the main content and drops navigation/boilerplate, which
also keeps the markdown smaller than a full-page browser dump.
"""

import asyncio
from typing import Any

import httpx
import trafilatura

from app.adapters.base import BaseExtractor, ExtractResult

MAX_CONCURRENCY = 5
# pages with less readable text than this are treated as JS-rendered/blocked
MIN_MARKDOWN_CHARS = 300
MAX_HTML_BYTES = 8 * 1024 * 1024

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru,en;q=0.8",
}

HTML_TYPES = ("text/html", "application/xhtml+xml")


def html_to_markdown(html: str, url: str) -> tuple[str, str | None]:
    """Main-content markdown plus page title (either may be empty)."""
    markdown = (
        trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            include_links=True,
            include_formatting=True,
        )
        or ""
    )
    title: str | None = None
    metadata: Any = trafilatura.extract_metadata(html, default_url=url)
    if metadata is not None and isinstance(metadata.title, str):
        title = metadata.title or None
    return markdown.strip(), title


class HttpExtractor(BaseExtractor):
    """Direct GET + trafilatura; no browser, no JS execution."""

    type = "http"
    requires_api_key = False
    # JS/anti-bot pages are expected misses, not a provider outage
    page_errors_are_normal = True

    async def extract(self, urls: list[str], api_key: str) -> list[ExtractResult]:
        semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

        async def extract_one(url: str) -> ExtractResult:
            async with semaphore:
                return await self._one(url)

        return list(await asyncio.gather(*(extract_one(url) for url in urls)))

    async def _one(self, url: str) -> ExtractResult:
        try:
            response = await self.http.get(url, headers=HEADERS)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            return ExtractResult(
                url=url,
                success=False,
                error=f"HTTP {exc.response.status_code}",
            )
        except Exception as exc:  # noqa: BLE001 - per-URL errors are data, not crashes
            return ExtractResult(url=url, success=False, error=type(exc).__name__)

        content_type = response.headers.get("content-type", "").lower()
        body = response.content
        if len(body) > MAX_HTML_BYTES:
            return ExtractResult(url=url, success=False, error="response too large")

        if not any(kind in content_type for kind in HTML_TYPES):
            text = body.decode(response.encoding or "utf-8", errors="replace").strip()
            if len(text) < MIN_MARKDOWN_CHARS:
                return ExtractResult(
                    url=url, success=False, error=f"unsupported content-type: {content_type}"
                )
            # plain text / json / xml is already LLM-readable
            return ExtractResult(url=url, markdown=text, title=None)

        try:
            markdown, title = html_to_markdown(response.text, url)
        except Exception as exc:  # noqa: BLE001 - a broken page must not kill the batch
            return ExtractResult(url=url, success=False, error=f"parse failed: {exc}")

        if len(markdown) < MIN_MARKDOWN_CHARS:
            return ExtractResult(
                url=url,
                success=False,
                error=f"too little text ({len(markdown)} chars, probably JS-rendered)",
            )

        return ExtractResult(url=url, markdown=markdown, title=title)
