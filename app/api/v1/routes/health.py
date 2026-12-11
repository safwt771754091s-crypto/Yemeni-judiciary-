"""Health and readiness endpoints."""
from __future__ import annotations

from urllib.parse import urlsplit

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


def _readiness_status(
    *,
    database_configured: bool,
    database_connected: bool,
    ocr: dict[str, object],
    llm_name: str,
    embedding_name: str,
) -> str:
    """Only report ready when the production-critical capabilities are real.

    The API can remain live for diagnostics while being operationally degraded.
    In-memory storage, mock reasoning, hash embeddings, or an unavailable OCR
    engine must never be presented as a ready legal-document platform.
    """
    if not database_configured or not database_connected:
        return "degraded"
    if ocr.get("enabled") and not ocr.get("available"):
        return "degraded"
    if not ocr.get("enabled"):
        return "degraded"
    if llm_name == "mock" or embedding_name == "hash":
        return "degraded"
    return "ready"


@router.get("/health/ready", summary="فحص الجاهزية والاعتماديات")
async def readiness() -> dict:
    db_ok = await database.healthy()
    ocr = ocr_status()
    llm_name = llm_provider.name
    embedding_name = settings.embedding_provider
    status = _readiness_status(
        database_configured=settings.database_enabled,
        database_connected=db_ok,
        ocr=ocr,
        llm_name=llm_name,
        embedding_name=embedding_name,
    )
    return {
        "status": status,
        "database": {
            "configured": settings.database_enabled,
            "connected": db_ok,
            "store": type(vector_store).__name__,
            "host": _dsn_host(settings.database_url),
        },
        "embeddings": {"provider": embedding_name, "model": embedding_provider.model},
        "llm": {"provider": llm_name, "model": llm_provider.model},
        "retrieval": {
            "top_k": settings.retrieval_top_k,
            "vector_weight": settings.vector_weight,
            "keyword_weight": settings.keyword_weight,
        },
        "ocr": ocr,
        "n8n": {"enabled": settings.n8n_enabled},
        "checks": {
            "durable_database": settings.database_enabled and db_ok,
            "semantic_embeddings": embedding_name != "hash",
            "real_llm": llm_name != "mock",
            "document_ocr": bool(ocr.get("enabled") and ocr.get("available")),
        },
    }
