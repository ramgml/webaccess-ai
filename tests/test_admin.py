"""Admin UI tests: auth flow, page rendering, provider/key/token updates."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.queries import DailyStats, ProviderStat
from app.config import settings
from app.db.models import ApiKey, Provider
from app.db.session import get_session
from app.main import app
from app.security import decrypt_secret


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.deleted: list[object] = []
        self.providers: dict[int, Provider] = {}

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        return None

    async def get(self, model: Any, pk: int) -> Any:
        if model is Provider:
            return self.providers.get(pk)
        return None

    async def delete(self, obj: object) -> None:
        self.deleted.append(obj)


def make_provider() -> Provider:
    return Provider(
        id=1,
        type="tavily",
        name="Tavily",
        monthly_quota=1000,
        reset_day=1,
        weight=1,
        categories=["general"],
        enabled=True,
    )


@pytest.fixture()
def fake_session() -> FakeSession:
    fake = FakeSession()
    fake.providers[1] = make_provider()
    return fake


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch, fake_session: FakeSession) -> Iterator[TestClient]:
    async def fake_provider_stats(session: AsyncSession) -> list[ProviderStat]:
        provider = fake_session.providers[1]
        return [ProviderStat(provider, used=100, remaining=900, ratio=0.1, active_keys=1)]

    async def fake_daily_stats(session: AsyncSession) -> DailyStats:
        return DailyStats(total=5, ok=4, errors=1)

    async def fake_recent(session: AsyncSession, limit: int = 20) -> list[tuple[Any, str | None]]:
        return []

    async def fake_list_keys(session: AsyncSession) -> list[tuple[Any, str | None]]:
        return []

    async def fake_list_tokens(session: AsyncSession) -> list[Any]:
        return []

    async def fake_list_providers(session: AsyncSession) -> list[Provider]:
        return [fake_session.providers[1]]

    monkeypatch.setattr("app.admin.routes.provider_stats", fake_provider_stats)
    monkeypatch.setattr("app.admin.routes.daily_stats", fake_daily_stats)
    monkeypatch.setattr("app.admin.routes.recent_requests", fake_recent)
    monkeypatch.setattr("app.admin.routes.list_keys", fake_list_keys)
    monkeypatch.setattr("app.admin.routes.list_tokens", fake_list_tokens)
    monkeypatch.setattr("app.admin.routes.list_providers", fake_list_providers)

    async def override_session() -> AsyncIterator[FakeSession]:
        yield fake_session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def login(client: TestClient) -> None:
    response = client.post(
        "/admin/login",
        data={"password": settings.admin_password},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_login_page_renders(client: TestClient) -> None:
    response = client.get("/admin/login")
    assert response.status_code == 200
    assert "Пароль администратора" in response.text


def test_admin_requires_login(client: TestClient) -> None:
    response = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"


def test_wrong_password_rejected(client: TestClient) -> None:
    response = client.post("/admin/login", data={"password": "wrong"})
    assert response.status_code == 401
    assert "Неверный пароль" in response.text


def test_dashboard_after_login(client: TestClient) -> None:
    login(client)
    response = client.get("/admin")
    assert response.status_code == 200
    assert "tavily" in response.text


def test_provider_pages_render(client: TestClient) -> None:
    login(client)
    for path in ("/admin/providers", "/admin/keys", "/admin/tokens", "/admin/log"):
        assert client.get(path).status_code == 200


def test_toggle_provider(client: TestClient, fake_session: FakeSession) -> None:
    login(client)
    response = client.post("/admin/providers/1/toggle", follow_redirects=False)
    assert response.status_code == 303
    assert fake_session.providers[1].enabled is False


def test_update_provider_quota(client: TestClient, fake_session: FakeSession) -> None:
    login(client)
    response = client.post(
        "/admin/providers/1/update",
        data={"monthly_quota": "500", "weight": "2", "reset_day": "5"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    provider = fake_session.providers[1]
    assert provider.monthly_quota == 500
    assert provider.weight == 2
    assert provider.reset_day == 5


def test_add_key_encrypts(client: TestClient, fake_session: FakeSession) -> None:
    login(client)
    response = client.post(
        "/admin/keys",
        data={"provider_id": "1", "api_key": "tvly-secret-key"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    added = [obj for obj in fake_session.added if isinstance(obj, ApiKey)]
    assert len(added) == 1
    key = added[0]
    assert key.key_encrypted != "tvly-secret-key"
    assert decrypt_secret(key.key_encrypted) == "tvly-secret-key"
    assert key.key_mask == "tvly…-key"
    assert fake_session.providers[1].enabled is True


def test_create_token_shows_it_once(client: TestClient) -> None:
    login(client)
    response = client.post("/admin/tokens", data={"comment": "test agent"})
    assert response.status_code == 200
    assert "at_" in response.text
    assert "Скопируйте сейчас" in response.text
