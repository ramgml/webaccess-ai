"""FastAPI application entrypoint."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.api.search import router as search_router
from app.db.session import get_session


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0),
        follow_redirects=True,
        headers={"User-Agent": f"webaccess-ai/{__version__}"},
    )
    try:
        yield
    finally:
        await app.state.http.aclose()


app = FastAPI(title="webaccess-ai search gateway", version=__version__, lifespan=lifespan)
app.include_router(search_router)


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
