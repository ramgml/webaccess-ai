"""Tests for the plain HTTP extractor (no browser) with mocked provider HTTP."""

import httpx
import pytest
import respx

from app.adapters.http_fetch import HttpExtractor

ARTICLE = (
    """
<html><head><title>Test article</title></head><body>
<nav>menu item one</nav>
<article>
  <h1>Заголовок статьи</h1>
  <p>"""
    + "Текст статьи достаточно длинный, чтобы пройти порог. " * 12
    + """</p>
  <p><a href="https://example.com/next">Ссылка</a></p>
</article>
<footer>footer junk</footer>
</body></html>
"""
)


async def test_extract_static_html() -> None:
    with respx.mock() as mock:
        mock.get("https://example.com/post").mock(
            return_value=httpx.Response(
                200, text=ARTICLE, headers={"content-type": "text/html; charset=utf-8"}
            )
        )
        async with httpx.AsyncClient() as http:
            results = await HttpExtractor(http).extract(["https://example.com/post"], "")

    assert results[0].success is True
    assert "Текст статьи" in results[0].markdown
    assert results[0].title == "Заголовок статьи"
    # boilerplate is dropped, unlike a full-page browser dump
    assert "menu item one" not in results[0].markdown


async def test_extract_http_error_becomes_page_error() -> None:
    with respx.mock() as mock:
        mock.get("https://example.com/blocked").mock(return_value=httpx.Response(403))
        async with httpx.AsyncClient() as http:
            results = await HttpExtractor(http).extract(["https://example.com/blocked"], "")

    assert results[0].success is False
    assert results[0].error == "HTTP 403"


async def test_extract_js_only_page_fails_for_fallback() -> None:
    shell = "<html><body><div id='root'></div><script>app()</script></body></html>"
    with respx.mock() as mock:
        mock.get("https://example.com/spa").mock(
            return_value=httpx.Response(200, text=shell, headers={"content-type": "text/html"})
        )
        async with httpx.AsyncClient() as http:
            results = await HttpExtractor(http).extract(["https://example.com/spa"], "")

    assert results[0].success is False
    assert "too little text" in (results[0].error or "")


async def test_extract_non_html_is_passed_through() -> None:
    body = '{"answer": "' + "x" * 400 + '"}'
    with respx.mock() as mock:
        mock.get("https://example.com/api").mock(
            return_value=httpx.Response(
                200, text=body, headers={"content-type": "application/json"}
            )
        )
        async with httpx.AsyncClient() as http:
            results = await HttpExtractor(http).extract(["https://example.com/api"], "")

    assert results[0].success is True
    assert results[0].markdown == body


@pytest.mark.parametrize("url", ["https://example.com/a", "https://example.com/b"])
async def test_extract_keeps_per_url_isolation(url: str) -> None:
    with respx.mock() as mock:
        mock.get("https://example.com/a").mock(return_value=httpx.Response(500))
        mock.get("https://example.com/b").mock(
            return_value=httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html"})
        )
        async with httpx.AsyncClient() as http:
            results = await HttpExtractor(http).extract(
                ["https://example.com/a", "https://example.com/b"], ""
            )

    by_url = {result.url: result for result in results}
    assert by_url["https://example.com/a"].success is False
    assert by_url["https://example.com/b"].success is True
