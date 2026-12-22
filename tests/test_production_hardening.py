import httpx
import pytest

from app.core.config import Settings
from app.main import app
from app.services.auth import auth_service


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def test_production_rejects_unbounded_dependencies() -> None:
    settings = Settings(app_env="production", owner_password="Qx7-Unique-Secret-2f9b")
    with pytest.raises(RuntimeError) as excinfo:
        settings.validate_production_settings()
    message = str(excinfo.value)
    assert "DATABASE_URL" in message
    assert "LLM_PROVIDER" in message
    assert "EMBEDDING_PROVIDER" in message
    assert "MAIL_PROVIDER" in message
    assert "REQUIRE_EMAIL_VERIFICATION" in message


async def test_security_headers_are_present(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "geolocation=()" in response.headers["permissions-policy"]


async def test_metrics_endpoint(client: httpx.AsyncClient) -> None:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert "http_requests_total" in response.text
    assert "app_uptime_seconds" in response.text


async def test_failed_login_lockout(client: httpx.AsyncClient, monkeypatch) -> None:
    monkeypatch.setattr(auth_service, "_failed_logins", {})
    monkeypatch.setattr(auth_service, "_login_locked_until", {})
    from app.core.config import settings

    monkeypatch.setattr(settings, "login_max_attempts", 3)
    for _ in range(3):
        response = await client.post(
            "/api/v1/auth/login",
            json={"username": "nobody", "password": "WrongPassword1"},
        )
        assert response.status_code in {401, 403}
    blocked = await client.post(
        "/api/v1/auth/login",
        json={"username": "nobody", "password": "WrongPassword1"},
    )
    assert blocked.status_code == 403
    assert "قفل" in blocked.text


async def test_logout_revokes_bearer_token(client: httpx.AsyncClient) -> None:
    await auth_service.ensure_owner()
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "owner", "password": "Owner@Yemen2026"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    logout = await client.post("/api/v1/auth/logout", headers=headers)
    assert logout.status_code == 204
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 401
