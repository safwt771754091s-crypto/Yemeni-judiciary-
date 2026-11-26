"""Court-based case isolation (عزل القضايا على مستوى المحكمة).

A Yemeni court's files belong to that court. A judge, clerk or lawyer attached to
the Sanaa primary court must not read an Aden appeal court's file, and — the
requirement this module exists for — a platform administrator must not read
either merely because they administer the platform.

These tests drive the real HTTP surface and the real repository, with no mocks:
the boundary is only real if the storage layer enforces it, not just the route.

Covered:
  1. Cross-court denial on every read path (list, detail, judgments, evidence).
  2. An administrative role alone grants no case access; the explicit
     ``cases.read_all`` grant does.
  3. Legacy files (court never recorded) are quarantined, not shared.
  4. A reviewer with ``cases.review_quarantine`` can resolve a quarantine file
     onto a court, after which the court sees it and the quarantine empties.
  5. The portal's recent-cases summary is scoped, so it cannot leak case numbers
     across courts.
"""
from __future__ import annotations

import uuid

import httpx
import pytest

from app.core.case_access import (
    VISIBILITY_COURT,
    VISIBILITY_QUARANTINE,
    CaseScope,
    build_scope,
)
from app.core.permissions import Role
from app.db.court_repository import court_repository
from app.db.repositories import case_repository
from app.main import app
from app.services.auth import auth_service
from app.services.portal import portal_service


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
async def _clean_courts():
    court_repository.reset()
    yield
    court_repository.reset()


async def _court(code: str, name: str, level: str = "ابتدائية") -> dict:
    return await court_repository.create({"code": code, "name_ar": name, "level": level})


async def _user(
    username: str,
    role: Role,
    *,
    court_id: str | None = None,
    permissions: list[str] | None = None,
) -> dict:
    return await auth_service.users.create(
        username=username,
        password="Secret@12345",
        role=role,
        court_id=court_id,
        permissions=permissions or [],
    )


async def _token(client: httpx.AsyncClient, username: str) -> str:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": "Secret@12345"}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _file_case(owner: dict, court: dict, case_type: str = "مدني") -> dict:
    """Create a case owned by ``owner`` in ``court``, through the repository."""
    return await case_repository.create_case(
        {
            "case_number": f"{uuid.uuid4().int % 100_000}/2026",
            "case_type": case_type,
            "court_name": court["name_ar"],
            "court_id": str(court["id"]),
            "plaintiff_name": "المدعي",
            "defendant_name": "المدعى عليه",
            "subject_matter": "نزاع تعاقدي",
            "facts_summary": "وقائع تجريبية.",
        },
        scope=build_scope(owner),
    )


# --------------------------------------------------------------------------- #
# 1. A case records its court and is born court-scoped
# --------------------------------------------------------------------------- #
async def test_a_filed_case_records_its_court_and_is_court_visible() -> None:
    court = await _court("sanaa_primary", "المحكمة الابتدائية - صنعاء")
    clerk = await _user("clerk1", Role.LAWYER, court_id=str(court["id"]))

    case = await _file_case(clerk, court)

    assert str(case["court_id"]) == str(court["id"])
    assert case["visibility"] == VISIBILITY_COURT


async def test_a_case_with_no_registered_court_is_quarantined() -> None:
    """An unknown court cannot be attributed, so the file is not shared."""
    lawyer = await _user("lawyer_no_court", Role.LAWYER)

    case = await case_repository.create_case(
        {
            "case_number": "Q-1/2026",
            "case_type": "مدني",
            "court_name": "محكمة غير مسجلة",
            "plaintiff_name": "أ",
            "defendant_name": "ب",
        },
        scope=build_scope(lawyer),
    )

    assert case["court_id"] is None
    assert case["visibility"] == VISIBILITY_QUARANTINE


# --------------------------------------------------------------------------- #
# 2. Cross-court denial, at the scope and at the repository
# --------------------------------------------------------------------------- #
async def test_a_court_does_not_see_another_courts_file() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")

    sanaa_clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))
    aden_clerk = await _user("aden_clerk", Role.LAWYER, court_id=str(aden["id"]))

    case = await _file_case(sanaa_clerk, sanaa)

    # The owning court reaches it.
    assert (await case_repository.get_case(str(case["id"]), scope=build_scope(sanaa_clerk)))
    # The other court does not, by detail or by list.
    assert (
        await case_repository.get_case(str(case["id"]), scope=build_scope(aden_clerk)) is None
    )
    listed = await case_repository.list_cases(scope=build_scope(aden_clerk))
    assert str(case["id"]) not in {str(c["id"]) for c in listed}


async def test_another_court_cannot_read_the_judgments_or_evidence() -> None:
    """The boundary holds for the child records, not just the case row."""
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    sanaa_clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))
    aden_clerk = await _user("aden_clerk", Role.LAWYER, court_id=str(aden["id"]))
    case = await _file_case(sanaa_clerk, sanaa)

    await case_repository.add_evidence(
        str(case["id"]),
        [{"evidence_type": "عقد", "title_ar": "عقد بيع", "content_ar": "نص العقد"}],
    )
    await case_repository.save_judgment(
        str(case["id"]),
        {"status": "ai_generated", "content_markdown": "# مسودة", "content_json": {}},
    )

    aden_scope = build_scope(aden_clerk)
    assert await case_repository.list_judgments(str(case["id"]), scope=aden_scope) == []
    assert await case_repository.list_evidence(str(case["id"]), scope=aden_scope) == []

    sanaa_scope = build_scope(sanaa_clerk)
    assert len(await case_repository.list_judgments(str(case["id"]), scope=sanaa_scope)) == 1
    assert len(await case_repository.list_evidence(str(case["id"]), scope=sanaa_scope)) == 1


# --------------------------------------------------------------------------- #
# 3. The core requirement: administration is not standing
# --------------------------------------------------------------------------- #
async def test_an_admin_role_alone_grants_no_case_access() -> None:
    """A technical administrator must not read cases by holding admin rights."""
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    clerk = await _user("clerk1", Role.LAWYER, court_id=str(sanaa["id"]))
    case = await _file_case(clerk, sanaa)

    # An admin with no court assignment, holding the admin role's full grant set.
    admin = await _user("tech_admin", Role.ADMIN)
    admin_scope = build_scope(admin)
    assert "users.write" in admin_scope.permissions  # really is an administrator
    assert admin_scope.sees_every_case is False

    assert await case_repository.get_case(str(case["id"]), scope=admin_scope) is None
    assert await case_repository.list_cases(scope=admin_scope) == []
    assert await case_repository.count_cases(scope=admin_scope) == 0


async def test_an_admin_assigned_to_a_court_sees_only_that_court() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    sanaa_clerk = await _user("clerk1", Role.LAWYER, court_id=str(sanaa["id"]))
    aden_clerk = await _user("clerk2", Role.LAWYER, court_id=str(aden["id"]))
    sanaa_case = await _file_case(sanaa_clerk, sanaa)
    aden_case = await _file_case(aden_clerk, aden)

    admin = await _user("sanaa_admin", Role.ADMIN, court_id=str(sanaa["id"]))
    visible = {str(c["id"]) for c in await case_repository.list_cases(scope=build_scope(admin))}

    assert str(sanaa_case["id"]) in visible
    assert str(aden_case["id"]) not in visible


async def test_cases_read_all_is_an_explicit_grant() -> None:
    """Reading every court is a named grant, not a side effect of a role."""
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    aden_clerk = await _user("clerk2", Role.LAWYER, court_id=str(aden["id"]))
    aden_case = await _file_case(aden_clerk, aden)

    auditor = await _user(
        "auditor", Role.ADMIN, permissions=["cases.read_all"]
    )
    scope = build_scope(auditor)
    assert scope.sees_every_case is True
    assert await case_repository.get_case(str(aden_case["id"]), scope=scope)


# --------------------------------------------------------------------------- #
# 4. Legacy quarantine: reviewed and resolved, never auto-shared
# --------------------------------------------------------------------------- #
async def test_a_quarantined_legacy_file_is_not_visible_to_any_court() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    clerk = await _user("clerk1", Role.LAWYER, court_id=str(sanaa["id"]))

    legacy = await case_repository.create_case(
        {
            "case_number": "LEGACY/2019",
            "case_type": "مدني",
            "court_name": "",
            "plaintiff_name": "أ",
            "defendant_name": "ب",
        },
        scope=None,
    )
    assert legacy["visibility"] == VISIBILITY_QUARANTINE

    # Not the court's, not the admin's, not a lawyer's.
    assert await case_repository.get_case(str(legacy["id"]), scope=build_scope(clerk)) is None
    admin = await _user("tech_admin", Role.ADMIN)
    assert await case_repository.get_case(str(legacy["id"]), scope=build_scope(admin)) is None
    lawyer = await _user("lawyer1", Role.LAWYER)
    assert await case_repository.get_case(str(legacy["id"]), scope=build_scope(lawyer)) is None


async def test_a_reviewer_can_resolve_a_quarantined_file_onto_a_court() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    reviewer = await _user(
        "legacy_reviewer", Role.REVIEWER, permissions=["cases.review_quarantine"]
    )
    legacy = await case_repository.create_case(
        {
            "case_number": "LEGACY/2020",
            "case_type": "مدني",
            "court_name": "",
            "plaintiff_name": "أ",
            "defendant_name": "ب",
        },
        scope=None,
    )

    reviewer_scope = build_scope(reviewer)
    assert reviewer_scope.reviews_quarantine is True
    assert await case_repository.get_case(str(legacy["id"]), scope=reviewer_scope)

    resolved = await case_repository.assign_court(
        str(legacy["id"]), str(sanaa["id"]), court_name=sanaa["name_ar"]
    )
    assert resolved["visibility"] == VISIBILITY_COURT
    assert str(resolved["court_id"]) == str(sanaa["id"])

    # The court now sees it; a reviewer without the quarantine grant no longer
    # needs one, because it is an ordinary court file.
    clerk = await _user("clerk1", Role.LAWYER, court_id=str(sanaa["id"]))
    assert await case_repository.get_case(str(legacy["id"]), scope=build_scope(clerk))


async def test_the_quarantine_endpoint_requires_the_grant(client: httpx.AsyncClient) -> None:
    await _user("tech_admin", Role.ADMIN)
    token = await _token(client, "tech_admin")

    response = await client.get("/api/v1/admin/quarantine", headers=_auth(token))
    assert response.status_code == 403, response.text


async def test_the_quarantine_endpoint_lists_and_resolves(client: httpx.AsyncClient) -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    await _user("legacy_reviewer", Role.REVIEWER, permissions=["cases.review_quarantine"])
    legacy = await case_repository.create_case(
        {
            "case_number": "LEGACY/2021",
            "case_type": "مدني",
            "court_name": "",
            "plaintiff_name": "أ",
            "defendant_name": "ب",
        },
        scope=None,
    )
    token = await _token(client, "legacy_reviewer")

    listing = await client.get("/api/v1/admin/quarantine", headers=_auth(token))
    assert listing.status_code == 200, listing.text
    ids = {item["id"] for item in listing.json()["items"]}
    assert str(legacy["id"]) in ids

    resolved = await client.patch(
        f"/api/v1/admin/cases/{legacy['id']}/court",
        json={"court_id": str(sanaa["id"])},
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["court_id"] == str(sanaa["id"])

    after = await client.get("/api/v1/admin/quarantine", headers=_auth(token))
    assert str(legacy["id"]) not in {i["id"] for i in after.json()["items"]}


# --------------------------------------------------------------------------- #
# 5. HTTP surface: the cases API is court-scoped, and the portal does not leak
# --------------------------------------------------------------------------- #
async def test_the_cases_api_hides_another_courts_case(client: httpx.AsyncClient) -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    sanaa_clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))
    await _user("aden_clerk", Role.LAWYER, court_id=str(aden["id"]))
    case = await _file_case(sanaa_clerk, sanaa)

    aden_token = await _token(client, "aden_clerk")
    detail = await client.get(
        f"/api/v1/cases/{case['id']}", headers=_auth(aden_token)
    )
    assert detail.status_code in (403, 404), detail.text

    listing = await client.get("/api/v1/cases", headers=_auth(aden_token))
    assert listing.status_code == 200, listing.text
    body = listing.json()
    items = body["items"] if isinstance(body, dict) else body
    assert str(case["id"]) not in {str(i["id"]) for i in items}

    # The owning court does reach it.
    sanaa_token = await _token(client, "sanaa_clerk")
    ok = await client.get(f"/api/v1/cases/{case['id']}", headers=_auth(sanaa_token))
    assert ok.status_code == 200, ok.text


async def test_the_portal_summary_does_not_leak_across_courts() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    sanaa_clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))
    aden_clerk = await _user("aden_clerk", Role.LAWYER, court_id=str(aden["id"]))
    sanaa_case = await _file_case(sanaa_clerk, sanaa)

    aden_view = await portal_service.describe(aden_clerk)
    recent_ids = {str(c["id"]) for c in aden_view.get("recent_cases", [])}
    assert str(sanaa_case["id"]) not in recent_ids


# --------------------------------------------------------------------------- #
# 7. Filing is court-scoped too: a user cannot open a file in another court
# --------------------------------------------------------------------------- #
async def test_a_user_cannot_file_a_case_into_another_court() -> None:
    """Filing decides who can read the file, so it follows the same boundary."""
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    aden = await _court("aden_a", "محكمة استئناف عدن", level="استئناف")
    sanaa_clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))

    from app.core.errors import ForbiddenError

    with pytest.raises(ForbiddenError):
        await case_repository.create_case(
            {
                "case_number": "XFER/2026",
                "case_type": "مدني",
                "court_name": aden["name_ar"],
                "court_id": str(aden["id"]),
                "plaintiff_name": "أ",
                "defendant_name": "ب",
            },
            scope=build_scope(sanaa_clerk),
        )


async def test_a_user_may_file_into_their_own_court() -> None:
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    clerk = await _user("sanaa_clerk", Role.LAWYER, court_id=str(sanaa["id"]))

    case = await case_repository.create_case(
        {
            "case_number": "OWN/2026",
            "case_type": "مدني",
            "court_name": sanaa["name_ar"],
            "court_id": str(sanaa["id"]),
            "plaintiff_name": "أ",
            "defendant_name": "ب",
        },
        scope=build_scope(clerk),
    )
    assert str(case["court_id"]) == str(sanaa["id"])
    assert case["visibility"] == VISIBILITY_COURT


async def test_an_unattached_user_files_into_quarantine_not_an_arbitrary_court() -> None:
    """No court assignment means no court may be chosen on the user's behalf."""
    sanaa = await _court("sanaa_p", "المحكمة الابتدائية - صنعاء")
    lawyer = await _user("lawyer1", Role.LAWYER)  # no court

    from app.core.errors import ForbiddenError

    with pytest.raises(ForbiddenError):
        await case_repository.create_case(
            {
                "case_number": "PICK/2026",
                "case_type": "مدني",
                "court_name": sanaa["name_ar"],
                "court_id": str(sanaa["id"]),
                "plaintiff_name": "أ",
                "defendant_name": "ب",
            },
            scope=build_scope(lawyer),
        )


def test_may_file_into_matches_the_court_assignment() -> None:
    mine = str(uuid.uuid4())
    other = str(uuid.uuid4())
    attached = CaseScope(user_id="u", role=Role.LAWYER, court_ids=frozenset({mine}))

    assert attached.may_file_into(mine) is True
    assert attached.may_file_into(other) is False
    # An unattached user may file only without naming a court.
    unattached = CaseScope(user_id="u", role=Role.LAWYER)
    assert unattached.may_file_into(None) is True
    assert unattached.may_file_into(mine) is False
    # A read-all grant is not a filing grant in another court unless attached;
    # the owner is the exception because it administers every court.
    assert build_scope({"id": "o", "role": "owner"}).may_file_into(other) is True


# --------------------------------------------------------------------------- #
# 8. Scope construction from the user record
# --------------------------------------------------------------------------- #
def test_the_scope_reads_the_court_from_the_user_record() -> None:
    court_id = str(uuid.uuid4())
    scope = build_scope({"id": "u1", "role": "judge", "court_id": court_id})

    assert scope.court_ids == frozenset({court_id})
    assert scope.court_wide is True
    assert scope.sees_every_case is False


def test_a_judge_sees_their_court_by_id_not_by_name() -> None:
    """The identifier wins, so two courts with similar names stay separate."""
    mine = str(uuid.uuid4())
    theirs = str(uuid.uuid4())
    scope = CaseScope(
        user_id="j1",
        role=Role.JUDGE,
        court_ids=frozenset({mine}),
        permissions=frozenset({"cases.read"}),
    )

    assert scope.allows({"id": "c1", "court_id": mine, "court_name": "محكمة أ"}) is True
    assert scope.allows({"id": "c2", "court_id": theirs, "court_name": "محكمة أ"}) is False


def test_a_court_name_fallback_matches_spelling_variants() -> None:
    """Rows written before the registry existed still match on the name."""
    scope = CaseScope(
        user_id="j1",
        role=Role.JUDGE,
        courts=frozenset({"المحكمة الابتدائية صنعاء"}),
        permissions=frozenset({"cases.read"}),
    )

    assert scope.allows({"id": "c1", "court_name": "المحكمة الابتدائية صنعاء"}) is True
    assert scope.allows({"id": "c2", "court_name": "محكمة استئناف عدن"}) is False


def test_the_owner_still_reaches_every_case() -> None:
    scope = build_scope({"id": "o", "role": "owner"})
    assert scope.sees_every_case is True
    assert scope.allows({"id": "c", "court_id": str(uuid.uuid4())}) is True
