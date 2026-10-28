"""Tests for the MCP wrapper: gateway errors must stay readable for the agent.

The old `_request` called `raise_for_status()`, so a 503 lost its body (the
`attempts` array) and the agent only saw "Error executing tool web_extract".
"""

import importlib.util
from pathlib import Path
from types import ModuleType

import httpx
import pytest
import respx

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "webaccess_mcp.py"
BASE = "http://gateway.test"


def _load(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("webaccess_mcp", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BASE_URL", BASE)
    monkeypatch.setattr(module, "TOKEN", "test-token")
    return module


def test_gateway_error_describes_failed_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load(monkeypatch)
    error = module.GatewayError(
        503,
        '{"detail": {"message": "all extract providers failed", '
        '"attempts": [{"provider": "crawl4ai", "status": "timeout", "detail": null}]}}',
    )

    text = error.describe()

    assert "HTTP 503" in text
    assert "all extract providers failed" in text
    assert "crawl4ai: timeout" in text


def test_gateway_error_reports_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load(monkeypatch)
    error = module.GatewayError(
        503,
        '{"detail": {"message": "all extract providers are cooling down", "retry_after_s": 12.5}}',
    )

    assert "retry after 12.5s" in error.describe()


def test_gateway_error_handles_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load(monkeypatch)

    assert module.GatewayError(502, "bad gateway").describe() == "HTTP 502: bad gateway"
    assert module.GatewayError(None, "ReadTimeout").describe().startswith("gateway unreachable")


def test_request_keeps_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load(monkeypatch)

    with respx.mock(base_url=BASE) as mock:
        mock.post("/v1/extract").mock(
            return_value=httpx.Response(
                503,
                json={
                    "detail": {
                        "message": "all extract providers failed",
                        "attempts": [{"provider": "crawl4ai", "status": "timeout"}],
                    }
                },
            )
        )
        with pytest.raises(module.GatewayError) as info:
            module._request("POST", "/v1/extract", {"urls": ["https://example.com"]})

    assert "crawl4ai: timeout" in info.value.describe()


def test_request_transport_error_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load(monkeypatch)

    with respx.mock(base_url=BASE) as mock:
        mock.get("/v1/stats").mock(side_effect=httpx.ConnectError("boom"))
        with pytest.raises(module.GatewayError) as info:
            module._request("GET", "/v1/stats")

    assert info.value.describe().startswith("gateway unreachable")
