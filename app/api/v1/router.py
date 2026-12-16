"""v1 API router aggregation."""
from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.routes import (
    admin,
    agent_ops,
    agent_runtime,
    assistant,
    auth,
    backup,
    cases,
    health,
    ingestion,
    intake,
    judicial_office,
    portals,
    retrieval,
    workspace,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(agent_ops.router)
api_router.include_router(agent_runtime.router)
api_router.include_router(judicial_office.router)
api_router.include_router(backup.router)
api_router.include_router(portals.router)
api_router.include_router(assistant.router)
api_router.include_router(workspace.router)
api_router.include_router(ingestion.router)
api_router.include_router(retrieval.router)
api_router.include_router(intake.router)
api_router.include_router(cases.router)

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]