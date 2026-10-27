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
    """Map an adapter exception to (attempt_status, http_status)."""
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", None
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (402, 403):
            return "exhausted", code
        if code == 429:
            return "rate_limited", code
        return "http_error", code
    if isinstance(exc, ValueError):
        return "config_error", None
    if isinstance(exc, httpx.HTTPError):
        return "error", None
    return "error", None
