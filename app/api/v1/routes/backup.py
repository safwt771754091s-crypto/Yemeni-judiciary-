"""Backup and restore endpoints (النسخة الاحتياطية).

GET  /backup/summary   - what a snapshot would contain (no payload)
GET  /backup/export    - download a full JSON snapshot
POST /backup/restore   - restore a snapshot (optionally replace existing data)

All endpoints require the ``backup.manage`` permission (owner, admin), because a
snapshot carries every case, user and conversation on the platform.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import BackupDep, CurrentUserDep, require_owner, require_permission
from app.db.repositories import case_repository
from app.schemas.backup import BackupSummary, RestoreResult

router = APIRouter(prefix="/backup", tags=["backup"])


class RestoreRequest(BaseModel):
    """Body for POST /backup/restore — the snapshot plus its options."""

    snapshot: dict[str, Any] = Field(description="محتوى النسخة الاحتياطية (JSON)")
    replace: bool = Field(
        default=False,
        description="حذف البيانات الحالية قبل الاستعادة (استبدال كامل)",
    )
    dry_run: bool = Field(
        default=False,
        description="التحقق فقط دون كتابة أي بيانات",
    )
    include_credentials: bool = Field(
        default=False,
        description=(
            "استعادة بصمات كلمات المرور من النسخة (يتطلب صلاحية المالك). "
            "مُعطَّل افتراضياً: تُستعاد الحسابات معطَّلة حتى يُعاد تعيين كلمتها."
        ),
    )


@router.get(
    "/summary",
    response_model=BackupSummary,
    summary="ملخص النسخة الاحتياطية الحالية",
    dependencies=[Depends(require_permission("backup.manage"))],
)
async def summary(backup: BackupDep, user: CurrentUserDep) -> BackupSummary:
    return await backup.summary()


@router.get(
    "/export",
    summary="تنزيل نسخة احتياطية كاملة (JSON)",
    dependencies=[Depends(require_permission("backup.manage"))],
)
async def export(
    backup: BackupDep,
    user: CurrentUserDep,
    include_credentials: bool = Query(
        default=False,
        description=(
            "تضمين بصمات كلمات المرور (PBKDF2) لاستعادة الحسابات. "
            "مُعطَّل افتراضياً: النسخة تُشارَك للفحص بلا أسرار. "
            "يتطلب صلاحية المالك."
        ),
    ),
) -> Response:
    # A snapshot without hashes restores accounts as inactive, which is
    # recoverable; a leaked snapshot with hashes is an offline-cracking target for
    # every account on the platform. Exporting them is therefore an owner-only
    # action, not something an admin's backup permission implies.
    if include_credentials:
        require_owner(user)
    snapshot = await backup.export(include_credentials=include_credentials)
    body = backup.export_bytes(snapshot)
    stamp = snapshot.created_at.strftime("%Y%m%d-%H%M%S")
    # Exporting the whole platform is exactly the kind of access that must be
    # attributable afterwards, whatever it contained.
    await case_repository.audit(
        "backup",
        "exported",
        None,
        actor=user.get("username"),
        payload={
            "include_credentials": include_credentials,
            "counts": snapshot.counts.model_dump(),
        },
    )
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="yemen-legal-backup-{stamp}.json"'
        },
    )


@router.post(
    "/restore",
    response_model=RestoreResult,
    status_code=status.HTTP_200_OK,
    summary="استعادة نسخة احتياطية",
    dependencies=[Depends(require_permission("backup.manage"))],
)
async def restore(payload: RestoreRequest, backup: BackupDep, user: CurrentUserDep) -> RestoreResult:
    # Reinstating stored password hashes is the same escalation as exporting
    # them: it lets whoever supplies the file decide which credentials are valid.
    if payload.include_credentials:
        require_owner(user)
    return await backup.restore(
        payload.snapshot,
        replace=payload.replace,
        dry_run=payload.dry_run,
        include_credentials=payload.include_credentials,
    )
