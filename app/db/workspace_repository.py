"""Repository for role-portal workspace items.

The repository applies the institutional visibility predicate in SQL and in
its in-process adapter. Personal items remain owner-only. Shared items are
visible to their owner, the owning court, or an explicitly all-courts scope.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.config import settings
from app.core.errors import ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.db.pool import database
from app.db.repositories import _jsonable

logger = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


class WorkspaceRepository:
    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    @property
    def persistent(self) -> bool:
        return settings.database_enabled

    async def create(
        self, *, owner_id: str, kind: str, title: str,
        case_id: str | None = None, case_type: str | None = None,
        court_id: str | None = None, status: str = "draft",
        scheduled_at: datetime | None = None, body: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.persistent:
            row = await database.fetchrow(
                "insert into portal_workspace_items "
                "(owner_id, kind, title, case_id, case_type, court_id, status, scheduled_at, body, payload) "
                "values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb) returning *",
                uuid.UUID(str(owner_id)), kind, title,
                uuid.UUID(str(case_id)) if case_id else None, case_type,
                uuid.UUID(str(court_id)) if court_id else None, status,
                scheduled_at, body, _jsonable(payload or {}),
            )
            return dict(row)
        item_id = str(uuid.uuid4())
        now = _now()
        record = {
            "id": item_id, "owner_id": str(owner_id), "kind": kind,
            "title": title, "case_id": str(case_id) if case_id else None,
            "case_type": case_type, "court_id": str(court_id) if court_id else None,
            "status": status, "scheduled_at": scheduled_at, "body": body,
            "payload": payload or {}, "created_at": now, "updated_at": now,
        }
        self._items[item_id] = record
        return dict(record)

    async def get(self, item_id: str) -> dict[str, Any] | None:
        if self.persistent:
            row = await database.fetchrow(
                "select * from portal_workspace_items where id = $1",
                uuid.UUID(str(item_id)),
            )
            return dict(row) if row else None
        record = self._items.get(str(item_id))
        return dict(record) if record else None

    async def list_items(
        self, *, kinds: list[str] | None = None, owner_id: str | None = None,
        court_ids: list[str] | None = None, shared_kinds: list[str] | None = None,
        include_all_shared: bool = False, status: str | None = None,
        case_id: str | None = None, limit: int = 50, offset: int = 0,
    ) -> list[dict[str, Any]]:
        if self.persistent:
            clauses: list[str] = []
            args: list[Any] = []
            if kinds:
                args.append(kinds)
                clauses.append(f"kind = any(${len(args)})")
            if owner_id:
                owner_arg = len(args) + 1
                args.append(uuid.UUID(str(owner_id)))
                if include_all_shared:
                    shared_arg = len(args) + 1
                    args.append(shared_kinds or [])
                    clauses.append(f"(owner_id = ${owner_arg} or kind = any(${shared_arg}))")
                else:
                    shared_arg = len(args) + 1
                    args.append(shared_kinds or [])
                    court_arg = len(args) + 1
                    args.append([uuid.UUID(str(c)) for c in (court_ids or [])])
                    clauses.append(
                        f"(owner_id = ${owner_arg} or "
                        f"(kind = any(${shared_arg}) and court_id = any(${court_arg}::uuid[])))"
                    )
            if status:
                args.append(status)
                clauses.append(f"status = ${len(args)}")
            if case_id:
                args.append(uuid.UUID(str(case_id)))
                clauses.append(f"case_id = ${len(args)}")
            where = f"where {' and '.join(clauses)}" if clauses else ""
            args.extend([limit, offset])
            rows = await database.fetch(
                "select * from portal_workspace_items " + where +
                f" order by coalesce(scheduled_at, created_at) desc limit ${len(args)-1} offset ${len(args)}",
                *args,
            )
            return [dict(r) for r in rows]

        rows = list(self._items.values())
        if kinds:
            rows = [r for r in rows if r["kind"] in kinds]
        if owner_id:
            def visible(row: dict[str, Any]) -> bool:
                if str(row["owner_id"]) == str(owner_id):
                    return True
                if row["kind"] not in (shared_kinds or []):
                    return False
                return include_all_shared or str(row.get("court_id") or "") in {
                    str(c) for c in (court_ids or [])
                }
            rows = [r for r in rows if visible(r)]
        if status:
            rows = [r for r in rows if r["status"] == status]
        if case_id:
            rows = [r for r in rows if r["case_id"] == str(case_id)]
        rows.sort(key=lambda r: r.get("scheduled_at") or r["created_at"], reverse=True)
        return [dict(r) for r in rows[offset:offset + limit]]


    async def _locked_authorization(self, conn: Any, item_id: str, user_id: str):
        """Lock current authorization inputs and return (item, user, scope).

        Lock order is user -> workspace item -> linked case. Account permission
        changes and case reassignment therefore serialize with this write.
        """
        from app.core.case_access import build_scope

        user_row = await conn.fetchrow(
            "select id, role, permissions, court_id, is_active "
            "from platform_users where id = $1 for update",
            uuid.UUID(str(user_id)),
        )
        if not user_row or not user_row["is_active"]:
            raise NotFoundError("العنصر غير موجود")
        user = dict(user_row)
        user["id"] = str(user["id"])
        if user.get("court_id"):
            court = await conn.fetchrow(
                "select name_ar from courts where id = $1 for share",
                user["court_id"],
            )
            user["courts"] = [court["name_ar"]] if court else []
        item_row = await conn.fetchrow(
            "select * from portal_workspace_items where id = $1 for update",
            uuid.UUID(str(item_id)),
        )
        if not item_row:
            raise NotFoundError("العنصر غير موجود")
        item = dict(item_row)
        case = None
        if item.get("case_id"):
            case_row = await conn.fetchrow(
                "select * from cases where id = $1 for update",
                item["case_id"],
            )
            if not case_row:
                raise NotFoundError("العنصر غير موجود")
            case = dict(case_row)
        scope = build_scope(user)
        return item, user, scope, case

    @staticmethod
    def _authorized(item: dict[str, Any], user: dict[str, Any], scope: Any,
                    case: dict[str, Any] | None) -> bool:
        from app.core.permissions import has_permission

        required = {
            "session": "sessions.manage", "memo": "memos.review",
            "contract": "contracts.draft", "investigation": "prosecution.manage",
            "charge": "prosecution.manage", "note": "research.read",
            "execution_file": "execution.manage", "execution_action": "execution.manage",
            "registry_record": "registry.manage", "filing": "registry.manage",
        }.get(item["kind"])
        if not required or not has_permission(user["role"], required, user.get("permissions") or []):
            return False
        if item.get("case_id"):
            return scope.allows(case)
        if item["kind"] not in {
            "session", "memo", "investigation", "charge", "execution_file",
            "execution_action", "registry_record", "filing"
        }:
            return str(item["owner_id"]) == str(user["id"])
        if scope.sees_every_case:
            return True
        return (
            str(item["owner_id"]) == str(user["id"])
            or bool(item.get("court_id") and str(item["court_id"]) in scope.court_ids)
        )

    async def update_authorized(self, item_id: str, user_id: str, *, user_context: dict[str, Any], **changes: Any) -> dict[str, Any]:
        if self.persistent:
            async with database.transaction() as conn:
                item, user, scope, case = await self._locked_authorization(conn, item_id, user_id)
                if not self._authorized(item, user, scope, case):
                    raise ForbiddenError("لا تملك صلاحية تعديل هذا العنصر")
                row = await conn.fetchrow(
                    "update portal_workspace_items set "
                    "title = coalesce($2, title), status = coalesce($3, status), "
                    "scheduled_at = coalesce($4, scheduled_at), body = coalesce($5, body), "
                    "payload = coalesce($6::jsonb, payload) where id = $1 returning *",
                    uuid.UUID(str(item_id)), changes.get("title"), changes.get("status"),
                    changes.get("scheduled_at"), changes.get("body"),
                    _jsonable(changes["payload"]) if changes.get("payload") is not None else None,
                )
                return dict(row)
        from app.core.case_access import build_scope
        from app.db.repositories import case_repository
        item = self._items.get(str(item_id))
        case = await case_repository.get_case(str(item["case_id"])) if item and item.get("case_id") else None
        if item is None:
            raise NotFoundError("العنصر غير موجود")
        if not self._authorized(item, user_context, build_scope(user_context), case):
            raise ForbiddenError("لا تملك صلاحية تعديل هذا العنصر")
        for field in ("title", "status", "scheduled_at", "body", "payload"):
            if changes.get(field) is not None:
                item[field] = changes[field]
        item["updated_at"] = _now()
        return dict(item)

    async def delete_authorized(self, item_id: str, user_id: str, *, user_context: dict[str, Any]) -> None:
        if self.persistent:
            async with database.transaction() as conn:
                item, user, scope, case = await self._locked_authorization(conn, item_id, user_id)
                if not self._authorized(item, user, scope, case):
                    raise ForbiddenError("لا تملك صلاحية حذف هذا العنصر")
                await conn.execute(
                    "delete from portal_workspace_items where id = $1",
                    uuid.UUID(str(item_id)),
                )
            return
        from app.core.case_access import build_scope
        from app.db.repositories import case_repository
        item = self._items.get(str(item_id))
        case = await case_repository.get_case(str(item["case_id"])) if item and item.get("case_id") else None
        if item is None:
            raise NotFoundError("العنصر غير موجود")
        if not self._authorized(item, user_context, build_scope(user_context), case):
            raise ForbiddenError("لا تملك صلاحية حذف هذا العنصر")
        self._items.pop(str(item_id), None)

    async def update(
        self, item_id: str, *, owner_id: str, court_ids: list[str],
        shared_kinds: list[str], include_all_shared: bool = False, **changes: Any
    ) -> dict[str, Any]:
        if self.persistent:
            row = await database.fetchrow(
                "update portal_workspace_items set "
                "title = coalesce($2, title), status = coalesce($3, status), "
                "scheduled_at = coalesce($4, scheduled_at), body = coalesce($5, body), "
                "payload = coalesce($6::jsonb, payload) "
                "where id = $1 and (owner_id = $7 or "
                "(kind = any($8::text[]) and ($9::boolean or court_id = any($10::uuid[])))) "
                "returning *",
                uuid.UUID(str(item_id)), changes.get("title"), changes.get("status"),
                changes.get("scheduled_at"), changes.get("body"),
                _jsonable(changes["payload"]) if changes.get("payload") is not None else None,
                uuid.UUID(str(owner_id)), shared_kinds, include_all_shared,
                [uuid.UUID(str(c)) for c in court_ids],
            )
            if row is None:
                raise NotFoundError("العنصر غير موجود")
            return dict(row)
        stored = self._items.get(str(item_id))
        if stored is None or not self._can_mutate(stored, owner_id, court_ids, shared_kinds, include_all_shared):
            raise NotFoundError("العنصر غير موجود")
        for field in ("title", "status", "scheduled_at", "body", "payload"):
            if changes.get(field) is not None:
                stored[field] = changes[field]
        stored["updated_at"] = _now()
        return dict(stored)

    @staticmethod
    def _can_mutate(item: dict[str, Any], owner_id: str, court_ids: list[str],
                    shared_kinds: list[str], include_all_shared: bool) -> bool:
        if str(item.get("owner_id")) == str(owner_id):
            return True
        return (item.get("kind") in shared_kinds and
                (include_all_shared or str(item.get("court_id") or "") in {str(c) for c in court_ids}))

    async def delete(
        self, item_id: str, *, owner_id: str, court_ids: list[str],
        shared_kinds: list[str], include_all_shared: bool = False
    ) -> None:
        if self.persistent:
            result = await database.execute(
                "delete from portal_workspace_items where id = $1 and (owner_id = $2 or "
                "(kind = any($3::text[]) and ($4::boolean or court_id = any($5::uuid[]))))",
                uuid.UUID(str(item_id)), uuid.UUID(str(owner_id)), shared_kinds,
                include_all_shared, [uuid.UUID(str(c)) for c in court_ids],
            )
            if not result.endswith(" 1"):
                raise NotFoundError("العنصر غير موجود")
        else:
            item = self._items.get(str(item_id))
            if item is None or not self._can_mutate(item, owner_id, court_ids, shared_kinds, include_all_shared):
                raise NotFoundError("العنصر غير موجود")
            self._items.pop(str(item_id), None)

    def reset(self) -> None:
        self._items.clear()


workspace_repository = WorkspaceRepository()
