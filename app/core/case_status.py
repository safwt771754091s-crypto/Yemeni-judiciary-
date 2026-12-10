"""The `case_status` values the database accepts.

`sql/001_init_pgvector.sql` declares

    create type case_status as enum
        ('draft','submitted','under_review','judgment_ready','closed','archived');

Postgres rejects anything else at write time, but the in-memory repository keeps
the string as given. A status invented on the in-memory path therefore passes
every test and fails in production with

    invalid input value for enum case_status: "..."

which is how `needs_review` reached the live site. Write these constants rather
than literals so the two stores cannot disagree, and so a new status is a
deliberate change to the enum.
"""

CASE_STATUS_DRAFT = "draft"
CASE_STATUS_SUBMITTED = "submitted"
CASE_STATUS_UNDER_REVIEW = "under_review"
CASE_STATUS_JUDGMENT_READY = "judgment_ready"
CASE_STATUS_CLOSED = "closed"
CASE_STATUS_ARCHIVED = "archived"

CASE_STATUSES = frozenset(
    {
        CASE_STATUS_DRAFT,
        CASE_STATUS_SUBMITTED,
        CASE_STATUS_UNDER_REVIEW,
        CASE_STATUS_JUDGMENT_READY,
        CASE_STATUS_CLOSED,
        CASE_STATUS_ARCHIVED,
    }
)
