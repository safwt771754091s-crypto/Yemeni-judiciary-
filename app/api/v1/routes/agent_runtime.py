"""Owner-only execution API for bounded unified-agent tasks."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import OwnerDep
from app.services.agent_runtime import AgentTask, capability_status, execute_task

router = APIRouter(prefix="/admin/agent", tags=["operations-agent"])


class AgentTaskRequest(BaseModel):
    operation: str = Field(min_length=3, max_length=40)
    query: str | None = Field(default=None, max_length=1000)
    case_text: str | None = Field(default=None, max_length=200_000)
    filename: str | None = Field(default=None, max_length=255)
    file_base64: str | None = Field(default=None, max_length=36_000_000)
    top_k: int = Field(default=8, ge=1, le=20)


@router.get(
    "/capabilities",
    summary="القدرات المتاحة فعلياً للوكيل الموحد",
)
async def capabilities(_owner: OwnerDep) -> dict:
    return capability_status()


@router.post(
    "/execute",
    summary="تنفيذ مهمة آمنة بواسطة الوكيل الموحد",
    description=(
        "ينفذ العمليات المسموح بها فقط: التشخيص، البحث القانوني، تصنيف الدعوى، "
        "واستخراج الوثائق. لا يغيّر سجلات القضايا أو قاعدة البيانات أو الإنتاج."
    ),
)
async def execute(payload: AgentTaskRequest, _owner: OwnerDep) -> dict:
    try:
        return await execute_task(AgentTask.model_validate(payload.model_dump()))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
