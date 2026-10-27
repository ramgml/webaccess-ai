"""Admin UI (Jinja2 + HTMX): dashboard, providers, keys, agent tokens, log."""

import hmac
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.queries import (
    daily_stats,
    list_keys,
    list_providers,
    list_tokens,
    provider_stats,
    recent_requests,
)
from app.config import settings
from app.db.models import AgentToken, ApiKey, Provider
from app.db.session import get_session
from app.security import encrypt_secret, hash_token, mask_secret

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(prefix="/admin", tags=["admin"])


def require_admin(request: Request) -> None:
    if not request.session.get("admin"):
        raise HTTPException(status_code=303, headers={"Location": "/admin/login"})


SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


def _render(
    request: Request,
    name: str,
    context: dict[str, object] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(request, name, context or {}, status_code=status_code)


# ── auth ──────────────────────────────────────────────────────────────────


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return _render(request, "admin/login.html")


@router.post("/login", response_class=HTMLResponse, response_model=None)
async def login_submit(
    request: Request, password: Annotated[str, Form()]
) -> HTMLResponse | RedirectResponse:
    if not hmac.compare_digest(password, settings.admin_password):
        return _render(request, "admin/login.html", {"error": "Неверный пароль"}, status_code=401)
    request.session["admin"] = True
    return RedirectResponse("/admin", status_code=303)


@router.post("/logout")
async def logout(request: Request) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


# ── dashboard ─────────────────────────────────────────────────────────────


@router.get("", response_class=HTMLResponse)
async def dashboard(request: Request, session: SessionDep, _: AdminDep) -> HTMLResponse:
    return _render(
        request,
        "admin/dashboard.html",
        {
            "stats": await provider_stats(session),
            "daily": await daily_stats(session),
            "recent": await recent_requests(session, limit=10),
        },
    )


# ── providers ─────────────────────────────────────────────────────────────


@router.get("/providers", response_class=HTMLResponse)
async def providers_page(request: Request, session: SessionDep, _: AdminDep) -> HTMLResponse:
    return _render(request, "admin/providers.html", {"stats": await provider_stats(session)})


@router.post("/providers/{provider_id}/toggle", response_class=HTMLResponse, response_model=None)
async def toggle_provider(
    provider_id: int, request: Request, session: SessionDep, _: AdminDep
) -> HTMLResponse | RedirectResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="provider not found")
    provider.enabled = not provider.enabled
    await session.commit()

    if request.headers.get("HX-Request") == "true":
        stats = await provider_stats(session)
        stat = next(s for s in stats if s.provider.id == provider_id)
        return templates.TemplateResponse(
            request, "admin/partials/provider_row.html", {"stat": stat}
        )
    return RedirectResponse("/admin/providers", status_code=303)


@router.post("/providers/{provider_id}/update")
async def update_provider(
    provider_id: int,
    session: SessionDep,
    _: AdminDep,
    monthly_quota: Annotated[str, Form()] = "",
    weight: Annotated[int, Form()] = 1,
    reset_day: Annotated[int, Form()] = 1,
) -> RedirectResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="provider not found")

    provider.monthly_quota = int(monthly_quota) if monthly_quota.strip() else None
    provider.weight = max(weight, 1)
    provider.reset_day = min(max(reset_day, 1), 28)
    await session.commit()
    return RedirectResponse("/admin/providers", status_code=303)


# ── api keys ──────────────────────────────────────────────────────────────


@router.get("/keys", response_class=HTMLResponse)
async def keys_page(request: Request, session: SessionDep, _: AdminDep) -> HTMLResponse:
    return _render(
        request,
        "admin/keys.html",
        {"keys": await list_keys(session), "providers": await list_providers(session)},
    )


@router.post("/keys")
async def add_key(
    session: SessionDep,
    _: AdminDep,
    provider_id: Annotated[int, Form()],
    api_key: Annotated[str, Form()],
) -> RedirectResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="provider not found")

    session.add(
        ApiKey(
            provider_id=provider.id,
            key_encrypted=encrypt_secret(api_key.strip()),
            key_mask=mask_secret(api_key.strip()),
            status="active",
        )
    )
    provider.enabled = True
    await session.commit()
    return RedirectResponse("/admin/keys", status_code=303)


@router.post("/keys/{key_id}/delete")
async def delete_key(key_id: int, session: SessionDep, _: AdminDep) -> RedirectResponse:
    key = await session.get(ApiKey, key_id)
    if key is not None:
        await session.delete(key)
        await session.commit()
    return RedirectResponse("/admin/keys", status_code=303)


@router.post("/keys/{key_id}/reset")
async def reset_key(key_id: int, session: SessionDep, _: AdminDep) -> RedirectResponse:
    key = await session.get(ApiKey, key_id)
    if key is not None:
        key.status = "active"
        key.exhausted_until = None
        await session.commit()
    return RedirectResponse("/admin/keys", status_code=303)


# ── agent tokens ──────────────────────────────────────────────────────────


@router.get("/tokens", response_class=HTMLResponse)
async def tokens_page(request: Request, session: SessionDep, _: AdminDep) -> HTMLResponse:
    return _render(request, "admin/tokens.html", {"tokens": await list_tokens(session)})


@router.post("/tokens", response_class=HTMLResponse)
async def create_token(
    request: Request,
    session: SessionDep,
    _: AdminDep,
    comment: Annotated[str, Form()] = "",
) -> HTMLResponse:
    token = "at_" + secrets.token_urlsafe(32)
    session.add(AgentToken(token_hash=hash_token(token), comment=comment.strip() or None))
    await session.commit()
    return _render(
        request,
        "admin/tokens.html",
        {"tokens": await list_tokens(session), "created_token": token},
    )


@router.post("/tokens/{token_id}/toggle")
async def toggle_token(token_id: int, session: SessionDep, _: AdminDep) -> RedirectResponse:
    agent_token = await session.get(AgentToken, token_id)
    if agent_token is not None:
        agent_token.enabled = not agent_token.enabled
        await session.commit()
    return RedirectResponse("/admin/tokens", status_code=303)


# ── request log ───────────────────────────────────────────────────────────


@router.get("/log", response_class=HTMLResponse)
async def log_page(request: Request, session: SessionDep, _: AdminDep) -> HTMLResponse:
    return _render(request, "admin/log.html", {"recent": await recent_requests(session, limit=200)})
