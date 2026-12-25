"""Health and readiness endpoints."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter

from app.core.config import settings
from app.db.pool import database
from app.db.vector_store import vector_store
from app.llm.embeddings import embedding_provider
from app.llm.provider import llm_provider
from app.services.document_extraction import ocr_status

router = APIRouter(tags=["health"])


def _dsn_host(dsn: str | None) -> str | None:
    """Hostname of the configured database, without credentials.

    Surfacing only the host lets an operator confirm which database a live
    deployment reached without leaking the connection string or its password.
    """
    if not dsn:
        return None

    try:
        return urlsplit(dsn).hostname
    except ValueError:
        return None


@router.get("/health", summary="فحص صحة الخدمة")
async def health() -> dict:
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.app_env,
        "version": "1.0.0",
    }



async def _intake_worker_status() -> dict:
    worker_url = settings.intake_queue_worker_url
    configured = bool(worker_url and settings.intake_queue_token)
    if not configured:
        return {"configured": False, "available": False}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(4.0, connect=2.0)) as client:
            response = await client.get(
                f"{worker_url.rstrip('/')}/health/auth",
                headers={"Authorization": f"Bearer {settings.intake_queue_token}"},
            )
            if not response.is_success:
                return {"configured": True, "available": False, "http_status": response.status_code}
            data = response.json()
        required = (
            "queue_binding", "r2_binding", "ai_binding", "auth_configured",
            "callback_configured", "callback_target_valid",
        )
        checks = {name: data.get(name) is True for name in required}
        dispatch = data.get("ocr_dispatch")
        available = (
            data.get("status") == "ready"
            and all(checks.values())
            and dispatch == "cloudflare-workers-ai-moondream"
        )
        return {
            "configured": True,
            "available": available,
            **checks,
            "ocr_dispatch": dispatch if isinstance(dispatch, str) else None,
        }
    except Exception as exc:
        return {"configured": True, "available": False, "error": type(exc).__name__}


@router.get("/health/ready", summary="فحص الجاهزية والاعتماديات")
async def readiness() -> dict:
    db_ok = await database.healthy()
    intake_worker = await _intake_worker_status()
    ocr = ocr_status()
    ocr["async_provider"] = intake_worker.get("ocr_dispatch") if intake_worker.get("available") else None
    ocr["async_available"] = bool(intake_worker.get("available"))
    production = settings.app_env.strip().lower() == "production"
    intake_ok = intake_worker["available"] or (not intake_worker["configured"] and not production)
    ocr_ok = bool(ocr.get("available")) or (not settings.ocr_enabled and not production)
    dependencies_ok = (db_ok or not settings.database_enabled) and intake_ok and ocr_ok
    return {
        "status": "ready" if dependencies_ok else "degraded",
        "database": {
            "configured": settings.database_enabled,
            "connected": db_ok,
            "store": type(vector_store).__name__,
            "host": _dsn_host(settings.database_url),
        },
        "embeddings": {"provider": settings.embedding_provider, "model": embedding_provider.model},
        "llm": {"provider": llm_provider.name, "model": llm_provider.model},
        "retrieval": {
            "top_k": settings.retrieval_top_k,
            "vector_weight": settings.vector_weight,
            "keyword_weight": settings.keyword_weight,
        },
        "ocr": ocr,
        "intake_queue": intake_worker,
        "n8n": {"enabled": settings.n8n_enabled},
    }
