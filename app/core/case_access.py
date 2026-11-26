"""Per-user access scope for case files (نطاق الوصول إلى ملفات القضايا).

A case file holds the pleadings, the evidence and the draft judgment of real
litigants. Reading one is therefore a privileged act: a lawyer must not see the
opposing party's other files, the prosecution has no standing in a civil suit,
and a researcher must not browse case files at all.

The scope is derived from the authenticated user, never from a request
parameter, and it is applied inside the repository so that every read path
(list, detail, judgments, evidence) is filtered by the same rules. Filtering in
the route alone would leave the repository callable without a guard.

Three dimensions, in decreasing order of strength:

``created_by`` / ``assignees``
    Ownership and explicit assignment (الإسناد). Always honoured.

``case_type``
    Subject-matter jurisdiction (الاختصاص النوعي). The public prosecution is
    restricted to criminal cases; that is a limit of its standing, not a
    preference.

``courts``
    Territorial/institutional jurisdiction (الاختصاص المكاني). Only active when
    the user record carries a ``courts`` attribute. The platform does not yet
    store a court assignment per user, so this dimension is inert until that
    attribute exists; it is honoured here so the rule has one home.

Everything not explicitly granted is denied. In particular a legacy row with a
null ``created_by`` (written before ownership was recorded) is visible only to
the roles that see every case, so the migration cannot silently expose old
files to every user.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.permissions import Role
from app.core.text_utils import normalize_arabic

#: Roles that administer the platform and therefore see every case file.
#: ``owner`` and ``admin`` run the service; ``editor`` curates the corpus only
#: and is deliberately excluded.
UNRESTRICTED_ROLES: frozenset[Role] = frozenset({Role.OWNER, Role.ADMIN})

#: Roles whose standing is limited to criminal matters.
CRIMINAL_ONLY_ROLES: frozenset[Role] = frozenset({Role.PROSECUTOR})

#: Roles that reach a case only through ownership or explicit assignment.
#: A researcher searches the statutes and precedents, not litigants' files.
OWNERSHIP_ONLY_ROLES: frozenset[Role] = frozenset({Role.RESEARCHER, Role.VIEWER})

#: Case types the public prosecution may open.
CRIMINAL_CASE_TYPES: frozenset[str] = frozenset({"جنائي"})


def _court_keys(user: dict[str, Any]) -> frozenset[str]:
    """Normalised court names the user is attached to, if the record has any."""
    raw = user.get("courts")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list | tuple | set):
        return frozenset()
    return frozenset(normalize_arabic(str(c)) for c in raw if str(c or "").strip())


def _assignee_ids(case: dict[str, Any]) -> frozenset[str]:
    extra = case.get("extra")
    if not isinstance(extra, dict):
        return frozenset()
    raw = extra.get("assignees")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list | tuple | set):
        return frozenset()
    return frozenset(str(a) for a in raw if str(a or "").strip())


@dataclass(frozen=True, slots=True)
class CaseScope:
    """The cases one authenticated user may reach."""

    user_id: str
    role: Role
    courts: frozenset[str] = field(default_factory=frozenset)

    @property
    def sees_every_case(self) -> bool:
        return self.role in UNRESTRICTED_ROLES

    @property
    def case_types(self) -> frozenset[str] | None:
        """Case types the scope admits, or ``None`` when it admits all."""
        if self.role in CRIMINAL_ONLY_ROLES:
            return CRIMINAL_CASE_TYPES
        return None

    @property
    def court_wide(self) -> bool:
        """Whether the scope reaches every case of the user's courts.

        Only meaningful when :attr:`courts` is non-empty; a user with no court
        assignment reaches nothing beyond their own and assigned cases.
        """
        return bool(self.courts) and self.role not in OWNERSHIP_ONLY_ROLES

    @property
    def ownership_only(self) -> bool:
        return self.role in OWNERSHIP_ONLY_ROLES

    def allows(self, case: dict[str, Any] | None) -> bool:
        """Whether this scope may read ``case``."""
        if case is None:
            return False
        if self.sees_every_case:
            return True

        owner = case.get("created_by")
        owns = owner is not None and str(owner) == self.user_id
        assigned = self.user_id in _assignee_ids(case)

        # Subject-matter jurisdiction is checked before ownership: a prosecutor
        # who was mistakenly assigned a civil file still has no standing in it.
        admitted_types = self.case_types
        if admitted_types is not None:
            case_type = normalize_arabic(str(case.get("case_type") or ""))
            if case_type not in {normalize_arabic(t) for t in admitted_types}:
                return False

        if owns or assigned:
            return True
        if self.ownership_only:
            return False
        if self.court_wide:
            return normalize_arabic(str(case.get("court_name") or "")) in self.courts
        return False

    def describe(self) -> dict[str, Any]:
        """A reviewer-facing summary of the scope, for audit records."""
        return {
            "user_id": self.user_id,
            "role": self.role.value,
            "sees_every_case": self.sees_every_case,
            "court_wide": self.court_wide,
            "ownership_only": self.ownership_only,
            "case_types": sorted(self.case_types) if self.case_types else None,
            "courts": sorted(self.courts),
        }


def build_scope(user: dict[str, Any]) -> CaseScope:
    """Derive the case scope of an authenticated user."""
    return CaseScope(
        user_id=str(user["id"]),
        role=Role(user["role"]),
        courts=_court_keys(user),
    )


def unrestricted_scope() -> CaseScope:
    """A scope that reaches every case, for internal non-request callers.

    The pipeline, the backup service and the admin statistics read cases on
    behalf of the system itself rather than a litigant, so they run unscoped.
    Request handlers must never use this: they build the scope from the caller.
    """
    return CaseScope(user_id="system", role=Role.OWNER)
