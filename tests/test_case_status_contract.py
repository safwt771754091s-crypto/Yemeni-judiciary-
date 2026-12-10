"""Every case status the code writes must exist in the database enum.

The in-memory repository stores whatever string it is handed. The Postgres one
casts to `case_status`, so a status invented on the in-memory path passes the
whole test-suite and fails on the live site with

    invalid input value for enum case_status: "needs_review"

That is exactly what happened: `needs_review` was written from the intake and
pipeline paths, every test used the in-memory store, and production returned 500
on the first real submission. These tests read the enum from the migration and
compare it with the Python constants, so the two cannot drift again.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.case_status import CASE_STATUSES
from app.core.errors import ValidationError
from app.db.repositories import CaseRepository

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"


def _enum_values_from_sql() -> set[str]:
    """Read the values of `create type case_status as enum (...)` from the schema."""
    for path in sorted(SQL_DIR.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        match = re.search(
            r"create\s+type\s+case_status\s+as\s+enum\s*\((.*?)\)",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return set(re.findall(r"'([^']+)'", match.group(1)))
    pytest.fail("no `create type case_status as enum` found in sql/")


def test_python_constants_match_the_database_enum():
    assert _enum_values_from_sql() == CASE_STATUSES


@pytest.mark.asyncio
async def test_repository_rejects_a_status_outside_the_enum():
    """The in-memory store must not accept what Postgres would refuse."""
    repo = CaseRepository()
    case = await repo.create_case({"case_number": "ENUM-1", "court_name": "محكمة"})
    with pytest.raises(ValidationError):
        await repo.update_case_status(case["id"], "needs_review")


@pytest.mark.asyncio
async def test_repository_accepts_under_review():
    repo = CaseRepository()
    case = await repo.create_case({"case_number": "ENUM-2", "court_name": "محكمة"})
    updated = await repo.update_case_status(case["id"], "under_review")
    assert updated is not None
    assert updated["status"] == "under_review"


def test_no_code_writes_an_undefined_status_literal():
    """Catch a literal written straight into update_case_status."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    pattern = re.compile(r'update_case_status\(\s*[^,]+,\s*"([a-z_]+)"')
    offenders: list[str] = []
    for path in app_dir.rglob("*.py"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for value in pattern.findall(line):
                if value not in CASE_STATUSES:
                    offenders.append(f"{path.relative_to(app_dir.parent)}:{lineno} -> {value}")
    assert not offenders, "unknown case status written: " + "; ".join(offenders)
