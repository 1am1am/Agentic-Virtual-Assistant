"""Seed: --base (term, accounts sv1-sv4), --activities, --reset-demo. Owners M3 + M4 (base seed by M1).

Owner: M3 | Layer: edge | Status: --base implemented (T1.8, M1); --activities and --reset-demo: skeleton (M3 + M4)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md

Run from the repository root: ``python -m scripts.seed_demo --base`` (docs/planning/04 §5).

``--base`` makes the data every demo needs and nothing else:
- the current term, through ``profile.service.get_current_term`` (M8 creates the default term of
  today's date when the table is empty; this script never writes ``terms`` itself);
- the accounts sv1 (main persona, onboarded), sv2 (submitter), sv3 and sv4 (reporters).

It is idempotent: an existing account is left untouched (its password is never changed). The shared
password is NEVER stored in the repository: it comes from the environment variable
DEMO_SEED_PASSWORD or from a hidden prompt, and is never printed or logged.
"""

import argparse
import getpass
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ValidationError
from app.core.security import hash_password, password_error
from app.db import get_session_factory
from app.models.platform import User
from app.modules.profile import service as profile_service

PASSWORD_ENV = "DEMO_SEED_PASSWORD"
MIN_SEED_PASSWORD_LENGTH = 12


@dataclass(frozen=True)
class DemoAccount:
    """One seeded account. ``email`` is already lowercase (the users table CHECKs it)."""

    key: str
    email: str
    display_name: str
    onboarded: bool


DEMO_ACCOUNTS: tuple[DemoAccount, ...] = (
    DemoAccount("sv1", "sv1@campusquest.test", "Sinh viên 1 (demo)", True),
    DemoAccount("sv2", "sv2@campusquest.test", "Sinh viên 2 (demo)", False),
    DemoAccount("sv3", "sv3@campusquest.test", "Sinh viên 3 (demo)", False),
    DemoAccount("sv4", "sv4@campusquest.test", "Sinh viên 4 (demo)", False),
)


@dataclass(frozen=True)
class SeedReport:
    """What ``seed_base`` did, for the message printed at the end."""

    term_code: str
    created: tuple[str, ...]
    existing: tuple[str, ...]
    onboarding_pending: bool  # True when profile.service has no complete_onboarding yet


def seed_password_error(password: str) -> str | None:
    """[pure] Vietnamese message if ``password`` is not allowed for the demo accounts, else None.

    The app accepts 8 to 128 characters (AUTH-01); the demo accounts need at least 12.

    >>> seed_password_error("a" * 11) is None, seed_password_error("a" * 12) is None
    (False, True)
    """
    base = password_error(password)
    if base is not None:
        return base
    if len(password) < MIN_SEED_PASSWORD_LENGTH:
        return f"Mật khẩu tài khoản demo cần ít nhất {MIN_SEED_PASSWORD_LENGTH} ký tự."
    return None


def resolve_password(environ: Mapping[str, str], prompt: Callable[[str], str]) -> str:
    """[pure] The shared demo password: ``DEMO_SEED_PASSWORD`` if set and not empty, else asked twice.

    Raises ``ValidationError`` (Vietnamese ``message_vi``) when the two entries differ or the
    password is not allowed. The message never contains the password.

    >>> resolve_password({"DEMO_SEED_PASSWORD": "mat-khau-demo-1"}, input)
    'mat-khau-demo-1'
    """
    password = environ.get(PASSWORD_ENV) or None  # an empty variable counts as not set
    if password is None:
        password = prompt("Mật khẩu chung cho sv1–sv4 (không hiện khi gõ): ")
        if password != prompt("Nhập lại mật khẩu: "):
            raise ValidationError("Hai lần nhập mật khẩu không giống nhau.")
    error = seed_password_error(password)
    if error is not None:
        raise ValidationError(error)
    return password


def _find_user(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def seed_base(db: Session, password: str) -> SeedReport:
    """[script] Create the current term and the missing accounts; mark sv1 onboarded. Idempotent.

    Does not commit: the caller owns the transaction (IO-06). Existing accounts are skipped, so a
    second run changes nothing.
    """
    term = profile_service.get_current_term(db)
    created: list[str] = []
    existing: list[str] = []
    users: dict[str, User] = {}
    for account in DEMO_ACCOUNTS:
        user = _find_user(db, account.email)
        if user is None:
            user = User(
                email=account.email,
                password_hash=hash_password(password),
                display_name=account.display_name,
            )
            db.add(user)
            db.flush()
            created.append(account.key)
        else:
            existing.append(account.key)
        users[account.key] = user

    # M8 has to export complete_onboarding from profile/service.py (IO-02). Until then sv1 keeps
    # the onboarding wizard and the report says so.
    complete = getattr(profile_service, "complete_onboarding", None)
    pending = False
    for account in DEMO_ACCOUNTS:
        if not account.onboarded:
            continue
        if complete is None:
            pending = True
        else:
            complete(db, users[account.key].id)
    return SeedReport(term.code, tuple(created), tuple(existing), pending)


def build_parser() -> argparse.ArgumentParser:
    """[pure] The command line: at least one of --base, --activities, --reset-demo."""
    parser = argparse.ArgumentParser(description="Dữ liệu mẫu cho bản demo CampusQuest.")
    parser.add_argument(
        "--base", action="store_true", help="Học kỳ hiện tại và tài khoản sv1–sv4 (idempotent)"
    )
    parser.add_argument(
        "--activities", action="store_true", help="Hoạt động mẫu (M3 + M4, chưa triển khai)"
    )
    parser.add_argument(
        "--reset-demo", action="store_true", help="Đặt lại dữ liệu demo (M3 + M4, chưa triển khai)"
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] = getpass.getpass,
) -> int:
    """[script] Run the requested seed steps. Returns the process exit code (0 ok, 1 error, 2 usage)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.base or args.activities or args.reset_demo):
        parser.error("Chọn ít nhất một tùy chọn: --base, --activities hoặc --reset-demo.")
    if args.activities or args.reset_demo:
        print(
            "--activities và --reset-demo chưa được triển khai (M3 + M4). "
            "Chạy riêng --base nếu chỉ cần học kỳ và tài khoản.",
            file=sys.stderr,
        )
        return 2

    try:
        password = resolve_password(os.environ if environ is None else environ, prompt)
        with get_session_factory()() as db:
            report = seed_base(db, password)
            db.commit()
    except AppError as error:
        print(error.message_vi, file=sys.stderr)
        return 1
    except SQLAlchemyError as error:
        print(
            f"Không ghi được dữ liệu mẫu ({type(error).__name__}). "
            "Kiểm tra PostgreSQL và chạy 'alembic upgrade head' trước.",
            file=sys.stderr,
        )
        return 1

    print(f"Học kỳ hiện tại: {report.term_code}")
    print(f"Tài khoản mới: {', '.join(report.created) or 'không'}")
    print(f"Tài khoản đã có (giữ nguyên): {', '.join(report.existing) or 'không'}")
    if report.onboarding_pending:
        print(
            "Lưu ý: sv1 chưa được đánh dấu đã onboarding "
            "(chờ M8 xuất complete_onboarding trong profile/service.py).",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
