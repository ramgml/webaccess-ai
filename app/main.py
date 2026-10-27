"""FastAPI application entrypoint."""

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.db.session import get_session

app = FastAPI(title="webaccess-ai search gateway", version=__version__)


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
