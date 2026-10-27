"""POST /v1/search: try providers in order and return the first non-empty result set.

M2: candidate order = weight; explicit `provider` override supported.
M3 replaces candidate ordering with quota-aware weighted round-robin.
"""

import asyncio
import time
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import SearchRequest as ProviderSearchRequest
from app.adapters.registry import get_adapter_class
from app.api.auth import require_agent_token
from app.api.schemas import AttemptModel, ResultModel, SearchRequestModel, SearchResponse
from app.db.models import AgentToken, Provider
from app.db.session import get_session
from app.db.usage import record_attempt
from app.routing.selector import get_by_type, list_candidates

router = APIRouter()


def _requested_types(payload: SearchRequestModel) -> list[str]:
    if payload.provider is None:
        return []
    if isinstance(payload.provider, str):
        return [payload.provider]
    return payload.provider


def _classify_error(exc: Exception) -> tuple[str, int | None]:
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


@router.post("/v1/search", response_model=SearchResponse)
async def search(
    payload: SearchRequestModel,
    request: Request,
    token: Annotated[AgentToken, Depends(require_agent_token)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SearchResponse:
    started = time.perf_counter()
    http: httpx.AsyncClient = request.app.state.http
    attempts: list[AttemptModel] = []
    tried: set[int] = set()
    last_ok: Provider | None = None

    async def try_provider(
        provider: Provider, api_key: str = ""
    ) -> tuple[Provider, list[ResultModel]] | None:
        """Query one provider; records the attempt and returns results on success."""
        nonlocal last_ok
        if provider.id in tried:
            return None
        tried.add(provider.id)

        adapter_cls = get_adapter_class(provider.type)
        if adapter_cls is None:
            attempts.append(AttemptModel(provider=provider.type, status="no_adapter"))
            return None

        adapter = adapter_cls(http, base_url=provider.base_url)
        attempt_started = time.perf_counter()
        try:
            async with asyncio.timeout(payload.timeout_s):
                found = await adapter.search(
                    ProviderSearchRequest(
                        query=payload.query,
                        category=payload.category,
                        language=payload.language,
                        max_results=payload.max_results,
                        time_range=payload.time_range,
                    ),
                    api_key=api_key,
                )
        except TimeoutError:
            latency_ms = int((time.perf_counter() - attempt_started) * 1000)
            attempts.append(AttemptModel(provider=provider.type, status="timeout"))
            record_attempt(
                session,
                agent_token_id=token.id,
                provider_id=provider.id,
                query=payload.query,
                category=payload.category,
                status="timeout",
                latency_ms=latency_ms,
            )
            return None
        except Exception as exc:  # noqa: BLE001 - any adapter failure must not kill the chain
            latency_ms = int((time.perf_counter() - attempt_started) * 1000)
            status, http_status = _classify_error(exc)
            attempts.append(
                AttemptModel(provider=provider.type, status=status, detail=str(exc)[:200])
            )
            record_attempt(
                session,
                agent_token_id=token.id,
                provider_id=provider.id,
                query=payload.query,
                category=payload.category,
                status=status,
                http_status=http_status,
                latency_ms=latency_ms,
            )
            return None

        latency_ms = int((time.perf_counter() - attempt_started) * 1000)
        last_ok = provider
        if not found:
            attempts.append(AttemptModel(provider=provider.type, status="empty"))
            record_attempt(
                session,
                agent_token_id=token.id,
                provider_id=provider.id,
                query=payload.query,
                category=payload.category,
                status="empty",
                latency_ms=latency_ms,
            )
            return None

        attempts.append(AttemptModel(provider=provider.type, status="ok"))
        record_attempt(
            session,
            agent_token_id=token.id,
            provider_id=provider.id,
            query=payload.query,
            category=payload.category,
            status="ok",
            latency_ms=latency_ms,
        )
        return provider, [
            ResultModel(
                title=r.title,
                url=r.url,
                snippet=r.snippet,
                content=r.content,
                score=r.score,
            )
            for r in found
        ]

    explicit: list[Provider] = []
    for provider_type in _requested_types(payload):
        provider = await get_by_type(session, provider_type)
        if provider is None:
            raise HTTPException(status_code=400, detail=f"unknown provider: {provider_type}")
        explicit.append(provider)

    ordered = explicit or await list_candidates(session, payload.category)
    if not ordered:
        raise HTTPException(status_code=503, detail="no enabled providers for this category")

    outcome: tuple[Provider, list[ResultModel]] | None = None
    for provider in ordered:
        outcome = await try_provider(provider)
        if outcome is not None:
            break

    if outcome is None and explicit and payload.allow_fallback:
        for provider in await list_candidates(session, payload.category):
            outcome = await try_provider(provider)
            if outcome is not None:
                break

    await session.commit()
    took_ms = int((time.perf_counter() - started) * 1000)

    if outcome is not None:
        used, results = outcome
        return SearchResponse(
            provider_used=used.type, attempts=attempts, results=results, took_ms=took_ms
        )

    if last_ok is not None:
        return SearchResponse(
            provider_used=last_ok.type, attempts=attempts, results=[], took_ms=took_ms
        )

    raise HTTPException(
        status_code=503,
        detail={
            "message": "all providers failed",
            "attempts": [attempt.model_dump() for attempt in attempts],
        },
    )
