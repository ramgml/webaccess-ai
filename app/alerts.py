"""Outbound alert notifications (generic JSON webhook).

Configured via ALERT_WEBHOOK_URL. Failures are swallowed and logged:
alerts must never break a search request.
"""

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


async def notify(event: str, message: str, **fields: object) -> None:
    """POST a JSON alert to the configured webhook, if any."""
    url = settings.alert_webhook_url
    if not url:
        return

    payload: dict[str, object] = {"event": event, "message": message, **fields}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json=payload)
    except Exception:  # noqa: BLE001 - alerting must never fail the request path
        logger.warning("alert webhook failed: %s", event, exc_info=True)
