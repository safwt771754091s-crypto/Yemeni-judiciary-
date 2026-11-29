"""Multi-party case isolation (عزل ملفات القضايا بين الجهات).

A case file belongs to the litigants in it, not to whoever can reach the API.
These tests prove the boundary from both directions: the scope denies what it
must, and the HTTP surface refuses a caller who lacks the standing or the
permission — not merely filters the result after the fact.

The scope is exercised directly and through the repository/HTTP layers, because
a rule that only holds in the route leaves the repository callable unguarded.
"""
from __future__ import annotations

import uuid

import httpx
import pytest

from app.core.case_access import CaseScope, build_scope
from app.core.permissions import Role
from app.core.text_utils import normalize_arabic
from app.db.repositories import case_repository
from app.main import app
from app.services.auth import auth_service


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _token(client: httpx.AsyncClient, username: str, role: Role) -> str:
    await auth_service.users.create(
        username=username, password="Secret@12345", role=role
    )
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": "Secret@12345"}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _case(
    *,
    case_id: str | None = None,
    owner: str | None = None,
    court: str = "المحكمة الابتدائية - صنعاء",
    case_type: str = "مدني",
    assignees: list[str] | None = None,
) -> dict:
    return {
        "id": case_id or str(uuid.uuid4()),
        "case_number": "1445/2026",
        "case_type": case_type,
        "court_name": court,
        "created_by": owner,
        "extra": {"assignees": assignees or []},
    }


def _payload(case_type: str = "مدني") -> dict:
    """A complete case payload, as the repository's insert expects it."""
    return {
        "case_number": f"{uuid.uuid4().int % 10_000}/2026",
        "case_type": case_type,
        "court_name": "المحكمة الابتدائية - صنعاء",
        "plaintiff_name": "المدعي",
        "defendant_name": "المدعى عليه",
        "subject_matter": "نزاع تعاقدي",
        "facts_summary": "وقائع تجريبية.",
    }


# --------------------------------------------------------------------------- #
# The scope rule itself
# --------------------------------------------------------------------------- #
def test_a_lawyer_does_not_see_another_lawyers_case() -> None:
    owner_id, other_id = str(uuid.uuid4()), str(uuid.uuid4())
    scope = CaseScope(user_id=other_id, role=Role.LAWYER)

    assert scope.allows(_case(owner=other_id)) is True
    assert scope.allows(_case(owner=owner_id)) is False


def test_a_legacy_row_without_an_owner_is_not_exposed_to_lawyers() -> None:
    """A row written before ownership was recorded must not leak to every user.

    The migration cannot infer who owned these files, so it moves them to the
    quarantine holding area: hidden from every court, reachable only through the
    explicit ``cases.review_quarantine`` grant.
    """
    scope = CaseScope(user_id=str(uuid.uuid4()), role=Role.LAWYER)
    legacy = {**_case(owner=None), "visibility": "quarantine"}

    assert scope.allows(legacy) is False
    # An administrator does not inherit it either: administering the platform is
    # not standing to read files whose court was never recorded.
    assert build_scope({"id": "admin", "role": "admin"}).allows(legacy) is False
    # A reviewer granted the quarantine permission does reach it.
    assert (
        build_scope(
            {
                "id": "reviewer",
                "role": "admin",
                "permissions": ["cases.review_quarantine"],
            }
        ).allows(legacy)
        is True
    )


def test_ownership_is_not_the_only_dimension() -> None:
    """Assignment grants access to a file the user did not create."""
    assignee = str(uuid.uuid4())
    scope = CaseScope(user_id=assignee, role=Role.JUDGE)

    assert scope.allows(_case(owner=str(uuid.uuid4()), assignees=[assignee])) is True


def test_a_prosecutor_has_no_standing_in_a_civil_case_even_if_assigned() -> None:
    """Subject-matter jurisdiction outranks assignment.

    Being assigned a civil file by mistake must not give the prosecution a civil
    case, because it has no standing in one.
    """
    prosecutor = str(uuid.uuid4())
    scope = CaseScope(user_id=prosecutor, role=Role.PROSECUTOR)

    assert scope.allows(_case(case_type="مدني", assignees=[prosecutor])) is False
    assert scope.allows(_case(case_type="جنائي", assignees=[prosecutor])) is True


def test_a_researcher_cannot_browse_case_files() -> None:
    """A researcher reads statutes, not litigants' files."""
    researcher = str(uuid.uuid4())
    scope = CaseScope(user_id=researcher, role=Role.RESEARCHER)

    assert scope.allows(_case(owner=str(uuid.uuid4()))) is False
    assert scope.allows(_case(owner=researcher)) is True


def test_a_court_assignment_reaches_that_courts_cases_only() -> None:
    """A judge assigned to a court sees that court's files, not every court's."""
    scope = build_scope(
        {"id": str(uuid.uuid4()), "role": "judge", "courts": ["المحكمة الابتدائية - صنعاء"]}
    )

    assert scope.allows(_case(court="المحكمة الابتدائية - صنعاء")) is True
    assert scope.allows(_case(court="محكمة استئناف عدن")) is False


def test_an_administrator_does_not_see_every_case() -> None:
    """Holding an administrative role is not standing to read litigants' files.

    An ``admin`` may administer users and the corpus, but sees only the cases of
    the court they belong to. Reading every court's files needs the explicit
    ``cases.read_all`` grant, which the owner holds and admin does not.
    """
    other_court_case = _case(owner=str(uuid.uuid4()), court="محكمة استئناف عدن")

    # No court assignment: nothing beyond their own files.
    assert build_scope({"id": "a", "role": "admin"}).allows(other_court_case) is False
    # Attached to Sanaa: still not Aden's files.
    sanaa_admin = build_scope(
        {"id": "a", "role": "admin", "courts": ["المحكمة الابتدائية - صنعاء"]}
    )
    assert sanaa_admin.allows(other_court_case) is False
    # Explicitly granted read_all: every court.
    assert (
        build_scope({"id": "a", "role": "admin", "permissions": ["cases.read_all"]}).allows(
            other_court_case
        )
        is True
    )
    # The owner holds every permission, so it still sees everything.
    assert build_scope({"id": "o", "role": "owner"}).allows(other_court_case) is True


def test_the_scope_is_derived_from_the_user_record() -> None:
    """The scope is built from the authenticated record, and court names are
    normalised so two spellings of one court cannot slip past the comparison."""
    user = {"id": "u1", "role": "judge", "courts": ["محكمة استئناف عدن"]}
    scope = build_scope(user)

    assert scope.user_id == "u1"
    assert scope.courts == frozenset({normalize_arabic("محكمة استئناف عدن")})
    assert scope.courts == frozenset({"محكمه استيناف عدن"})


# --------------------------------------------------------------------------- #
# The repository honours the scope on every read path
# --------------------------------------------------------------------------- #
async def test_the_repository_filters_list_and_detail_by_scope() -> None:
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    my_scope = CaseScope(user_id=mine, role=Role.LAWYER)
    # ``create_case`` takes the owner from the scope, not from the payload: the
    # owner is an identity fact, never a client-supplied field.
    own_case = await case_repository.create_case(_payload(), scope=my_scope)
    other_case = await case_repository.create_case(
        _payload(), scope=CaseScope(user_id=theirs, role=Role.LAWYER)
    )

    listed = await case_repository.list_cases(scope=my_scope)
    ids = {c["id"] for c in listed}

    assert own_case["id"] in ids
    assert other_case["id"] not in ids
    # The detail read is guarded too: a scope that fails must not return the row.
    assert await case_repository.get_case(other_case["id"], scope=my_scope) is None
    assert (await case_repository.get_case(own_case["id"], scope=my_scope)) is not None


async def test_an_unscoped_repository_read_still_works_for_the_system() -> None:
    """Internal callers (pipeline, backup) pass no scope and must keep working."""
    case = await case_repository.create_case(_payload())

    assert await case_repository.get_case(case["id"]) is not None


# --------------------------------------------------------------------------- #
# The HTTP surface: 401 without a token, 403 without the permission
# --------------------------------------------------------------------------- #
async def test_case_reads_require_authentication(client: httpx.AsyncClient) -> None:
    for path in ("/api/v1/cases", f"/api/v1/cases/{uuid.uuid4()}"):
        response = await client.get(path)
        assert response.status_code == 401, (path, response.status_code)


async def test_ingestion_write_requires_authentication(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/ingestion/text",
        json={
            "document": {
                "source_type": "civil_law",
                "title_ar": "قانون اختباري",
                "law_number": "99",
                "promulgation_year": 2020,
            },
            "text": "المادة (1) نص تجريبي.",
        },
    )
    assert response.status_code == 401, response.text


async def test_a_viewer_is_refused_a_case_write(client: httpx.AsyncClient) -> None:
    """A read-only role may authenticate but must be refused, with 403 not 401."""
    token = await _token(client, "viewer_iso", Role.VIEWER)
    response = await client.post(
        "/api/v1/ingestion/text",
        headers=_auth(token),
        json={
            "document": {
                "source_type": "civil_law",
                "title_ar": "قانون اختباري",
                "law_number": "99",
                "promulgation_year": 2020,
            },
            "text": "المادة (1) نص تجريبي.",
        },
    )
    assert response.status_code == 403, response.text


async def test_one_lawyer_cannot_read_another_lawyers_case_over_http(
    client: httpx.AsyncClient,
) -> None:
    """End-to-end: the file exists, but the other lawyer gets a 404/403, not it."""
    case = await case_repository.create_case(
        _payload(), scope=CaseScope(user_id=str(uuid.uuid4()), role=Role.LAWYER)
    )

    outsider = await _token(client, "lawyer_outsider", Role.LAWYER)
    response = await client.get(f"/api/v1/cases/{case['id']}", headers=_auth(outsider))

    assert response.status_code in (403, 404), response.text
    if response.status_code == 200:  # pragma: no cover - must never happen
        pytest.fail("a lawyer read another lawyer's case file")
