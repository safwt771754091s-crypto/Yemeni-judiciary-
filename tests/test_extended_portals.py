"""Regression tests for the execution-judge and court-clerk portals."""
from app.core.config import settings
from app.core.permissions import (
    ROLE_PORTALS,
    Role,
    can_open_page,
    has_permission,
)
from app.schemas.workspace import PORTAL_WORKSPACE_KINDS, WorkspaceKind


def test_execution_judge_portal_is_separate_and_scoped() -> None:
    user = {"role": Role.EXECUTION_JUDGE.value, "permissions": []}
    assert ROLE_PORTALS[Role.EXECUTION_JUDGE]["page"] == "/ui/execution.html"
    assert can_open_page(user, "/ui/execution.html")
    assert not can_open_page(user, "/ui/clerk.html")
    assert has_permission(Role.EXECUTION_JUDGE, "execution.manage")
    assert not has_permission(Role.EXECUTION_JUDGE, "registry.manage")


def test_court_clerk_portal_is_separate_and_scoped() -> None:
    user = {"role": Role.COURT_CLERK.value, "permissions": []}
    assert ROLE_PORTALS[Role.COURT_CLERK]["page"] == "/ui/clerk.html"
    assert can_open_page(user, "/ui/clerk.html")
    assert not can_open_page(user, "/ui/execution.html")
    assert has_permission(Role.COURT_CLERK, "registry.manage")
    assert not has_permission(Role.COURT_CLERK, "execution.manage")


def test_execution_and_registry_workspace_kinds_are_registered() -> None:
    assert PORTAL_WORKSPACE_KINDS["execution"] == ("execution_file", "execution_action")
    assert PORTAL_WORKSPACE_KINDS["registry"] == ("registry_record", "filing", "session")
    assert WorkspaceKind.execution_file.value == "execution_file"
    assert WorkspaceKind.execution_action.value == "execution_action"
    assert WorkspaceKind.registry_record.value == "registry_record"
    assert WorkspaceKind.filing.value == "filing"


def test_judicial_office_roles_are_not_public_self_signup_roles() -> None:
    # Judicial office accounts must be provisioned by an authorized platform
    # administrator and assigned to a court; they are not public signup choices.
    assert Role.EXECUTION_JUDGE not in settings.signup_roles
    assert Role.COURT_CLERK not in settings.signup_roles
