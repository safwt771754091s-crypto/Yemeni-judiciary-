"""Readiness must not call a demo or partially configured deployment ready."""

from app.api.v1.routes.health import _readiness_status


def test_missing_database_is_degraded_even_if_other_services_are_configured():
    assert _readiness_status(
        database_configured=False,
        database_connected=False,
        ocr={"enabled": True, "available": True},
        llm_name="openai",
        embedding_name="openai",
    ) == "degraded"


def test_disconnected_database_is_degraded():
    assert _readiness_status(
        database_configured=True,
        database_connected=False,
        ocr={"enabled": True, "available": True},
        llm_name="openai",
        embedding_name="openai",
    ) == "degraded"


def test_missing_ocr_is_degraded():
    assert _readiness_status(
        database_configured=True,
        database_connected=True,
        ocr={"enabled": True, "available": False},
        llm_name="openai",
        embedding_name="openai",
    ) == "degraded"


def test_disabled_ocr_is_degraded_for_document_platform():
    assert _readiness_status(
        database_configured=True,
        database_connected=True,
        ocr={"enabled": False, "available": False},
        llm_name="openai",
        embedding_name="openai",
    ) == "degraded"


def test_mock_llm_is_degraded():
    assert _readiness_status(
        database_configured=True,
        database_connected=True,
        ocr={"enabled": True, "available": True},
        llm_name="mock",
        embedding_name="openai",
    ) == "degraded"


def test_hash_embeddings_are_degraded():
    assert _readiness_status(
        database_configured=True,
        database_connected=True,
        ocr={"enabled": True, "available": True},
        llm_name="openai",
        embedding_name="hash",
    ) == "degraded"


def test_all_real_critical_services_are_ready():
    assert _readiness_status(
        database_configured=True,
        database_connected=True,
        ocr={"enabled": True, "available": True},
        llm_name="openai",
        embedding_name="openai",
    ) == "ready"
