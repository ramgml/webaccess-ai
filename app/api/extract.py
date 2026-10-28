"""POST /v1/extract: fetch full page content (markdown) through extract providers.

Same routing principles as /v1/search: explicit provider override, otherwise
quota-aware ordering; SearXNG-like last resort is Crawl4AI (unlimited).
"""

import asyncio
import math
import time
from datetime import UTC, datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.registry import get_extractor_class
from app.alerts import notify
from app.api.auth import require_agent_token
from app.api.common import classify_error, requested_types
from app.api.schemas import (
    AttemptModel,
    ExtractedPage,
    ExtractRequestModel,
    ExtractResponse,
)
from app.db.models import AgentToken, ApiKey, Provider
from app.db.session import get_session
from app.db.usage import record_attempt
from app.routing import cooldown
from app.routing.keys import get_active_key, mark_exhausted
from app.routing.quotas import next_reset
from app.routing.selector import extract_providers, get_by_type, pick_extractors
from app.security import decrypt_secret

router = APIRouter()

# Crawl4AI fetches pages in waves of MAX_CONCURRENCY (app/adapters/crawl4ai.py),
# so wall-clock cost grows with the number of waves, not with a single page.
# The first wave also pays for the browser launch, which is a fixed cost on a
# cold container (measured >40s on prod, ~9-18s per warm page).
PAGES_PER_WAVE = 3
PAGE_BUDGET_S = 20.0
COLD_START_S = 40.0
MAX_TIMEOUT_S = 120.0


def effective_timeout(timeout_s: float | None, url_count: int) -> float:
    """Budget for the whole request: an explicit value wins, otherwise waves + cold start."""
    if timeout_s is not None:
        return timeout_s
    waves = math.ceil(url_count / PAGES_PER_WAVE)
    return min(MAX_TIMEOUT_S, waves * PAGE_BUDGET_S + COLD_START_S)


async def cooling_retry_after(session: AsyncSession) -> float | None:
    """Seconds until some extract provider leaves cooldown, if all of them are cooling."""
    return cooldown.retry_after(provider.id for provider in await extract_providers(session))


@router.post("/v1/extract", response_model=ExtractResponse)
async def extract(
    payload: ExtractRequestModel,
    request: Request,
    token: Annotated[AgentToken, Depends(require_agent_token)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ExtractResponse:
    started = time.perf_counter()
    http: httpx.AsyncClient = request.app.state.http
    timeout_s = effective_timeout(payload.timeout_s, len(payload.urls))
    attempts: list[AttemptModel] = []
    tried: set[int] = set()
    query_repr = ", ".join(payload.urls)[:200]

    def note(
        provider: Provider,
        status: str,
        *,
        detail: str | None = None,
        http_status: int | None = None,
        latency_ms: int | None = None,
    ) -> None:
        attempts.append(AttemptModel(provider=provider.type, status=status, detail=detail))
        record_attempt(
            session,
            agent_token_id=token.id,
            provider_id=provider.id,
            query=query_repr,
            category="extract",
            status=status,
            http_status=http_status,
            latency_ms=latency_ms,
        )

    async def try_provider(
        provider: Provider,
        urls: list[str],
        remaining_s: float,
    ) -> list[ExtractedPage] | None:
        """Run one extractor on the still-missing urls; None means it never ran."""
        if provider.id in tried:
            return None
        tried.add(provider.id)

        extractor_cls = get_extractor_class(provider.type)
        if extractor_cls is None:
            attempts.append(AttemptModel(provider=provider.type, status="no_adapter"))
            return None

        api_key = ""
        key_row: ApiKey | None = None
        if extractor_cls.requires_api_key:
            key_row = await get_active_key(session, provider)
            if key_row is None:
                note(provider, "no_key")
                return None
            try:
                api_key = decrypt_secret(key_row.key_encrypted)
            except RuntimeError as exc:
                note(provider, "bad_key", detail=str(exc)[:200])
                return None

        extractor = extractor_cls(http, base_url=provider.base_url)
        attempt_started = time.perf_counter()
        try:
            async with asyncio.timeout(remaining_s):
                results = await extractor.extract(urls, api_key=api_key)
        except TimeoutError:
            latency_ms = int((time.perf_counter() - attempt_started) * 1000)
            cooldown.penalize(provider.id, "timeout")
            note(provider, "timeout", latency_ms=latency_ms)
            return None
        except Exception as exc:  # noqa: BLE001 - any adapter failure must not kill the chain
            latency_ms = int((time.perf_counter() - attempt_started) * 1000)
            status, http_status = classify_error(exc)
            if status == "exhausted" and key_row is not None:
                until = next_reset(datetime.now(UTC), provider.reset_day)
                mark_exhausted(key_row, until)
                await notify(
                    "key_exhausted",
                    f"{provider.type}: quota exhausted until {until.isoformat()}",
                    provider=provider.type,
                    until=until.isoformat(),
                )
            cooldown.penalize(provider.id, status)
            note(
                provider,
                status,
                detail=str(exc)[:200],
                http_status=http_status,
                latency_ms=latency_ms,
            )
            return None

        latency_ms = int((time.perf_counter() - attempt_started) * 1000)
        pages = [
            ExtractedPage(
                url=result.url,
                markdown=result.markdown,
                title=result.title,
                success=result.success,
                error=result.error,
            )
            for result in results
        ]
        served = sum(1 for page in pages if page.success)

        if served == 0:
            # Only a provider-level outage earns a cooldown; a page that resisted
            # a browserless fetch is a per-page miss and must not disable the
            # provider for every other request.
            if not extractor_cls.page_errors_are_normal or not pages:
                cooldown.penalize(provider.id, "error")
            note(
                provider,
                "error",
                detail=pages[0].error if pages else None,
                latency_ms=latency_ms,
            )
            return pages

        cooldown.clear(provider.id)
        status = "ok" if served == len(pages) else "partial"
        note(provider, status, latency_ms=latency_ms)
        return pages

    explicit: list[Provider] = []
    for provider_type in requested_types(payload):
        provider = await get_by_type(session, provider_type)
        if provider is None:
            raise HTTPException(status_code=400, detail=f"unknown provider: {provider_type}")
        if provider.capability != "extract":
            raise HTTPException(
                status_code=400, detail=f"provider '{provider_type}' does not support extract"
            )
        explicit.append(provider)

    candidates = explicit if explicit else await pick_extractors(session)
    if not candidates:
        # Distinguish "nothing configured" from "everything is cooling down after
        # a failure": the caller can retry the second case instead of giving up.
        retry_after_s = await cooling_retry_after(session)
        if retry_after_s is not None:
            raise HTTPException(
                status_code=503,
                headers={"Retry-After": str(math.ceil(retry_after_s))},
                detail={
                    "message": "all extract providers are cooling down",
                    "retry_after_s": retry_after_s,
                },
            )
        raise HTTPException(status_code=503, detail="no extract providers available")

    if explicit and payload.allow_fallback:
        seen = {provider.id for provider in explicit}
        candidates = [
            *explicit,
            *(provider for provider in await pick_extractors(session) if provider.id not in seen),
        ]

    # The chain is per page: a plain HTTP fetch handles static pages, and only
    # the pages it could not read are retried in the browser.
    deadline = started + timeout_s
    collected: dict[str, ExtractedPage] = {}
    failures: dict[str, ExtractedPage] = {}
    served_by: list[Provider] = []

    for provider in candidates:
        pending = [url for url in payload.urls if url not in collected]
        if not pending:
            break
        remaining_s = deadline - time.perf_counter()
        if remaining_s <= 0:
            note(provider, "timeout", detail="request budget exhausted")
            break
        pages = await try_provider(provider, pending, remaining_s)
        if not pages:
            continue
        for page in pages:
            if page.success:
                collected[page.url] = page
            else:
                failures[page.url] = page
        if any(page.success for page in pages):
            served_by.append(provider)

    await session.commit()
    took_ms = int((time.perf_counter() - started) * 1000)

    if collected or failures:
        pages = [
            collected.get(url)
            or failures.get(url)
            or ExtractedPage(url=url, success=False, error="not attempted")
            for url in payload.urls
        ]
        used = served_by[0] if served_by else candidates[0]
        return ExtractResponse(
            provider_used=used.type, attempts=attempts, pages=pages, took_ms=took_ms
        )

    raise HTTPException(
        status_code=503,
        detail={
            "message": "all extract providers failed",
            "attempts": [attempt.model_dump() for attempt in attempts],
        },
    )
