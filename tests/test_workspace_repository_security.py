"""Unit tests for the workspace repository's write-scope predicate."""
from __future__ import annotations

from app.db.workspace_repository import WorkspaceRepository


def test_workspace_mutation_scope_is_owner_or_authorized_shared_court() -> None:
    item = {
        "id": "item-1",
        "owner_id": "owner-a",
        "kind": "session",
        "court_id": "court-a",
    }

    can_mutate = WorkspaceRepository._can_mutate

    # The owner may always mutate their own item.
    assert can_mutate(item, "owner-a", [], [], False)

    # A shared item is mutable by a user scoped to its court.
    assert can_mutate(item, "owner-b", ["court-a"], ["session"], False)

    # A different court, a non-shared kind, or no shared permission is denied.
    assert not can_mutate(item, "owner-b", ["court-b"], ["session"], False)
    assert not can_mutate(item, "owner-b", ["court-a"], ["memo"], False)

    # Platform-wide shared access is explicit, not inferred from an empty scope.
    assert can_mutate(item, "owner-b", [], ["session"], True)
    assert not can_mutate(item, "owner-b", [], ["memo"], True)


def test_private_workspace_item_is_never_shared_with_another_user() -> None:
    item = {
        "id": "item-2",
        "owner_id": "owner-a",
        "kind": "contract",
        "court_id": "court-a",
    }

    # Global shared access still requires the item kind to be explicitly shared.
    assert not WorkspaceRepository._can_mutate(
        item, "owner-b", ["court-a"], [], True
    )
