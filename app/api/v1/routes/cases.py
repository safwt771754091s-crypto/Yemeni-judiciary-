"""Case submission and judgment endpoints - the core of the platform.

POST /cases/submit          - the full pipeline (claims + defences + evidence -> draft judgment)
GET  /cases                 - list cases (scoped to the caller)
GET  /cases/{id}            - case details with judgments
GET  /cases/{id}/judgments  - judgment history
POST /cases/{id}/evidence   - append evidence to an existing case
POST /cases/{id}/judgments/{jid}/approve - human-in-the-loop approval

Every read is filtered by the caller's case scope (see ``app.core.case_access``)
and every write requires the matching permission. A case the caller cannot see
answers 404, not 403: a 403 would confirm the file exists.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from app.api.deps import (
    CaseRepoDep,
    N8NDep,
    PipelineDep,
    require_permission,
)
from app.core.case_access import build_scope
from app.core.errors import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.schemas.case import (
    CaseJudgmentListResponse,
    CaseRecord,
    CaseStatusResponse,
    CaseSubmissionRequest,
    CaseSubmissionResponse,
    EvidenceItem,
)
from app.schemas.judgment import JudgmentDraft, JudgmentResponse, JudgmentStatus
from app.services.object_storage import ObjectStorageNotConfigured, object_storage

router = APIRouter(prefix="/cases", tags=["cases"])
logger = get_logger(__name__)


def _scope(user: dict[str, Any]):
    return build_scope(user)


#: A caller allowed to read case files; the scope below narrows *which* files.
CasesReadDep = Annotated[dict[str, Any], Depends(require_permission("cases.read"))]


@router.post(
    "/submit",
    response_model=CaseSubmissionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="تقديم دعوى واستخراج مسودة حكم قضائي",
    description=(
        "يستقبل دعوى المدعي وردود المدعى عليه والأدلة، ثم:\n"
        "1) يخزّن ملف القضية، 2) يسترجع المواد القانونية اليمنية ذات الصلة (RAG)، "
        "3) يقيّم الأدلة وفق قانون الإثبات اليمني، 4) يولّد مسودة حكم مُسنَدة إلى النصوص."
    ),
)
async def submit_case(
    payload: CaseSubmissionRequest,
    pipeline: PipelineDep,
    n8n: N8NDep,
    user: Annotated[dict[str, Any], Depends(require_permission("cases.write"))],
    x_n8n_secret: str | None = Header(default=None, alias="X-N8N-Secret"),
) -> CaseSubmissionResponse:
    # The n8n shared secret is an *additional* gate for the automation channel.
    # It is never the only one: an unset secret used to make the endpoint fully
    # open, so authentication above is what actually protects the route.
    if not n8n.inbound_allowed(x_n8n_secret):
        raise HTTPException(status_code=401, detail="X-N8N-Secret غير صحيح")

    response = await pipeline.submit(payload, scope=_scope(user))

    if response.judgment_id and response.judgment is not None:
        await n8n.emit_judgment(
            str(response.case.id),
            {
                "grounding_score": response.grounding_score,
                "confidence": None,
                "warnings": response.warnings,
                "citations": response.retrieved_articles,
                "draft": {"verdict": response.judgment.verdict.model_dump(mode="json")},
            },
        )
    return response


@router.get("", summary="قائمة القضايا")
async def list_cases(
    repository: CaseRepoDep,
    user: CasesReadDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    scope = _scope(user)
    cases = await repository.list_cases(limit=limit, offset=offset, scope=scope)
    return {
        "items": [CaseRecord.model_validate(c).model_dump(mode="json") for c in cases],
        "total": await repository.count_cases(scope=scope),
        "limit": limit,
        "offset": offset,
    }


@router.get("/{case_id}", response_model=CaseStatusResponse, summary="تفاصيل قضية")
async def get_case(
    case_id: uuid.UUID, repository: CaseRepoDep, user: CasesReadDep
) -> CaseStatusResponse:
    scope = _scope(user)
    case = await repository.get_case(str(case_id), scope=scope)
    if not case:
        raise NotFoundError("القضية غير موجودة")
    judgments = await repository.list_judgments(str(case_id), scope=scope)
    return CaseStatusResponse(
        case_id=case_id,
        status=str(case.get("status")),
        judgments=[_judgment_summary(j) for j in judgments],
    )


def _judgment_summary(record: dict) -> dict:
    """Map a stored judgment row onto the API summary shape.

    Postgres returns numeric columns as Decimal, which would serialize as a
    string; coercing here keeps grounding_score/confidence real JSON numbers.
    """
    return {
        "judgment_id": record["id"],
        "version": record["version"],
        "status": record["status"],
        "grounding_score": _as_float(record.get("grounding_score")),
        "confidence": _as_float(record.get("confidence")),
        "model": record.get("model"),
        "created_at": record.get("created_at"),
    }


def _as_float(value: object) -> float | None:
    return float(value) if value is not None else None


@router.get(
    "/{case_id}/judgments",
    response_model=CaseJudgmentListResponse,
    summary="سجل مسودات الحكم",
)
async def list_judgments(
    case_id: uuid.UUID, repository: CaseRepoDep, user: CasesReadDep
) -> CaseJudgmentListResponse:
    scope = _scope(user)
    case = await repository.get_case(str(case_id), scope=scope)
    if not case:
        raise NotFoundError("القضية غير موجودة")
    judgments = await repository.list_judgments(str(case_id), scope=scope)
    return CaseJudgmentListResponse(
        case_id=case_id,
        items=[_judgment_summary(j) for j in judgments],
    )


@router.get(
    "/{case_id}/judgments/{judgment_id}",
    response_model=JudgmentResponse,
    summary="استرجاع مسودة حكم كاملة",
)
async def get_judgment(
    case_id: uuid.UUID, judgment_id: uuid.UUID, repository: CaseRepoDep, user: CasesReadDep
) -> JudgmentResponse:
    record = await repository.get_judgment(str(judgment_id), scope=_scope(user))
    if not record or str(record["case_id"]) != str(case_id):
        raise NotFoundError("مسودة الحكم غير موجودة")
    draft = JudgmentDraft.model_validate(
        {
            "preamble": record.get("preamble") or {},
            "facts": record.get("facts") or {},
            "reasoning": record.get("reasoning") or {},
            "verdict": record.get("verdict") or {},
        }
    )
    return JudgmentResponse(
        judgment_id=judgment_id,
        case_id=case_id,
        version=record["version"],
        status=JudgmentStatus(record["status"]),
        draft=draft,
        markdown_ar=record.get("markdown_ar") or "",
        citations=record.get("citations") or [],
        confidence=float(record.get("confidence") or 0.0),
        grounding_score=float(record.get("grounding_score") or 0.0),
        warnings=record.get("warnings") or [],
        created_at=record.get("created_at"),
    )


@router.post(
    "/{case_id}/evidence",
    status_code=status.HTTP_201_CREATED,
    summary="إضافة أدلة إلى قضية قائمة",
)
async def add_evidence(
    case_id: uuid.UUID,
    items: list[EvidenceItem],
    repository: CaseRepoDep,
    user: Annotated[dict[str, Any], Depends(require_permission("cases.write"))],
) -> dict:
    scope = _scope(user)
    case = await repository.get_case(str(case_id), scope=scope)
    if not case:
        raise NotFoundError("القضية غير موجودة")
    if not items:
        raise ValidationError("لم يتم إرسال أي دليل")
    stored = await repository.add_evidence(
        str(case_id), [item.model_dump(mode="json") for item in items]
    )
    return {"case_id": str(case_id), "added": len(stored)}


@router.get("/{case_id}/evidence/{evidence_id}/file", summary="تنزيل أصل مرفق القضية")
async def download_case_evidence(
    case_id: uuid.UUID, evidence_id: uuid.UUID,
    repository: CaseRepoDep, user: CasesReadDep,
) -> Response:
    scope = _scope(user)
    case = await repository.get_case(str(case_id), scope=scope)
    if not case:
        raise NotFoundError("القضية غير موجودة")
    items = await repository.list_evidence(str(case_id), scope=scope)
    evidence = next((item for item in items if str(item.get("id")) == str(evidence_id)), None)
    if evidence is None:
        raise NotFoundError("المرفق غير موجود")
    storage_meta = (evidence.get("metadata") or {}).get("durable_storage") or {}
    key = storage_meta.get("key")
    if not key or storage_meta.get("provider") != "neon_object_storage":
        raise NotFoundError("لا يوجد أصل محفوظ لهذا المرفق")
    try:
        content = await object_storage.get_case_file(key=str(key))
    except ObjectStorageNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("الملف الأصلي غير موجود في مخزن الملفات") from exc
    filename = str(evidence.get("title") or "case-attachment")
    filename = "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in filename)
    media_type = str(evidence.get("mime_type") or "application/octet-stream")
    disposition = "attachment; filename*=UTF-8''" + quote(filename, safe="")
    return Response(content=content, media_type=media_type, headers={"Content-Disposition": disposition})


@router.post(
    "/{case_id}/judgments/{judgment_id}/approve",
    summary="اعتماد مسودة الحكم (مراجعة بشرية)",
)
async def approve_judgment(
    case_id: uuid.UUID,
    judgment_id: uuid.UUID,
    repository: CaseRepoDep,
    user: Annotated[dict[str, Any], Depends(require_permission("judgments.approve"))],
    decision: str = Query(default="approved", pattern="^(approved|rejected|final)$"),
) -> dict:
    """Record a human review decision and persist the new judgment status.

    The status write is the point of the endpoint: an approval that only reached
    the audit trail left the judgment at ``ai_generated``, so a consumer could
    not tell a reviewed judgment from an unreviewed draft.
    """
    scope = _scope(user)
    record = await repository.get_judgment(str(judgment_id), scope=scope)
    if not record or str(record["case_id"]) != str(case_id):
        raise NotFoundError("مسودة الحكم غير موجودة")

    updated = await repository.set_judgment_status(str(judgment_id), decision, scope=scope)
    if updated is None:  # pragma: no cover - the read above already proved it exists
        raise NotFoundError("مسودة الحكم غير موجودة")

    await repository.audit(
        "judgment",
        f"human_{decision}",
        str(judgment_id),
        actor=str(user.get("username") or ""),
        payload={
            "case_id": str(case_id),
            "previous_status": str(record.get("status")),
            "new_status": decision,
        },
    )
    return {
        "judgment_id": str(judgment_id),
        "case_id": str(case_id),
        "decision": decision,
        "status": decision,
        "note": "تم تحديث حالة المسودة وتسجيل قرار المراجعة البشرية في سجل التدقيق.",
    }
