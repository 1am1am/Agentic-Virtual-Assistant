"""Grant admin role to one or more existing user accounts (Plan 3 RBAC).

Owner: M5 | Layer: edge | Status: implemented (Plan 3 RBAC)

Usage:
    python scripts/make_admin.py user1@hcmus.edu.vn [user2@hcmus.edu.vn ...]
    ADMIN_EMAILS=user1@hcmus.edu.vn,user2@hcmus.edu.vn python scripts/make_admin.py
"""

from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import select

from app.db import get_session_factory
from app.models.platform import User


def _parse_emails(cli_emails: list[str], env_value: str) -> list[str]:
    raw = list(cli_emails)
    if env_value.strip():
        raw.extend(part.strip() for part in env_value.split(","))
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        normalized = item.strip().lower()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def promote_admins(emails: list[str]) -> tuple[list[str], list[str]]:
    """Set ``role='admin'`` for each existing user in ``emails``.

    Returns ``(updated_emails, missing_emails)``.
    """
    updated: list[str] = []
    missing: list[str] = []
    with get_session_factory()() as db:
        for email in emails:
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                missing.append(email)
                continue
            user.role = "admin"
            updated.append(email)
        db.commit()
    return updated, missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Grant admin role to existing users.")
    parser.add_argument("emails", nargs="*", help="User email addresses to promote to admin.")
    args = parser.parse_args(argv)

    emails = _parse_emails(args.emails, os.environ.get("ADMIN_EMAILS", ""))
    if not emails:
        print("Cần truyền ít nhất 1 email qua tham số hoặc biến ADMIN_EMAILS.", file=sys.stderr)
        return 2

    updated, missing = promote_admins(emails)
    for email in updated:
        print(f"Đã cấp quyền admin: {email}")
    for email in missing:
        print(f"Không tìm thấy tài khoản: {email}", file=sys.stderr)
    return 1 if missing and not updated else 0


if __name__ == "__main__":
    raise SystemExit(main())
