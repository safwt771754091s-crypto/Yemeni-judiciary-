"""The Phase Zero security gate: no default owner credential, no default secret export.

Both defects were "the safe value existed, but the default was the unsafe one".
These tests pin the default itself, not just the guarded path, because a future
change that restores the old default must fail here rather than in production.

No test prints, logs or asserts on a real secret value: the fixtures below are
throwaway strings, and where a password is checked it is only ever compared.
"""
from __future__ import annotations

import httpx
import pytest

from app.core.config import Settings
from app.core.permissions import Role
from app.core.security import KNOWN_DEFAULT_PASSWORDS, is_known_default_password
from app.db.repositories import case_repository
from app.db.user_repository import user_repository
from app.main import app
from app.services.auth import auth_service

OWNER = "owner"
# The published development seed. It is allowed outside production and must be
# refused inside it — both halves are asserted below.
DEV_SEED = "Owner@Yemen2026"
STRONG = "Qx7-Unique-Secret-2f9b"


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _token(client: httpx.AsyncClient, username: str, password: str) -> str:
    await auth_service.ensure_owner()
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


# --------------------------------------------------------------------------- #
# P0-1: the owner credential
# --------------------------------------------------------------------------- #
def test_the_shipped_default_is_no_longer_the_configured_default() -> None:
    """The field default must be empty, so nothing is inherited by accident."""
    assert Settings.model_fields["owner_password"].default == ""


def test_production_refuses_an_empty_owner_password() -> None:
    """A missing OWNER_PASSWORD is a misconfiguration, not a reason to seed a default."""
    settings = Settings(
        app_env="production", jwt_secret="a-strong-random-secret", owner_password=""
    )
    with pytest.raises(RuntimeError, match="OWNER_PASSWORD must be set"):
        _ = settings.owner_seed_password


@pytest.mark.parametrize("published", sorted(KNOWN_DEFAULT_PASSWORDS))
def test_production_refuses_every_published_default(published: str) -> None:
    settings = Settings(
        app_env="production", jwt_secret="a-strong-random-secret", owner_password=published
    )
    with pytest.raises(RuntimeError, match="published default"):
        _ = settings.owner_seed_password


def test_published_default_check_ignores_case_and_padding() -> None:
    """Otherwise 'owner@yemen2026 ' slips past a case-sensitive comparison."""
    assert is_known_default_password("  OWNER@YEMEN2026  ")
    assert not is_known_default_password(STRONG)


def test_production_refuses_a_weak_owner_password() -> None:
    settings = Settings(
        app_env="production", jwt_secret="a-strong-random-secret", owner_password="weakpass"
    )
    with pytest.raises(RuntimeError, match="too weak"):
        _ = settings.owner_seed_password


def test_production_accepts_a_strong_unique_owner_password() -> None:
    settings = Settings(
        app_env="production", jwt_secret="a-strong-random-secret", owner_password=STRONG
    )
    assert settings.owner_seed_password == STRONG


def test_the_development_seed_is_still_available_outside_production() -> None:
    """A fresh checkout and this suite must run with no configuration at all."""
    assert Settings(app_env="development", owner_password="").owner_seed_password == DEV_SEED
    assert Settings(app_env="test", owner_password="").owner_seed_password == DEV_SEED
    # An explicit value still wins.
    assert Settings(app_env="development", owner_password=STRONG).owner_seed_password == STRONG


def test_startup_validation_rejects_unsafe_production_configuration() -> None:
    with pytest.raises(RuntimeError, match="refusing to start"):
        Settings(
            app_env="production", jwt_secret="a-strong-random-secret", owner_password=""
        ).validate_production_settings()

    # The insecure JWT default is reported too, so an operator sees both at once.
    with pytest.raises(RuntimeError) as excinfo:
        Settings(
            app_env="production",
            jwt_secret="dev-insecure-change-me-in-production",
            owner_password="",
        ).validate_production_settings()
    message = str(excinfo.value)
    assert "JWT_SECRET" in message and "OWNER_PASSWORD" in message


def test_startup_validation_is_a_no_op_outside_production() -> None:
    Settings(app_env="development", owner_password="").validate_production_settings()


async def test_seeding_refuses_a_published_password_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard must be on the write path, not merely on the config property."""
    monkeypatch.setattr("app.services.auth.settings.app_env", "production")
    monkeypatch.setattr("app.services.auth.settings.jwt_secret", "a-strong-random-secret")
    monkeypatch.setattr("app.services.auth.settings.owner_password", DEV_SEED)
    before = len(user_repository._users)
    with pytest.raises(RuntimeError, match="published default"):
        await auth_service.ensure_owner()
    assert len(user_repository._users) == before, "no owner row may be written"


async def test_the_owner_can_change_the_seeded_password(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard that left no way to rotate the credential would be a trap."""
    token = await _token(client, OWNER, DEV_SEED)
    owner = next(u for u in user_repository._users.values() if u["username"] == OWNER)

    new_password = "R0tated-Unique-4c1e"
    await user_repository.set_password(owner["id"], new_password)

    old = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": DEV_SEED}
    )
    assert old.status_code == 401
    new = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": new_password}
    )
    assert new.status_code == 200
    assert new.json()["access_token"] != token


# --------------------------------------------------------------------------- #
# P0-2: the backup export
# --------------------------------------------------------------------------- #
async def test_export_default_contains_no_credential_material(
    client: httpx.AsyncClient,
) -> None:
    token = await _token(client, OWNER, DEV_SEED)
    response = await client.get("/api/v1/backup/export", headers=_auth(token))
    assert response.status_code == 200, response.text
    body = response.text
    snapshot = response.json()

    assert snapshot["includes_credentials"] is False
    assert all("password_hash" not in u for u in snapshot["data"]["users"])
    assert "pbkdf2_sha256$" not in body
    assert DEV_SEED not in body


async def test_credentials_require_an_explicit_request(client: httpx.AsyncClient) -> None:
    token = await _token(client, OWNER, DEV_SEED)
    response = await client.get(
        "/api/v1/backup/export?include_credentials=true", headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["includes_credentials"] is True


async def test_an_admin_cannot_export_credentials(client: httpx.AsyncClient) -> None:
    """``backup.manage`` is enough to take a snapshot, not to take the hashes.

    An admin holds the permission, so the permission check alone let them
    download every user's hash. Escalating to credential export is owner-only.
    """
    await user_repository.create(
        username="admin_x", password="Admin@123456", role=Role.ADMIN
    )
    token = await _token(client, "admin_x", "Admin@123456")

    # The snapshot itself stays available to an admin.
    assert (
        await client.get("/api/v1/backup/export", headers=_auth(token))
    ).status_code == 200

    refused = await client.get(
        "/api/v1/backup/export?include_credentials=true", headers=_auth(token)
    )
    assert refused.status_code == 403, refused.text
    assert "pbkdf2_sha256$" not in refused.text


async def test_a_viewer_cannot_export_at_all(client: httpx.AsyncClient) -> None:
    await user_repository.create(
        username="viewer_z", password="Viewer@123456", role=Role.VIEWER
    )
    token = await _token(client, "viewer_z", "Viewer@123456")
    for query in ("", "?include_credentials=true"):
        response = await client.get(f"/api/v1/backup/export{query}", headers=_auth(token))
        assert response.status_code == 403, response.text


async def test_export_without_a_token_is_401(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/backup/export")).status_code == 401


async def test_an_export_is_written_to_the_audit_log(client: httpx.AsyncClient) -> None:
    """Taking the whole platform must be attributable, whatever it contained."""
    token = await _token(client, OWNER, DEV_SEED)
    case_repository.reset_audit()

    assert (await client.get("/api/v1/backup/export", headers=_auth(token))).status_code == 200

    entries = [
        e for e in await case_repository.list_audit(limit=50) if e["entity"] == "backup"
    ]
    exported = [e for e in entries if e["action"] == "exported"]
    assert exported, "the export must leave an audit entry"
    entry = exported[0]
    assert entry["actor"] == OWNER
    assert entry["payload"]["include_credentials"] is False
    # The audit trail records the event, never the content.
    assert "password_hash" not in str(entry["payload"])


async def test_restore_of_credentials_is_owner_only(client: httpx.AsyncClient) -> None:
    """Supplying the hashes decides which credentials are valid — owner-only too."""
    await user_repository.create(
        username="admin_r", password="Admin@123456", role=Role.ADMIN
    )
    token = await _token(client, "admin_r", "Admin@123456")
    response = await client.post(
        "/api/v1/backup/restore",
        headers=_auth(token),
        json={
            "snapshot": {"format": "yemen-legal-backup", "data": {}},
            "include_credentials": True,
        },
    )
    assert response.status_code == 403, response.text


async def test_restore_without_credentials_deactivates_the_accounts(
    client: httpx.AsyncClient,
) -> None:
    """The safe default must be recoverable, not silently equivalent to no restore."""
    token = await _token(client, OWNER, DEV_SEED)
    created = await user_repository.create(
        username="editor_sec", password="Editor@123456", role=Role.EDITOR
    )

    exported = (await client.get("/api/v1/backup/export", headers=_auth(token))).json()
    assert all("password_hash" not in u for u in exported["data"]["users"])
    await user_repository.delete(created["id"])

    restored = await client.post(
        "/api/v1/backup/restore", headers=_auth(token), json={"snapshot": exported}
    )
    assert restored.status_code == 200, restored.text

    row = next(
        u for u in user_repository._users.values() if u["username"] == "editor_sec"
    )
    # No hash was in the file, so the account must not be usable until a reset.
    assert not row["is_active"]
    login = await client.post(
        "/api/v1/auth/login", json={"username": "editor_sec", "password": "Editor@123456"}
    )
    assert login.status_code == 401
