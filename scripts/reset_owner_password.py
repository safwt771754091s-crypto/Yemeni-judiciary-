#!/usr/bin/env python
"""Reset the platform owner's password to the value in the current environment.

A deploy generates ``OWNER_PASSWORD`` once, when it writes ``.env``. The owner
row, however, is seeded only when the platform has no users: a redeploy over an
existing database keeps the original hash, so the freshly generated password
does not log in and the operator is locked out of their own platform.

Run this after such a deploy to make the stored hash match ``.env`` again::

    .venv/bin/python scripts/reset_owner_password.py

The password is read from the environment (``.env`` is loaded by the settings
loader), never from the command line, so it does not land in shell history.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.errors import DatabaseUnavailableError
from app.core.security import verify_password
from app.db.user_repository import user_repository


async def main() -> int:
    try:
        return await _reset()
    except DatabaseUnavailableError as exc:
        print(f"تعذّر الاتصال بقاعدة البيانات: {exc}", file=sys.stderr)
        return 1


async def _reset() -> int:
    user = await user_repository.get_by_username(settings.owner_username)
    if user is None:
        print(
            f"لا يوجد مستخدم باسم {settings.owner_username!r}. "
            "شغّل المنصة أولاً لتهيئة المالك.",
            file=sys.stderr,
        )
        return 1

    if verify_password(settings.owner_seed_password, user.get("password_hash", "")):
        print("كلمة المرور الحالية مطابقة بالفعل — لا حاجة لإعادة التعيين.")
        return 0

    updated = await user_repository.set_password(user["id"], settings.owner_seed_password)
    if updated is None:
        print("تعذّر تحديث كلمة المرور.", file=sys.stderr)
        return 1

    print(f"أُعيد تعيين كلمة مرور المالك {settings.owner_username!r} إلى القيمة في .env.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
