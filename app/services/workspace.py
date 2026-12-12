"""Workspace service for role portals with court-aware authorization."""
from __future__ import annotations

from typing import Any

from app.core.case_access import build_scope
from app.core.errors import ForbiddenError, ValidationError
from app.core.logging import get_logger
from app.db.repositories import case_repository
from app.db.workspace_repository import WorkspaceRepository, workspace_repository
from app.schemas.workspace import (
    PORTAL_WORKSPACE_KINDS,
    WORKSPACE_KIND_LABELS_AR,
    WorkspaceItemCreate,
    WorkspaceItemList,
    WorkspaceItemOut,
    WorkspaceItemUpdate,
)
from app.services.auth import auth_service

logger = get_logger(__name__)

KIND_PERMISSIONS: dict[str, str] = {
    "session": "sessions.manage", "memo": "memos.review",
    "contract": "contracts.draft", "investigation": "prosecution.manage",
    "charge": "prosecution.manage", "note": "research.read",
    "execution_file": "execution.manage", "execution_action": "execution.manage",
    "registry_record": "registry.manage", "filing": "registry.manage",
}
SHARED_KINDS: frozenset[str] = frozenset({"session", "memo", "investigation", "charge", "execution_file", "execution_action", "registry_record", "filing"})


class WorkspaceService:
    def __init__(self, *, repository: WorkspaceRepository | None = None) -> None:
        self.repository = repository or workspace_repository

    async def list_items(
        self, user: dict[str, Any], *, portal: str | None = None,
        kind: str | None = None, status: str | None = None,
        case_id: str | None = None, limit: int = 50, offset: int = 0,
    ) -> WorkspaceItemList:
        kinds = self._allowed_kinds(user, portal=portal)
        if kind:
            if kind not in kinds:
                raise ForbiddenError("لا تملك صلاحية الوصول إلى هذا النوع من العناصر")
            kinds = [kind]
        if not kinds:
            return WorkspaceItemList(items=[], total=0)

        scope = build_scope(user)
        rows = await self.repository.list_items(
            kinds=kinds, owner_id=str(user["id"]),
            court_ids=list(scope.court_ids), shared_kinds=list(SHARED_KINDS),
            include_all_shared=scope.sees_every_case,
            status=status, case_id=case_id, limit=10000, offset=0,
        )
        # A linked workspace item inherits the case's authorization, not merely
        # its denormalized court_id. This closes stale/mislinked legacy records.
        visible: list[dict[str, Any]] = []
        for row in rows:
            if not await self._can_access(user, row):
                continue
            visible.append(row)
        return WorkspaceItemList(
            items=[self._to_out(r) for r in visible[offset:offset + limit]],
            total=len(visible),
        )

    async def get_item(self, user: dict[str, Any], item_id: str) -> WorkspaceItemOut:
        item = await self.repository.get(item_id)
        if item is None:
            from app.core.errors import NotFoundError
            raise NotFoundError("العنصر غير موجود")
        if not await self._can_access(user, item):
            raise ForbiddenError("لا تملك صلاحية الوصول إلى هذا العنصر")
        return self._to_out(item)

    async def create_item(
        self, user: dict[str, Any], payload: WorkspaceItemCreate
    ) -> WorkspaceItemOut:
        kind = payload.kind.value
        self._require_kind(user, kind)
        if kind == "session" and payload.scheduled_at is None:
            raise ValidationError("الجلسة تتطلب موعداً (scheduled_at)")

        scope = build_scope(user)
        linked_case = None
        if payload.case_id:
            linked_case = await case_repository.get_case(str(payload.case_id), scope=scope)
            if linked_case is None:
                raise ForbiddenError("لا تملك صلاحية ربط عنصر العمل بهذه القضية")
        court_id = str(linked_case.get("court_id")) if linked_case and linked_case.get("court_id") else (
            str(user.get("court_id")) if user.get("court_id") else None
        )
        if kind in SHARED_KINDS and not payload.case_id and not court_id and not scope.sees_every_case:
            raise ForbiddenError("لا يمكن إنشاء عنصر مشترك دون ارتباط بمحكمة محددة")

        item = await self.repository.create(
            owner_id=str(user["id"]), kind=kind, title=payload.title,
            case_id=str(payload.case_id) if payload.case_id else None,
            case_type=payload.case_type, court_id=court_id,
            status=payload.status.value, scheduled_at=payload.scheduled_at,
            body=payload.body, payload=payload.payload,
        )
        await case_repository.audit(
            "workspace", "created", str(item["id"]), actor=user["username"],
            payload={"kind": kind, "title": payload.title, "court_id": court_id},
        )
        return self._to_out(item)

    async def update_item(
        self, user: dict[str, Any], item_id: str, payload: WorkspaceItemUpdate
    ) -> WorkspaceItemOut:
        item = await self.repository.get(item_id)
        if item is None:
            from app.core.errors import NotFoundError
            raise NotFoundError("العنصر غير موجود")
        if not await self._can_access(user, item):
            raise ForbiddenError("لا تملك صلاحية تعديل هذا العنصر")
        changes = payload.model_dump(exclude_unset=True)
        if "status" in changes and changes["status"] is not None:
            changes["status"] = getattr(changes["status"], "value", changes["status"])
        scope = build_scope(user)
        updated = await self.repository.update(
            item_id, owner_id=str(user["id"]), court_ids=list(scope.court_ids),
            shared_kinds=list(SHARED_KINDS), include_all_shared=scope.sees_every_case,
            **changes,
        )
        await case_repository.audit(
            "workspace", "updated", item_id, actor=user["username"], payload=changes
        )
        return self._to_out(updated)

    async def delete_item(self, user: dict[str, Any], item_id: str) -> None:
        item = await self.repository.get(item_id)
        if item is None:
            from app.core.errors import NotFoundError
            raise NotFoundError("العنصر غير موجود")
        if not await self._can_access(user, item, write=True):
            raise ForbiddenError("لا تملك صلاحية حذف هذا العنصر")
        scope = build_scope(user)
        await self.repository.delete(
            item_id, owner_id=str(user["id"]), court_ids=list(scope.court_ids),
            shared_kinds=list(SHARED_KINDS), include_all_shared=scope.sees_every_case,
        )
        await case_repository.audit("workspace", "deleted", item_id, actor=user["username"])

    async def _can_access(
        self, user: dict[str, Any], item: dict[str, Any], *, write: bool = False
    ) -> bool:
        kind = item["kind"]
        self._require_kind(user, kind)
        scope = build_scope(user)
        if kind not in SHARED_KINDS:
            return str(item["owner_id"]) == str(user["id"])
        if str(item["owner_id"]) == str(user["id"]):
            owner_access = True
        else:
            owner_access = False
        if item.get("case_id"):
            case = await case_repository.get_case(str(item["case_id"]), scope=scope)
            # The linked case is authoritative; do not trust a stale workspace court_id.
            return case is not None
        if scope.sees_every_case:
            return True
        item_court = str(item.get("court_id") or "")
        return owner_access or bool(item_court and item_court in scope.court_ids)

    def _allowed_kinds(self, user: dict[str, Any], *, portal: str | None) -> list[str]:
        effective = set(auth_service.effective_permissions(user))
        allowed = [kind for kind, permission in KIND_PERMISSIONS.items() if permission in effective]
        if portal and portal in PORTAL_WORKSPACE_KINDS:
            portal_kinds = set(PORTAL_WORKSPACE_KINDS[portal])
            allowed = [k for k in allowed if k in portal_kinds]
        return allowed

    def _require_kind(self, user: dict[str, Any], kind: str) -> None:
        permission = KIND_PERMISSIONS.get(kind)
        if permission is None:
            raise ForbiddenError("نوع العنصر غير معروف")
        auth_service.require_permission(user, permission)

    @staticmethod
    def _to_out(row: dict[str, Any]) -> WorkspaceItemOut:
        return WorkspaceItemOut.model_validate({
            **row, "kind_label_ar": WORKSPACE_KIND_LABELS_AR.get(row["kind"], row["kind"])
        })


workspace_service = WorkspaceService()
