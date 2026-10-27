"""Smoke tests for health endpoints."""

from fastapi.testclient import TestClient

from app import __version__
from app.main import app


def test_healthz_returns_ok() -> None:
    client = TestClient(app)
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}
