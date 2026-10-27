"""Shared helpers for API endpoints."""

import httpx

from app.api.schemas import ExtractRequestModel, SearchRequestModel


def requested_types(payload: SearchRequestModel | ExtractRequestModel) -> list[str]:
    """Provider override(s) from the request, normalized to a list."""
    if payload.provider is None:
        return []
    if isinstance(payload.provider, str):
        return [payload.provider]
    return payload.provider


def classify_error(exc: Exception) -> tuple[str, int | None]:
    """Map an adapter exception to (attempt_status, http_status).

    `exhausted` is reserved for real quota signals: HTTP 402, or HTTP 403
    with a JSON error body. A 403 that returns an HTML block page (Cloudflare,
    geo/IP blocking) becomes `blocked`: the key is fine, do not burn it.
    """
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", None
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        content_type = exc.response.headers.get("content-type", "").lower()
        if code == 402:
            return "exhausted", code
        if code == 403:
            if "json" in content_type:
                return "exhausted", code
            return "blocked", code
        if code == 429:
            return "rate_limited", code
        return "http_error", code
    if isinstance(exc, ValueError):
        return "config_error", None
    if isinstance(exc, httpx.HTTPError):
        return "error", None
    return "error", None
