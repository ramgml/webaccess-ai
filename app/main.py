"""FastAPI application entrypoint."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.sessions import SessionMiddleware

from app import __version__
from app.admin.routes import router as admin_router
from app.api.extract import router as extract_router
from app.api.search import router as search_router
from app.api.stats import router as stats_router
from app.config import settings
from app.db.session import get_session


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    app.state.http = httpx.AsyncClient(
        # Upper bound only: each request is additionally bounded by its own
        # `timeout_s` (asyncio.timeout). Crawl4AI cold starts can take >10s.
        timeout=httpx.Timeout(60.0, connect=5.0),
        follow_redirects=True,
        headers={"User-Agent": f"webaccess-ai/{__version__}"},
    )
    try:
        yield
    finally:
        await app.state.http.aclose()


app = FastAPI(title="webaccess-ai search gateway", version=__version__, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.fernet_key or "dev-insecure",
    session_cookie="webaccess_admin",
    max_age=12 * 3600,
)
app.include_router(search_router)
app.include_router(extract_router)
app.include_router(stats_router)
app.include_router(admin_router)


@app.get("/")
async def index() -> RedirectResponse:
    return RedirectResponse("/admin")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness probe: process is up."""
    return {"status": "ok", "version": __version__}


@app.get("/readyz")
async def readyz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
    """Readiness probe: database is reachable."""
    try:
        await session.execute(text("SELECT 1"))
    except OperationalError:
        raise HTTPException(status_code=503, detail="database unreachable") from None
    return {"status": "ready"}
