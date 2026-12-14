"""Owner-only operational agent endpoints."""
from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import OwnerDep
from app.services.agent_ops import run_diagnostics

router = APIRouter(prefix="/admin/agent", tags=["operations-agent"])


@router.get(
    "/diagnostics",
    summary="تشخيص الوكيل التقني لحالة المنصة",
    description="فحوصات تشغيلية للقراءة فقط؛ لا تغيّر قاعدة البيانات أو إعدادات الإنتاج.",
)
async def diagnostics(_owner: OwnerDep) -> dict:
    return await run_diagnostics()
