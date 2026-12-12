#!/usr/bin/env python3
"""Run rollback-only PostgreSQL integration checks for tenant isolation.

The script uses unique fixture rows inside one transaction and always rolls the
transaction back. It must only run against a disposable Neon Preview branch.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def affected_rows(command_tag: str) -> int:
    # asyncpg returns tags such as "UPDATE 1" and "DELETE 0".
    return int(command_tag.rsplit(" ", 1)[1])


async def main() -> None:
    dsn = os.environ.get("NEON_DATABASE_URL", "").strip()
    if not dsn.startswith(("postgres://", "postgresql://")):
        raise SystemExit("NEON_DATABASE_URL is not a PostgreSQL DSN")

    conn = await asyncpg.connect(dsn, timeout=20, command_timeout=30)
    checks = 0
    try:
        async with conn.transaction():
            suffix = uuid.uuid4().hex
            owner_id, peer_id, outsider_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            court_a, court_b = uuid.uuid4(), uuid.uuid4()

            await conn.executemany(
                """INSERT INTO courts (id, code, name_ar)
                   VALUES ($1, $2, $3)""",
                [
                    (court_a, f"ci-a-{suffix}", f"اختبار تكامل أ {suffix}"),
                    (court_b, f"ci-b-{suffix}", f"اختبار تكامل ب {suffix}"),
                ],
            )
            for user_id, username, court_id in (
                (owner_id, f"ci-owner-{suffix}", court_a),
                (peer_id, f"ci-peer-{suffix}", court_a),
                (outsider_id, f"ci-outsider-{suffix}", court_b),
            ):
                await conn.execute(
                    """INSERT INTO platform_users
                       (id, username, full_name, password_hash, court_id)
                       VALUES ($1, $2, 'CI integration user', 'not-a-real-password', $3)""",
                    user_id, username, court_id,
                )

            async def workspace_item(kind: str = "session") -> uuid.UUID:
                item_id = uuid.uuid4()
                await conn.execute(
                    """INSERT INTO portal_workspace_items
                       (id, owner_id, kind, title, court_id)
                       VALUES ($1, $2, $3, 'integration fixture', $4)""",
                    item_id, owner_id, kind, court_a,
                )
                return item_id

            update_sql = """UPDATE portal_workspace_items SET title = $2
                WHERE id = $1 AND (owner_id = $3 OR
                (kind = ANY($4::text[]) AND
                ($5::boolean OR court_id = ANY($6::uuid[])))) RETURNING id"""

            # Owner update succeeds and RETURNING yields exactly one row.
            item = await workspace_item()
            row = await conn.fetchrow(
                update_sql, item, "owner-updated", owner_id,
                ["session"], False, [],
            )
            check(row is not None and row["id"] == item, "owner UPDATE/RETURNING failed")
            checks += 1

            # Same-court explicitly shared item can be updated.
            item = await workspace_item()
            row = await conn.fetchrow(
                update_sql, item, "shared-updated", peer_id,
                ["session"], False, [court_a],
            )
            check(row is not None, "same-court shared UPDATE was denied")
            checks += 1

            # Cross-court and non-shared-kind updates must affect no row.
            item = await workspace_item()
            row = await conn.fetchrow(
                update_sql, item, "must-not-update", outsider_id,
                ["session"], False, [court_b],
            )
            check(row is None, "cross-court UPDATE unexpectedly returned a row")
            checks += 1

            item = await workspace_item(kind="memo")
            row = await conn.fetchrow(
                update_sql, item, "must-not-update", peer_id,
                ["session"], False, [court_a],
            )
            check(row is None, "non-shared kind UPDATE unexpectedly returned a row")
            checks += 1

            delete_sql = """DELETE FROM portal_workspace_items
                WHERE id = $1 AND (owner_id = $2 OR
                (kind = ANY($3::text[]) AND
                ($4::boolean OR court_id = ANY($5::uuid[]))))"""

            # Owner DELETE and shared same-court DELETE each report one row.
            item = await workspace_item()
            tag = await conn.execute(delete_sql, item, owner_id, [], False, [])
            check(affected_rows(tag) == 1, f"owner DELETE tag was {tag!r}")
            checks += 1

            item = await workspace_item()
            tag = await conn.execute(
                delete_sql, item, peer_id, ["session"], False, [court_a]
            )
            check(affected_rows(tag) == 1, f"shared DELETE tag was {tag!r}")
            checks += 1

            # Cross-court and private-kind DELETEs report zero affected rows.
            item = await workspace_item()
            tag = await conn.execute(
                delete_sql, item, outsider_id, ["session"], False, [court_b]
            )
            check(affected_rows(tag) == 0, f"cross-court DELETE tag was {tag!r}")
            checks += 1

            item = await workspace_item(kind="memo")
            tag = await conn.execute(
                delete_sql, item, peer_id, ["session"], True, []
            )
            check(affected_rows(tag) == 0, f"private-kind DELETE tag was {tag!r}")
            checks += 1

            # Assistant message insertion is scoped by conversation owner.
            conversation_id = uuid.uuid4()
            await conn.execute(
                """INSERT INTO assistant_conversations (id, user_id, title)
                   VALUES ($1, $2, 'CI integration conversation')""",
                conversation_id, owner_id,
            )
            inserted = await conn.fetchrow(
                """INSERT INTO assistant_messages
                   (conversation_id, role, content)
                   SELECT $1, 'user', 'integration message'
                   WHERE EXISTS (
                     SELECT 1 FROM assistant_conversations
                     WHERE id = $1 AND user_id = $2
                   ) RETURNING id""",
                conversation_id, owner_id,
            )
            check(inserted is not None, "conversation owner could not insert message")
            checks += 1

            denied = await conn.fetchrow(
                """INSERT INTO assistant_messages
                   (conversation_id, role, content)
                   SELECT $1, 'user', 'must not be inserted'
                   WHERE EXISTS (
                     SELECT 1 FROM assistant_conversations
                     WHERE id = $1 AND user_id = $2
                   ) RETURNING id""",
                conversation_id, outsider_id,
            )
            check(denied is None, "non-owner inserted assistant message")
            checks += 1

            visible = await conn.fetchval(
                """SELECT count(*) FROM assistant_messages m
                   JOIN assistant_conversations c ON c.id = m.conversation_id
                   WHERE c.id = $1 AND c.user_id = $2""",
                conversation_id, owner_id,
            )
            hidden = await conn.fetchval(
                """SELECT count(*) FROM assistant_messages m
                   JOIN assistant_conversations c ON c.id = m.conversation_id
                   WHERE c.id = $1 AND c.user_id = $2""",
                conversation_id, outsider_id,
            )
            check(visible == 1 and hidden == 0, "assistant message visibility scope failed")
            checks += 1

            # Explicitly roll back all temporary users, courts and records.
            raise _RollbackAfterChecks(checks)
    except _RollbackAfterChecks as result:
        checks = result.checks
    finally:
        await conn.close()

    print(f"PostgreSQL tenant-isolation integration checks passed: {checks}")
    print("All fixture rows rolled back; no persistent test data was retained.")


class _RollbackAfterChecks(Exception):
    def __init__(self, checks: int) -> None:
        self.checks = checks


if __name__ == "__main__":
    asyncio.run(main())
