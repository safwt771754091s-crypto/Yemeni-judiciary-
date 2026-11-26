"""Court registry (سجل المحاكم).

A case file is isolated by court, so the court has to be a real entity rather
than a free-text label: two spellings of one court must resolve to one row, and
a user's court assignment must point at something stable. ``court_name`` stays
on ``cases`` for display and as a fallback for rows written before this registry
existed; ``cases.court_id`` is the authoritative link.

Follows the dual-mode contract of the other repositories: Postgres when
``SUPABASE_DB_URL`` is configured, an in-process store otherwise.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.text_utils import normalize_arabic
from app.db.pool import database

logger = get_logger(__name__)

_COURT_COLUMNS = (
    "id, code, name_ar, governorate, level, parent_id, is_active, created_at, updated_at"
)

#: Court levels (درجات المحاكم) accepted by the registry.
COURT_LEVELS: frozenset[str] = frozenset({"ابتدائية", "استئناف", "عليا", "متخصصة"})


def _now() -> datetime:
    return datetime.now(UTC)


class CourtRepository:
    """CRUD for the court registry."""

    def __init__(self) -> None:
        self._courts: dict[str, dict[str, Any]] = {}

    @property
    def persistent(self) -> bool:
        return settings.database_enabled

    async def list_courts(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        if self.persistent:
            sql = f"select {_COURT_COLUMNS} from courts"
            if not include_inactive:
                sql += " where is_active = true"
            rows = await database.fetch(sql + " order by level, name_ar")
            return [dict(r) for r in rows]
        courts = list(self._courts.values())
        if not include_inactive:
            courts = [c for c in courts if c.get("is_active", True)]
        return sorted(courts, key=lambda c: (c.get("level", ""), c.get("name_ar", "")))

    async def get(self, court_id: str | uuid.UUID) -> dict[str, Any] | None:
        if self.persistent:
            try:
                uid = uuid.UUID(str(court_id))
            except (ValueError, TypeError):
                return None
            row = await database.fetchrow(
                f"select {_COURT_COLUMNS} from courts where id = $1", uid
            )
            return dict(row) if row else None
        return self._courts.get(str(court_id))

    async def get_by_name(self, name_ar: str) -> dict[str, Any] | None:
        """Resolve a court by its Arabic name, tolerating spelling variants."""
        wanted = normalize_arabic(str(name_ar or ""))
        if not wanted:
            return None
        if self.persistent:
            row = await database.fetchrow(
                f"select {_COURT_COLUMNS} from courts where name_ar = $1", str(name_ar)
            )
            if row is not None:
                return dict(row)
            # Fall back to a normalised comparison so «محكمة» and «المحكمة»
            # resolve to the same row instead of creating a duplicate court.
            for court in await self.list_courts(include_inactive=True):
                if normalize_arabic(str(court.get("name_ar") or "")) == wanted:
                    return court
            return None
        for court in self._courts.values():
            if normalize_arabic(str(court.get("name_ar") or "")) == wanted:
                return court
        return None

    async def get_by_code(self, code: str) -> dict[str, Any] | None:
        if self.persistent:
            row = await database.fetchrow(
                f"select {_COURT_COLUMNS} from courts where code = $1", str(code)
            )
            return dict(row) if row else None
        for court in self._courts.values():
            if court.get("code") == code:
                return court
        return None

    async def resolve_id(self, *, court_id: str | None = None, name_ar: str | None = None) -> str | None:
        """The registry id for a court, from its id, code or Arabic name.

        Returns ``None`` when the court is not registered. Callers treat that as
        "court unknown" and keep the file out of every court's view rather than
        inventing an attribution.
        """
        if court_id:
            court = await self.get(court_id)
            if court is not None:
                return str(court["id"])
        if name_ar:
            court = await self.get_by_name(name_ar) or await self.get_by_code(name_ar)
            if court is not None:
                return str(court["id"])
        return None

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        name_ar = str(payload.get("name_ar") or "").strip()
        code = str(payload.get("code") or "").strip()
        if not name_ar:
            raise ValidationError("اسم المحكمة مطلوب")
        if not code:
            raise ValidationError("الرمز التعريفي للمحكمة مطلوب")
        level = str(payload.get("level") or "ابتدائية")
        if level not in COURT_LEVELS:
            raise ValidationError(f"درجة المحكمة غير معروفة: {level}")
        if await self.get_by_code(code):
            raise ConflictError(f"رمز المحكمة «{code}» مستخدم بالفعل")
        if await self.get_by_name(name_ar):
            raise ConflictError(f"المحكمة «{name_ar}» مسجَّلة بالفعل")

        record = {
            "id": uuid.uuid4(),
            "code": code,
            "name_ar": name_ar,
            "governorate": payload.get("governorate"),
            "level": level,
            "parent_id": payload.get("parent_id"),
            "is_active": bool(payload.get("is_active", True)),
            "created_at": _now(),
            "updated_at": _now(),
        }
        if self.persistent:
            row = await database.fetchrow(
                "insert into courts (code, name_ar, governorate, level, parent_id, is_active) "
                "values ($1, $2, $3, $4, $5, $6) "
                f"returning {_COURT_COLUMNS}",
                code,
                name_ar,
                payload.get("governorate"),
                level,
                uuid.UUID(str(payload["parent_id"])) if payload.get("parent_id") else None,
                record["is_active"],
            )
            return dict(row)
        self._courts[str(record["id"])] = record
        return dict(record)

    async def update(self, court_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = await self.get(court_id)
        if current is None:
            raise NotFoundError("المحكمة غير موجودة")
        level = payload.get("level")
        if level is not None and level not in COURT_LEVELS:
            raise ValidationError(f"درجة المحكمة غير معروفة: {level}")
        if self.persistent:
            row = await database.fetchrow(
                f"update courts set "
                "name_ar = coalesce($2, name_ar), "
                "governorate = coalesce($3, governorate), "
                "level = coalesce($4, level), "
                "is_active = coalesce($5, is_active) "
                f"where id = $1 returning {_COURT_COLUMNS}",
                uuid.UUID(str(court_id)),
                payload.get("name_ar"),
                payload.get("governorate"),
                level,
                payload.get("is_active"),
            )
            return dict(row)
        stored = self._courts[str(court_id)]
        for field_name in ("name_ar", "governorate", "level", "is_active"):
            if payload.get(field_name) is not None:
                stored[field_name] = payload[field_name]
        stored["updated_at"] = _now()
        return dict(stored)

    def reset(self) -> None:
        self._courts.clear()


court_repository = CourtRepository()
