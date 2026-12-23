"""Security and routing tests for asynchronous PDF intake jobs."""
from __future__ import annotations

import httpx
import pytest

from fastapi import HTTPException

from app.main import app
from app.api.v1.routes.intake_jobs import _owner_id


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_async_intake_job_creation_requires_login(client):
    response = await client.post(
        "/api/v1/cases/intake/jobs",
        json={"object_keys": ["intake/owner/example/document.pdf"]},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_internal_worker_registration_rejects_missing_token(client):
    response = await client.post(
        "/api/v1/internal/intake-jobs/register",
        json={
            "job_id": "d7a0f85d-cbd3-4c4b-9256-c76d25e1b7a1",
            "file_index": 0,
            "object_key": "intake/owner/example/document.pdf",
            "page_count": 1,
        },
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_internal_worker_page_callback_rejects_missing_token(client):
    response = await client.post(
        "/api/v1/internal/intake-jobs/page",
        json={
            "job_id": "d7a0f85d-cbd3-4c4b-9256-c76d25e1b7a1",
            "file_index": 0,
            "page_index": 0,
            "extracted_text": "نص عربي تجريبي من الصفحة",
        },
    )
    assert response.status_code == 401



@pytest.mark.asyncio
async def test_internal_tesseract_ocr_endpoint_rejects_missing_token(client):
    response = await client.post(
        "/api/v1/internal/intake-jobs/ocr",
        content=b"not-an-image",
        headers={
            "Content-Type": "image/png",
            "X-Intake-Job": "d7a0f85d-cbd3-4c4b-9256-c76d25e1b7a1",
            "X-Intake-File": "0",
            "X-Intake-Page": "0",
        },
    )
    assert response.status_code == 401



def test_owner_id_uses_stable_authenticated_user_id():
    assert _owner_id({"id": "user-123", "username": "judge"}) == "user-123"


def test_owner_id_fails_closed_without_stable_identity():
    with pytest.raises(HTTPException) as error:
        _owner_id({"username": "judge"})
    assert error.value.status_code == 401
