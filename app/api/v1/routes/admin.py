"""Platform administration endpoints: sections, courts, laws and articles.

Sections (أقسام المنصة)
    GET    /admin/sections
    POST   /admin/sections
    PATCH  /admin/sections/{id}
    DELETE /admin/sections/{id}

Courts (سجل المحاكم)
    GET    /admin/courts
    POST   /admin/courts
    PATCH  /admin/courts/{id}
    GET    /admin/quarantine            - cases whose court was never recorded

Laws (القوانين)
    GET    /admin/laws
    GET    /admin/laws/{id}
    PATCH  /admin/laws/{id}
    DELETE /admin/laws/{id}
    POST   /admin/laws/ingest

Articles (المواد)
    GET    /admin/laws/{id}/articles
    PATCH  /admin/articles/{id}
    DELETE /admin/articles/{id}

Every mutation is written to the audit log with the acting user.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field

from app.api.deps import AdminDep, CaseRepoDep, CurrentUserDep, require_permission
from app.core.case_access import VISIBILITY_QUARANTINE, CaseScope, build_scope
from app.core.errors import ForbiddenError, ValidationError
from app.db.court_repository import court_repository
from app.schemas.auth import SectionCreate, SectionOut, SectionUpdate
from app.schemas.case import CaseRecord
from app.schemas.common import LegalSourceType
from app.schemas.legal import LegalDocumentUpdate
from app.services.portal import page_permission_matrix

router = APIRouter(prefix="/admin", tags=["admin"])


def _require_any(user: dict[str, Any], *permissions: str) -> None:
    """Allow the call when the user holds at least one of ``permissions``."""
    from app.core.permissions import has_permission

    if any(has_permission(user["role"], p, user.get("permissions") or []) for p in permissions):
        return
    raise ForbiddenError(
        "لا تملك الصلاحية المطلوبة (" + " أو ".join(permissions) + ") لتنفيذ هذه العملية"
    )


async def _audit(
    user: dict[str, Any], entity: str, action: str, entity_id: str, payload: dict[str, Any]
) -> None:
    from app.db.repositories import case_repository

    await case_repository.audit(entity, action, entity_id, actor=user["username"], payload=payload)


def _quarantine_scope(user: dict[str, Any]) -> CaseScope:
    """The scope used to reach the quarantine queue.

    Reviewing legacy files is its own grant: it must not be a side effect of
    reading every court's live files, and it must not be inherited from an
    administrative role. An owner holds it because the owner holds everything.
    """
    from app.core.permissions import has_permission

    if not has_permission(
        user["role"], "cases.review_quarantine", user.get("permissions") or []
    ):
        raise ForbiddenError(
            "مراجعة القضايا القديمة تتطلب صلاحية cases.review_quarantine"
        )
    return build_scope(user)


class CourtCreate(BaseModel):
    code: str = Field(min_length=2, max_length=60, description="رمز ثابت مثل sanaa_primary")
    name_ar: str = Field(min_length=2, max_length=200, description="اسم المحكمة")
    governorate: str | None = Field(default=None, max_length=120)
    level: str = Field(default="ابتدائية", description="ابتدائية|استئناف|عليا|متخصصة")
    parent_id: uuid.UUID | None = None
    is_active: bool = True


class CourtUpdate(BaseModel):
    name_ar: str | None = Field(default=None, min_length=2, max_length=200)
    governorate: str | None = Field(default=None, max_length=120)
    level: str | None = None
    is_active: bool | None = None


class ArticleUpdate(BaseModel):
    content_ar: str | None = Field(default=None, min_length=1)
    article_number: str | None = None
    article_label: str | None = None
    heading_ar: str | None = None


class IngestLawRequest(BaseModel):
    source_type: LegalSourceType
    title_ar: str = Field(min_length=2, max_length=500)
    text: str = Field(min_length=10)
    law_number: str | None = None
    promulgation_year: int | None = Field(default=None, ge=1900, le=2100)
    source_url: str | None = None
    section_id: str | None = None


# --------------------------------------------------------------------------- #
# Monitoring
# --------------------------------------------------------------------------- #
@router.get("/overview", summary="نظرة عامة على حالة النظام (لوحة المشرف)")
async def overview(admin: AdminDep, user: CurrentUserDep) -> dict:
    return await admin.overview(user)


@router.get(
    "/page-permissions",
    summary="صلاحيات الصفحات لكل دور (نمط Harvey)",
    description="يرجع كل صفحة محمية والصلاحية التي تفتحها، مع صلاحيات كل دور.",
    dependencies=[Depends(require_permission("portal.admin"))],
)
async def page_permissions() -> dict:
    return page_permission_matrix()


@router.get("/audit", summary="سجل التدقيق ومراقبة الطلبات")
async def audit_trail(
    admin: AdminDep,
    user: CurrentUserDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    entity: str | None = Query(default=None),
) -> list[dict]:
    return await admin.audit_trail(user, limit=limit, offset=offset, entity=entity)


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
@router.get("/sections", summary="قائمة أقسام المنصة")
async def list_sections(
    admin: AdminDep,
    user: CurrentUserDep,
    include_inactive: bool = Query(default=True),
) -> list[SectionOut]:
    rows = await admin.list_sections(user, include_inactive=include_inactive)
    return [SectionOut(**{k: r[k] for k in SectionOut.model_fields if k in r}) for r in rows]


@router.post(
    "/sections",
    response_model=SectionOut,
    status_code=status.HTTP_201_CREATED,
    summary="إضافة قسم جديد",
)
async def create_section(payload: SectionCreate, admin: AdminDep, user: CurrentUserDep) -> SectionOut:
    section = await admin.create_section(user, payload.model_dump())
    return SectionOut(**{k: section[k] for k in SectionOut.model_fields if k in section})


@router.patch(
    "/sections/{section_id}",
    response_model=SectionOut,
    summary="تعديل قسم",
)
async def update_section(
    section_id: str, payload: SectionUpdate, admin: AdminDep, user: CurrentUserDep
) -> SectionOut:
    changes = payload.model_dump(exclude_unset=True)
    section = await admin.update_section(user, section_id, changes)
    return SectionOut(**{k: section[k] for k in SectionOut.model_fields if k in section})


@router.delete(
    "/sections/{section_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="حذف قسم",
)
async def delete_section(section_id: str, admin: AdminDep, user: CurrentUserDep) -> None:
    await admin.delete_section(user, section_id)


# --------------------------------------------------------------------------- #
# Courts (سجل المحاكم) and the quarantine review queue
# --------------------------------------------------------------------------- #
@router.get("/courts", summary="قائمة المحاكم المسجَّلة")
async def list_courts(
    user: CurrentUserDep,
    include_inactive: bool = Query(default=False),
) -> list[dict[str, Any]]:
    # The registry is not litigant data, so any account that may read cases may
    # read it: a lawyer needs it to know which court a filing belongs to.
    _require_any(user, "cases.read")
    return await court_repository.list_courts(include_inactive=include_inactive)


@router.post(
    "/courts",
    status_code=status.HTTP_201_CREATED,
    summary="تسجيل محكمة جديدة",
)
async def create_court(payload: CourtCreate, user: CurrentUserDep) -> dict[str, Any]:
    _require_any(user, "users.write")
    court = await court_repository.create(payload.model_dump())
    await _audit(user, "court", "created", str(court["id"]), {"name_ar": court["name_ar"]})
    return court


@router.patch("/courts/{court_id}", summary="تعديل بيانات محكمة")
async def update_court(
    court_id: str, payload: CourtUpdate, user: CurrentUserDep
) -> dict[str, Any]:
    _require_any(user, "users.write")
    court = await court_repository.update(court_id, payload.model_dump(exclude_unset=True))
    await _audit(user, "court", "updated", court_id, payload.model_dump(exclude_unset=True))
    return court


@router.get(
    "/quarantine",
    summary="قضايا في نطاق المراجعة (محكمة غير محددة)",
    description=(
        "القضايا القديمة التي لم تُسجَّل محكمتها. لا تُمنح تلقائياً لأي محكمة، "
        "ولا تُحذف؛ تُراجع وتُسند إلى محكمة عبر PATCH /admin/cases/{id}/court."
    ),
)
async def list_quarantine(
    repository: CaseRepoDep,
    user: CurrentUserDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    scope = _quarantine_scope(user)
    cases = await repository.list_cases(limit=limit, offset=offset, scope=scope)
    # Only the quarantine rows belong in this queue; the scope may also admit the
    # reviewer's own live cases, which are not what this endpoint reports.
    quarantined = [
        c for c in cases
        if str(c.get("visibility") or "") == VISIBILITY_QUARANTINE
    ]
    return {
        "items": [CaseRecord.model_validate(c).model_dump(mode="json") for c in quarantined],
        "limit": limit,
        "offset": offset,
    }


class CourtAssignment(BaseModel):
    court_id: uuid.UUID = Field(description="المحكمة التي تُسند إليها القضية")


@router.patch(
    "/cases/{case_id}/court",
    summary="إسناد قضية إلى محكمة (إخراجها من نطاق المراجعة)",
)
async def assign_case_court(
    case_id: uuid.UUID,
    payload: CourtAssignment,
    repository: CaseRepoDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    scope = _quarantine_scope(user)
    court = await court_repository.get(payload.court_id)
    if court is None:
        raise ValidationError("المحكمة غير مسجَّلة في السجل")
    case = await repository.get_case(str(case_id), scope=scope)
    if case is None:
        raise ForbiddenError("القضية غير موجودة أو خارج نطاق المراجعة")
    updated = await repository.assign_court(
        str(case_id), str(court["id"]), court_name=str(court["name_ar"])
    )
    await _audit(
        user,
        "case",
        "court_assigned",
        str(case_id),
        {"court_id": str(court["id"]), "court_name": court["name_ar"]},
    )
    return CaseRecord.model_validate(updated).model_dump(mode="json")


# --------------------------------------------------------------------------- #
# Laws
# --------------------------------------------------------------------------- #
@router.get("/laws", summary="قائمة القوانين في قاعدة البيانات")
async def list_laws(
    admin: AdminDep,
    user: CurrentUserDep,
    source_type: str | None = Query(default=None),
    section_id: str | None = Query(default=None),
) -> list[dict]:
    return await admin.list_documents(user, source_type=source_type, section_id=section_id)


@router.post(
    "/laws/ingest",
    status_code=status.HTTP_201_CREATED,
    summary="إدخال نص قانون كامل إلى قاعدة البيانات (فهرسة وتضمين)",
    dependencies=[Depends(require_permission("corpus.ingest"))],
)
async def ingest_law(payload: IngestLawRequest, admin: AdminDep, user: CurrentUserDep) -> dict:
    return await admin.ingest(user, **payload.model_dump())


@router.get("/laws/{document_id}", summary="بيانات قانون واحد")
async def get_law(document_id: str, admin: AdminDep, user: CurrentUserDep) -> dict:
    return await admin.get_document(user, document_id)


@router.patch("/laws/{document_id}", summary="تعديل بيانات قانون")
async def update_law(
    document_id: str, payload: LegalDocumentUpdate, admin: AdminDep, user: CurrentUserDep
) -> dict:
    return await admin.update_document(user, document_id, payload.model_dump(exclude_unset=True))


@router.delete(
    "/laws/{document_id}",
    summary="حذف قانون وكل مواده",
    dependencies=[Depends(require_permission("laws.delete"))],
)
async def delete_law(document_id: str, admin: AdminDep, user: CurrentUserDep) -> dict:
    removed = await admin.delete_document(user, document_id)
    return {"deleted": True, "articles_removed": removed}


# --------------------------------------------------------------------------- #
# Articles
# --------------------------------------------------------------------------- #
@router.get("/laws/{document_id}/articles", summary="مواد قانون معيّن")
async def list_articles(
    document_id: str,
    admin: AdminDep,
    user: CurrentUserDep,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None),
) -> list[dict]:
    return await admin.list_articles(
        user, document_id, limit=limit, offset=offset, search=search
    )


@router.patch("/articles/{article_id}", summary="تعديل نص مادة وإعادة تضمينها")
async def update_article(
    article_id: str, payload: ArticleUpdate, admin: AdminDep, user: CurrentUserDep
) -> dict:
    return await admin.update_article(user, article_id, payload.model_dump(exclude_unset=True))


@router.delete(
    "/articles/{article_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="حذف مادة",
)
async def delete_article(article_id: str, admin: AdminDep, user: CurrentUserDep) -> None:
    await admin.delete_article(user, article_id)
