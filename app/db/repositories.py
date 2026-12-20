"""Repositories for cases, evidence and judgments.

A single class serves both storage modes: when SUPABASE_DB_URL is configured the
rows live in Postgres; otherwise an in-process store keeps the API fully usable
for development, demos and the test-suite.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
from pydantic import BaseModel

from app.core.case_access import (
    VISIBILITY_COURT,
    VISIBILITY_QUARANTINE,
    CaseScope,
    unrestricted_scope,
)
from app.core.case_status import CASE_STATUSES
from app.core.config import settings
from app.core.errors import ForbiddenError, ValidationError
from app.core.logging import get_logger
from app.db.pool import database

logger = get_logger(__name__)


def _is_uuid(value: str | None) -> bool:
    """Whether ``value`` is a real UUID, so it can be bound to a uuid column."""
    if not value:
        return False
    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError):
        return False
    return True


def _now() -> datetime:
    return datetime.now(UTC)


def _jsonable(value: Any) -> Any:
    """Make a value safe to bind to a jsonb parameter.

    Pydantic models are dumped in JSON mode and containers are mapped
    recursively, so callers can pass schema objects without worrying about the
    storage boundary.
    """
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [_jsonable(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


class CaseRepository:
    def __init__(self) -> None:
        self._cases: dict[str, dict[str, Any]] = {}
        self._evidence: dict[str, list[dict[str, Any]]] = {}
        self._judgments: dict[str, list[dict[str, Any]]] = {}
        #: Bounded in-process audit trail (newest kept) for offline monitoring.
        self._audit: list[dict[str, Any]] = []
        self._audit_cap = 500

    @property
    def persistent(self) -> bool:
        return settings.database_enabled

    # -- cases -------------------------------------------------------------
    async def create_case(
        self,
        payload: dict[str, Any],
        *,
        scope: CaseScope | None = None,
    ) -> dict[str, Any]:
        """Persist a case file, recording its owner and its court.

        ``scope`` identifies the submitting user so the row records who owns it.
        A system caller (the pipeline) passes no scope and the row is written
        without an owner.

        ``court_id`` is resolved from the payload when the caller named a court,
        and otherwise from the submitter's own court assignment. When neither
        yields a registered court the row is written as ``quarantine``: it is
        then reachable only by its owner and by an explicit quarantine reviewer,
        never by every court, because an unknown court cannot be attributed.
        """
        owner_id = scope.user_id if scope is not None else None
        court_id = await self._resolve_court(payload, scope)
        visibility = payload.get("visibility") or (
            VISIBILITY_COURT if court_id else VISIBILITY_QUARANTINE
        )
        if self.persistent:
            try:
                return await self._create_case_pg(
                    payload, owner_id=owner_id, court_id=court_id, visibility=visibility
                )
            except asyncpg.UniqueViolationError as exc:
                raise ValidationError(
                    f"رقم القضية «{payload.get('case_number')}» مسجَّل مسبقاً",
                    details=str(exc),
                ) from exc

        case_id = str(uuid.uuid4())
        record = {
            **payload,
            "id": case_id,
            "jurisdiction": payload.get("jurisdiction", settings.jurisdiction),
            "status": payload.get("status", "submitted"),
            "created_by": owner_id,
            "court_id": court_id,
            "visibility": visibility,
            "created_at": _now(),
            "updated_at": _now(),
        }
        self._cases[case_id] = record
        return record

    async def _resolve_court(
        self, payload: dict[str, Any], scope: CaseScope | None
    ) -> str | None:
        """The registered court for a new case, or ``None`` when it is unknown."""
        from app.db.court_repository import court_repository

        explicit = payload.get("court_id")
        if explicit:
            resolved = await court_repository.resolve_id(court_id=str(explicit))
            if resolved:
                if scope is not None and not scope.may_file_into(resolved):
                    raise ForbiddenError("لا تملك صلاحية فتح قضية في محكمة أخرى")
                return resolved
        resolved = await court_repository.resolve_id(name_ar=payload.get("court_name"))
        if resolved:
            if scope is not None and not scope.may_file_into(resolved):
                raise ForbiddenError("لا تملك صلاحية فتح قضية في محكمة أخرى")
            return resolved
        # Fall back to the submitter's own court: a clerk filing on their court's
        # behalf does not repeat the court name in every payload.
        if scope is not None and len(scope.court_ids) == 1:
            return next(iter(scope.court_ids))
        return None

    async def _create_case_pg(
        self,
        payload: dict[str, Any],
        *,
        owner_id: str | None = None,
        court_id: str | None = None,
        visibility: str = VISIBILITY_COURT,
    ) -> dict[str, Any]:
        payload = {k: _jsonable(v) for k, v in payload.items()}
        row = await database.fetchrow(
            """
            insert into cases (
                case_number, case_type, court_name, circuit, judge_name, jurisdiction,
                status, plaintiff_name, plaintiff_details, defendant_name, defendant_details,
                plaintiff_claims, defendant_responses, subject_matter, claim_value, currency,
                facts_summary, extra, created_by, court_id, visibility
            ) values ($1,$2,$3,$4,$5,$6,$7::case_status,$8,$9::jsonb,$10,$11::jsonb,
                      $12::jsonb,$13::jsonb,$14,$15,$16,$17,$18::jsonb,$19,$20,$21)
            returning *
            """,
            payload.get("case_number"),
            payload["case_type"],
            payload["court_name"],
            payload.get("circuit"),
            payload.get("judge_name"),
            payload.get("jurisdiction", settings.jurisdiction),
            payload.get("status", "submitted"),
            payload["plaintiff_name"],
            payload.get("plaintiff_details") or {},
            payload["defendant_name"],
            payload.get("defendant_details") or {},
            payload.get("plaintiff_claims") or [],
            payload.get("defendant_responses") or [],
            payload.get("subject_matter"),
            payload.get("claim_value"),
            payload.get("currency", "YER"),
            payload.get("facts_summary"),
            payload.get("extra") or {},
            uuid.UUID(owner_id) if owner_id else None,
            uuid.UUID(court_id) if court_id else None,
            visibility,
        )
        return dict(row)

    async def get_case(
        self, case_id: str, *, scope: CaseScope | None = None
    ) -> dict[str, Any] | None:
        """Fetch one case, or ``None`` when it does not exist *or* is out of scope.

        The two conditions deliberately return the same value: a caller that
        cannot see a case must not learn from a distinct error that it exists.
        """
        if self.persistent:
            row = await database.fetchrow("select * from cases where id = $1", uuid.UUID(case_id))
            case = dict(row) if row else None
        else:
            case = self._cases.get(case_id)
        if case is None:
            return None
        if scope is not None and not scope.allows(case):
            return None
        return case

    async def list_cases(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        scope: CaseScope | None = None,
    ) -> list[dict[str, Any]]:
        """Cases the scope may read, newest first."""
        if scope is None:
            scope = unrestricted_scope()
        if self.persistent:
            if scope.sees_every_case:
                rows = await database.fetch(
                    "select * from cases order by created_at desc limit $1 offset $2",
                    limit,
                    offset,
                )
                return [dict(r) for r in rows]
            # SQL narrows, Python decides. The prefilter is a strict superset of
            # what the scope admits (owner, assignee, same court, quarantine), so
            # it never hides a row the scope would allow; the authoritative
            # predicate still runs below because the rules span jsonb and
            # role-derived case types that SQL cannot express without duplicating
            # them. Paging happens after filtering so a restricted caller does not
            # receive short pages.
            rows = await database.fetch(
                """
                select * from cases
                 where created_by = $1
                    or extra -> 'assignees' @> to_jsonb($1::text)
                    or court_id = any($2::uuid[])
                    or (visibility = 'quarantine' and $3::boolean)
                 order by created_at desc
                """,
                uuid.UUID(scope.user_id) if _is_uuid(scope.user_id) else None,
                [uuid.UUID(c) for c in scope.court_ids if _is_uuid(c)],
                scope.reviews_quarantine,
            )
            records = [r for r in (dict(x) for x in rows) if scope.allows(r)]
            return records[offset : offset + limit]
        records = sorted(self._cases.values(), key=lambda c: c["created_at"], reverse=True)
        visible = [c for c in records if scope.allows(c)]
        return visible[offset : offset + limit]

    async def count_cases(self, *, scope: CaseScope | None = None) -> int:
        if scope is None:
            scope = unrestricted_scope()
        if scope.sees_every_case:
            if self.persistent:
                return int(await database.fetchval("select count(*) from cases") or 0)
            return len(self._cases)
        return len(await self.list_cases(limit=10_000, scope=scope))

    async def assign_court(
        self, case_id: str, court_id: str, *, court_name: str | None = None
    ) -> dict[str, Any] | None:
        """Attach a case to a registered court and take it out of quarantine.

        This is the only path that resolves a legacy file's court, and it is a
        deliberate reviewer action, never an automatic inference. The court name
        is refreshed alongside the id so the display value and the authoritative
        link cannot drift apart.
        """
        if self.persistent:
            row = await database.fetchrow(
                "update cases set court_id = $2, court_name = coalesce($3, court_name), "
                "visibility = 'court', updated_at = now() "
                "where id = $1 returning *",
                uuid.UUID(case_id),
                uuid.UUID(court_id),
                court_name,
            )
            return dict(row) if row else None
        record = self._cases.get(case_id)
        if record is None:
            return None
        record["court_id"] = court_id
        if court_name:
            record["court_name"] = court_name
        record["visibility"] = VISIBILITY_COURT
        record["updated_at"] = _now()
        return dict(record)

    async def update_case_status(
        self, case_id: str, status: str, *, scope: CaseScope | None = None
    ) -> dict[str, Any] | None:
        if scope is not None and await self.get_case(case_id, scope=scope) is None:
            return None
        # Reject a status the database enum does not define. The in-memory store
        # would otherwise accept it and the failure would surface only in
        # production, on the persistent path, as a 500.
        if status not in CASE_STATUSES:
            raise ValidationError(
                f"حالة غير معروفة «{status}»؛ القيم المقبولة: {', '.join(sorted(CASE_STATUSES))}"
            )
        if self.persistent:
            row = await database.fetchrow(
                "update cases set status = $2::case_status where id = $1 returning *",
                uuid.UUID(case_id),
                status,
            )
            return dict(row) if row else None
        if case_id in self._cases:
            self._cases[case_id]["status"] = status
            self._cases[case_id]["updated_at"] = _now()
            return dict(self._cases[case_id])
        return None

    # -- evidence ----------------------------------------------------------
    async def add_evidence(self, case_id: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return []
        if self.persistent:
            stored: list[dict[str, Any]] = []
            async with database.transaction() as conn:
                for item in items:
                    row = await conn.fetchrow(
                        """
                        insert into case_evidence (
                            case_id, submitted_by, evidence_type, title, description, proof_category,
                            strength, admissibility, weight, document_ref, mime_type, file_size,
                            sha256, extracted_text, metadata
                        ) values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::jsonb)
                        returning *
                        """,
                        uuid.UUID(case_id),
                        item.get("submitted_by", "plaintiff"),
                        item.get("evidence_type", "document"),
                        item["title"],
                        item.get("description"),
                        item.get("proof_category"),
                        item.get("strength"),
                        item.get("admissibility"),
                        item.get("weight"),
                        item.get("document_ref"),
                        item.get("mime_type"),
                        item.get("file_size"),
                        item.get("sha256"),
                        item.get("extracted_text"),
                        item.get("metadata") or {},
                    )
                    stored.append(dict(row))
            return stored

        stored = []
        for item in items:
            record = {
                **item,
                "id": str(uuid.uuid4()),
                "case_id": case_id,
                "created_at": _now(),
            }
            stored.append(record)
        self._evidence.setdefault(case_id, []).extend(stored)
        return stored

    async def update_evidence_assessment(
        self, case_id: str, assessments: list[dict[str, Any]]
    ) -> None:
        """Persist the engine's evidentiary weighing back onto the evidence rows."""
        if not assessments:
            return
        if self.persistent:
            async with database.transaction() as conn:
                for item in assessments:
                    await conn.execute(
                        """
                        update case_evidence
                           set strength = coalesce($3, strength),
                               admissibility = coalesce($4, admissibility),
                               weight = coalesce($5, weight),
                               proof_category = coalesce($6, proof_category)
                         where case_id = $1 and title = $2
                        """,
                        uuid.UUID(case_id),
                        item["title"],
                        item.get("strength"),
                        item.get("admissibility"),
                        item.get("weight"),
                        item.get("proof_category"),
                    )
            return
        for record in self._evidence.get(case_id, []):
            for item in assessments:
                if record["title"] == item["title"]:
                    record.update(
                        {
                            k: item[k]
                            for k in ("strength", "admissibility", "weight", "proof_category")
                            if item.get(k) is not None
                        }
                    )

    async def update_evidence_storage(
        self, evidence_id: str, *, document_ref: str, sha256: str, file_size: int
    ) -> dict[str, Any] | None:
        """Attach an uploaded private object to one already-persisted evidence row."""
        if self.persistent:
            row = await database.fetchrow(
                """
                update case_evidence
                   set document_ref = $2, sha256 = $3, file_size = $4
                 where id = $1
                returning *
                """,
                uuid.UUID(evidence_id),
                document_ref,
                sha256,
                file_size,
            )
            return dict(row) if row else None
        for case_items in self._evidence.values():
            for record in case_items:
                if str(record.get("id")) == str(evidence_id):
                    record.update(
                        {"document_ref": document_ref, "sha256": sha256, "file_size": file_size}
                    )
                    return dict(record)
        return None

    async def list_evidence(
        self, case_id: str, *, scope: CaseScope | None = None
    ) -> list[dict[str, Any]]:
        # Evidence is the most sensitive record in the file (medical reports,
        # contracts, witness statements), so it follows the case's boundary. The
        # guard lives here rather than only in a route so that a future caller
        # cannot read it unscoped by accident.
        if scope is not None and await self.get_case(case_id, scope=scope) is None:
            return []
        if self.persistent:
            rows = await database.fetch(
                "select * from case_evidence where case_id = $1 order by created_at",
                uuid.UUID(case_id),
            )
            return [dict(r) for r in rows]
        return list(self._evidence.get(case_id, []))

    # -- judgments ---------------------------------------------------------
    async def next_version(self, case_id: str) -> int:
        if self.persistent:
            value = await database.fetchval(
                "select coalesce(max(version), 0) + 1 from judgments where case_id = $1",
                uuid.UUID(case_id),
            )
            return int(value or 1)
        return len(self._judgments.get(case_id, [])) + 1

    async def save_judgment(self, case_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        payload = {k: _jsonable(v) for k, v in payload.items()}
        version = payload.get("version") or await self.next_version(case_id)
        if self.persistent:
            row = await database.fetchrow(
                """
                insert into judgments (
                    case_id, version, status, language, model, preamble, facts, reasoning,
                    verdict, citations, evidence_analysis, markdown_ar, confidence,
                    grounding_score, warnings, raw_llm
                ) values ($1,$2,$3::judgment_status,$4,$5,$6::jsonb,$7::jsonb,$8::jsonb,$9::jsonb,
                          $10::jsonb,$11::jsonb,$12,$13,$14,$15::jsonb,$16::jsonb)
                returning *
                """,
                uuid.UUID(case_id),
                version,
                payload.get("status", "ai_generated"),
                payload.get("language", "ar"),
                payload.get("model"),
                payload.get("preamble") or {},
                payload.get("facts") or {},
                payload.get("reasoning") or {},
                payload.get("verdict") or {},
                payload.get("citations") or [],
                payload.get("evidence_analysis") or [],
                payload.get("markdown_ar"),
                payload.get("confidence"),
                payload.get("grounding_score"),
                payload.get("warnings") or [],
                payload.get("raw_llm") or {},
            )
            return dict(row)

        record = {
            **payload,
            "id": str(uuid.uuid4()),
            "case_id": case_id,
            "version": version,
            "status": payload.get("status", "ai_generated"),
            "created_at": _now(),
        }
        self._judgments.setdefault(case_id, []).append(record)
        return record

    async def get_judgment(
        self, judgment_id: str, *, scope: CaseScope | None = None
    ) -> dict[str, Any] | None:
        """One judgment, or ``None`` when it does not exist or its case is out of scope."""
        if self.persistent:
            row = await database.fetchrow(
                "select * from judgments where id = $1", uuid.UUID(judgment_id)
            )
            record = dict(row) if row else None
        else:
            record = None
            for records in self._judgments.values():
                for candidate in records:
                    if candidate["id"] == judgment_id:
                        record = candidate
                        break
                if record is not None:
                    break
        if record is None:
            return None
        if scope is not None:
            case = await self.get_case(str(record["case_id"]), scope=scope)
            if case is None:
                return None
        return record

    async def list_judgments(
        self, case_id: str, *, scope: CaseScope | None = None
    ) -> list[dict[str, Any]]:
        # The case itself is the access boundary: if it is out of scope there is
        # nothing to list, and returning an empty list keeps the caller honest.
        if scope is not None and await self.get_case(case_id, scope=scope) is None:
            return []
        if self.persistent:
            rows = await database.fetch(
                "select * from judgments where case_id = $1 order by version desc",
                uuid.UUID(case_id),
            )
            return [dict(r) for r in rows]
        return sorted(self._judgments.get(case_id, []), key=lambda r: r["version"], reverse=True)

    async def set_judgment_status(
        self, judgment_id: str, status: str, *, scope: CaseScope | None = None
    ) -> dict[str, Any] | None:
        """Move a draft through its lifecycle (ai_generated -> approved -> final).

        This is what makes ``approved``/``final`` mean something: without the
        write, an approval was recorded in the audit trail while the stored
        judgment stayed ``ai_generated``, so nothing downstream could tell an
        unreviewed draft from a reviewed one.
        """
        record = await self.get_judgment(judgment_id, scope=scope)
        if record is None:
            return None
        if self.persistent:
            row = await database.fetchrow(
                "update judgments set status = $2::judgment_status where id = $1 returning *",
                uuid.UUID(judgment_id),
                status,
            )
            return dict(row) if row else None
        record["status"] = status
        return dict(record)

    # -- audit -------------------------------------------------------------
    async def audit(self, entity: str, action: str, entity_id: str | None = None,
                    actor: str | None = None, payload: dict[str, Any] | None = None) -> None:
        # Keep a bounded in-process trail as well as the durable one: the admin
        # portal must show recent activity even when no database is configured.
        self._audit.append(
            {
                "entity": entity,
                "entity_id": str(entity_id) if entity_id else None,
                "action": action,
                "actor": actor,
                "payload": _jsonable(payload) or {},
                "created_at": _now(),
            }
        )
        if len(self._audit) > self._audit_cap:
            del self._audit[: len(self._audit) - self._audit_cap]
        if not self.persistent:
            return
        try:
            await database.execute(
                "insert into audit_log (entity, entity_id, action, actor, payload) "
                "values ($1,$2,$3,$4,$5::jsonb)",
                entity,
                uuid.UUID(entity_id) if entity_id else None,
                action,
                actor,
                _jsonable(payload) or {},
            )
        except Exception as exc:
            logger.warning("audit write failed", extra={"error": str(exc)})

    async def list_audit(
        self, *, limit: int = 50, offset: int = 0, entity: str | None = None
    ) -> list[dict[str, Any]]:
        """Recent audit entries, newest first (admin monitoring)."""
        if self.persistent:
            clause = "where entity = $3" if entity else ""
            args: list[Any] = [limit, offset]
            if entity:
                args.append(entity)
            rows = await database.fetch(
                "select entity, entity_id, action, actor, payload, created_at "
                f"from audit_log {clause} order by created_at desc limit $1 offset $2",
                *args,
            )
            return [dict(r) for r in rows]
        entries = list(self._audit)
        if entity:
            entries = [e for e in entries if e["entity"] == entity]
        entries.reverse()
        return entries[offset : offset + limit]

    async def count_audit(self) -> int:
        if self.persistent:
            return int(await database.fetchval("select count(*) from audit_log") or 0)
        return len(self._audit)

    def reset_audit(self) -> None:
        self._audit.clear()


case_repository = CaseRepository()
