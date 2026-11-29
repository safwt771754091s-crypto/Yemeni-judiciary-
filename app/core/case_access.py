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

``court_id`` / ``court_name``
    Territorial/institutional jurisdiction (الاختصاص المكاني). A user attached
    to a court reaches that court's files and no other court's. The match uses
    ``cases.court_id`` when both sides carry one, and falls back to the
    normalised court name for rows written before the registry existed.

``visibility``
    A file whose court was never recorded (a legacy row) sits in the quarantine
    holding area. It is reachable through ``cases.review_quarantine``, or by the
    user who owns it, and never simply because someone administers the platform.

Everything not explicitly granted is denied. Reading every court's files is the
``cases.read_all`` permission, not a side effect of holding an administrative
role: administering the platform is not standing to read litigants' files. The
platform owner holds every permission and therefore still sees everything, while
an ``admin`` sees only their own court.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.permissions import Role, permissions_for
from app.core.text_utils import normalize_arabic

#: Permission that lifts the court restriction and exposes every case file.
READ_ALL_PERMISSION = "cases.read_all"

#: Permission that reaches the quarantine holding area (legacy, court unknown).
REVIEW_QUARANTINE_PERMISSION = "cases.review_quarantine"

#: Case visibility values, mirroring the ``cases_visibility_check`` constraint.
VISIBILITY_COURT = "court"
VISIBILITY_QUARANTINE = "quarantine"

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


def _court_ids(user: dict[str, Any]) -> frozenset[str]:
    """Court identifiers the user is attached to (``platform_users.court_id``)."""
    raw = user.get("court_ids")
    if raw is None:
        raw = [user.get("court_id")]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list | tuple | set):
        return frozenset()
    return frozenset(str(c) for c in raw if str(c or "").strip())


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
    court_ids: frozenset[str] = field(default_factory=frozenset)
    #: Effective permissions, so the scope answers to a grant rather than to a
    #: role name. An owner still reaches everything because it holds every
    #: permission; an admin reaches only its own court unless granted otherwise.
    permissions: frozenset[str] = field(default_factory=frozenset)

    @property
    def sees_every_case(self) -> bool:
        return READ_ALL_PERMISSION in self.permissions

    @property
    def reviews_quarantine(self) -> bool:
        return REVIEW_QUARANTINE_PERMISSION in self.permissions

    @property
    def case_types(self) -> frozenset[str] | None:
        """Case types the scope admits, or ``None`` when it admits all."""
        if self.role in CRIMINAL_ONLY_ROLES:
            return CRIMINAL_CASE_TYPES
        return None

    @property
    def court_wide(self) -> bool:
        """Whether the scope reaches every case of the user's courts.

        Only meaningful when the user is attached to a court; a user with no
        court assignment reaches nothing beyond their own and assigned cases.
        """
        return bool(self.courts or self.court_ids) and self.role not in OWNERSHIP_ONLY_ROLES

    @property
    def ownership_only(self) -> bool:
        return self.role in OWNERSHIP_ONLY_ROLES

    def _same_court(self, case: dict[str, Any]) -> bool:
        """Whether ``case`` belongs to a court this user is attached to.

        The identifier is authoritative when both sides carry one. The name is
        the fallback for rows written before the court registry existed, and it
        is compared after normalisation so two spellings of one court match.
        """
        case_court_id = str(case.get("court_id") or "").strip()
        if case_court_id and self.court_ids:
            return case_court_id in self.court_ids
        case_court = normalize_arabic(str(case.get("court_name") or ""))
        # The scope's own names are normalised here rather than at construction:
        # a scope built directly (a test, a CLI, a migration script) is not
        # guaranteed to have gone through build_scope's normalisation.
        return bool(case_court) and case_court in {
            normalize_arabic(c) for c in self.courts
        }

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

        # A file whose court was never recorded cannot be attributed to any
        # court, so it is never court-wide readable. Only an explicit reviewer
        # grant opens it; nobody inherits it by administering the platform.
        if str(case.get("visibility") or VISIBILITY_COURT) == VISIBILITY_QUARANTINE:
            return self.reviews_quarantine

        if self.court_wide:
            return self._same_court(case)
        return False

    def may_file_into(self, court_id: str | None) -> bool:
        """Whether this user may open a case in ``court_id``.

        Filing is a write, and it decides who can read the file afterwards, so a
        user attached to one court cannot open a file in another. A user with no
        court assignment may file only without naming a court, which leaves the
        file in quarantine for a reviewer to place; that keeps an unattached
        account from choosing any court it likes.
        """
        if self.sees_every_case:
            return True
        if not self.court_ids:
            return court_id is None
        return court_id is None or str(court_id) in self.court_ids

    def describe(self) -> dict[str, Any]:
        """A reviewer-facing summary of the scope, for audit records."""
        return {
            "user_id": self.user_id,
            "role": self.role.value,
            "sees_every_case": self.sees_every_case,
            "reviews_quarantine": self.reviews_quarantine,
            "court_wide": self.court_wide,
            "ownership_only": self.ownership_only,
            "case_types": sorted(self.case_types) if self.case_types else None,
            "courts": sorted(self.courts),
            "court_ids": sorted(self.court_ids),
        }


def build_scope(user: dict[str, Any]) -> CaseScope:
    """Derive the case scope of an authenticated user.

    A record without an ``id`` still yields a usable scope rather than raising:
    the dashboard and the portal read cases on the caller's behalf, and one
    malformed row must not take the whole overview down. Such a scope owns
    nothing, so it sees nothing beyond what its role and court grant allow.
    """
    role = Role(user["role"])
    return CaseScope(
        user_id=str(user.get("id") or ""),
        role=role,
        courts=_court_keys(user),
        court_ids=_court_ids(user),
        permissions=frozenset(permissions_for(role, user.get("permissions") or [])),
    )


def unrestricted_scope() -> CaseScope:
    """A scope that reaches every case, for internal non-request callers.

    The pipeline, the backup service and the admin statistics read cases on
    behalf of the system itself rather than a litigant, so they run unscoped.
    Request handlers must never use this: they build the scope from the caller.
    """
    return CaseScope(
        user_id="system",
        role=Role.OWNER,
        permissions=frozenset(permissions_for(Role.OWNER)),
    )
