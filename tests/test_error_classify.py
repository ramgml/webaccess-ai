"""Tests for adapter error classification (quota vs geo/Cloudflare blocks)."""

import httpx

from app.api.common import classify_error


def http_error(code: int, content_type: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.example/search")
    response = httpx.Response(code, headers={"content-type": content_type}, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


def test_402_means_quota_exhausted() -> None:
    assert classify_error(http_error(402, "application/json")) == ("exhausted", 402)


def test_403_with_json_error_means_quota_exhausted() -> None:
    assert classify_error(http_error(403, "application/json")) == ("exhausted", 403)


def test_403_with_html_block_page_is_blocked_not_exhausted() -> None:
    assert classify_error(http_error(403, "text/html")) == ("blocked", 403)


def test_429_is_rate_limited() -> None:
    assert classify_error(http_error(429, "application/json")) == ("rate_limited", 429)


def test_timeout() -> None:
    assert classify_error(httpx.TimeoutException("slow")) == ("timeout", None)
