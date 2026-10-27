"""Tests for outbound alert notifications."""

import json

import httpx
import respx

from app.alerts import notify
from app.config import settings

WEBHOOK = "https://hooks.test/alert"


async def test_notify_posts_payload(monkeypatch) -> None:
    monkeypatch.setattr(settings, "alert_webhook_url", WEBHOOK)

    with respx.mock(base_url="https://hooks.test") as mock:
        route = mock.post("/alert").mock(return_value=httpx.Response(200))
        await notify("key_exhausted", "tavily exhausted", provider="tavily", until="2026-11-01")

    assert route.called
    payload = json.loads(route.calls[0].request.read().decode())
    assert payload["event"] == "key_exhausted"
    assert payload["provider"] == "tavily"


async def test_notify_noop_without_webhook(monkeypatch) -> None:
    monkeypatch.setattr(settings, "alert_webhook_url", "")

    with respx.mock(base_url="https://hooks.test", assert_all_called=False) as mock:
        route = mock.post("/alert").mock(return_value=httpx.Response(200))
        await notify("key_exhausted", "x")

    assert not route.called


async def test_notify_swallows_failures(monkeypatch) -> None:
    monkeypatch.setattr(settings, "alert_webhook_url", WEBHOOK)

    with respx.mock(base_url="https://hooks.test") as mock:
        mock.post("/alert").mock(return_value=httpx.Response(500))
        await notify("key_exhausted", "x")  # must not raise
