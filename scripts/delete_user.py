"""python scripts/delete_user.py <email>: revoke Google token, then delete the user (docs/02 §6).

Owner: M1 | Layer: edge | Status: implemented (T1.11)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Run from the repository root (the maintainer runs it, on request):

    python -m scripts.delete_user <email> [--yes] [--evidence-dir PATH]
    docker compose exec app python -m scripts.delete_user <email>

Order (docs/02 §6):
1. Revoke the Google token, if the user has a calendar connection. This goes through M7's
   ``calendar.service.disconnect`` (best effort at Google, then deletes the connection rows). While
   that function does not exist, the script warns on stderr and goes on.
2. Remove the evidence files from disk (P1 feature; P0 evidence is a note or a link).
3. ``DELETE FROM users``: the foreign keys cascade to everything the student owns and set the
   public content (activities, revisions, raw announcements, the LLM usage log) to NULL.

Each step runs in its own transaction, so a failure leaves a state that a second run can finish:
the script never deletes the user while the token or a file may still exist.

Exit codes: 0 done, 1 error or cancelled, 2 usage error, 3 no such account.

Privacy: the output holds counts only, never an email, a token or a file name. The script never
reads the token column. Unexpected errors are reported by class name only.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from uuid import UUID

from sqlalchemy import Uuid, column, delete, func, select, table
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import normalize_email
from app.db import get_session_factory
from app.models.platform import User
from app.modules.calendar import service as calendar_service

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3

EVIDENCE_DIR_ENV = "EVIDENCE_STORAGE_DIR"
DEFAULT_EVIDENCE_DIR = "data/evidence"

# (table, owner column): rows deleted with the account (docs/02 §6). Fixed names, never user input.
OWNED_TABLES: tuple[tuple[str, str], ...] = (
    ("auth_sessions", "user_id"),
    ("auth_challenges", "user_id"),
    ("student_profiles", "user_id"),
    ("busy_slots", "user_id"),
    ("calendar_connections", "user_id"),
    ("calendar_busy_intervals", "user_id"),
    ("score_entries", "user_id"),
    ("term_targets", "user_id"),
    ("participations", "user_id"),
    ("evidence", "owner_id"),
    ("notifications", "user_id"),
    ("hidden_activities", "user_id"),
    ("verification_tasks", "user_id"),
    ("activity_feedback", "user_id"),
)

# (table, column): public content or usage log that is kept and set to NULL (docs/02 §6).
DELINKED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("raw_announcements", "submitted_by"),
    ("activities", "created_by"),
    ("activities", "confirmed_by"),
    ("activity_revisions", "changed_by"),
    ("llm_call_logs", "user_id"),
)

CONNECTION_TABLE = "calendar_connections"

PROMPT_VI = "Nhập lại địa chỉ email của tài khoản để xác nhận xóa (không thể hoàn tác): "
EMPTY_EMAIL_VI = "Hãy nhập địa chỉ email của tài khoản cần xóa."
NOT_FOUND_VI = (
    "Không tìm thấy tài khoản với email này (có thể đã được xóa trước đó). Không có gì bị thay đổi."
)
CANCELLED_VI = "Đã hủy: chưa xóa gì."
REVOKE_MISSING_VI = (
    "Cảnh báo: calendar/service.py chưa có hàm disconnect (M7), nên token Google CHƯA được thu "
    "hồi. Tài khoản vẫn được xóa; hãy nhờ sinh viên gỡ quyền truy cập của ứng dụng trong tài "
    "khoản Google của họ."
)


class RevokeOutcome(StrEnum):
    """What happened to the Google token."""

    NOT_CONNECTED = "not_connected"
    REQUESTED = "requested"
    SKIPPED_MISSING = "skipped_missing"


class EvidenceFileError(Exception):
    """An evidence file cannot be resolved or removed. The message never names the file."""


@dataclass(frozen=True)
class DeletionCounts:
    """Row counts of one account, taken before the delete.

    ``removed`` maps a table to the rows deleted with the account; ``delinked`` maps
    ``"table.column"`` to the public rows that are kept and set to NULL.
    """

    removed: Mapping[str, int]
    delinked: Mapping[str, int]


@dataclass(frozen=True)
class EvidenceResult:
    """Evidence files removed now, and files that were already gone."""

    removed: int
    missing: int


def build_parser() -> argparse.ArgumentParser:
    """[script] Argument parser (the email is positional; ``--yes`` skips the confirmation)."""
    parser = argparse.ArgumentParser(
        prog="python -m scripts.delete_user",
        description="Xóa một tài khoản CampusQuest và dữ liệu cá nhân của tài khoản đó.",
    )
    parser.add_argument("email", help="email của tài khoản cần xóa")
    parser.add_argument("--yes", action="store_true", help="không hỏi xác nhận")
    parser.add_argument(
        "--evidence-dir",
        default=None,
        help=f"thư mục chứa tệp minh chứng (mặc định: biến {EVIDENCE_DIR_ENV}, "
        f"rồi {DEFAULT_EVIDENCE_DIR})",
    )
    return parser


def confirm_deletion(yes: bool, email: str, prompt: Callable[[str], str]) -> bool:
    """[script] True when the maintainer confirmed. The prompt never prints the email.

    ``yes`` skips the question. Otherwise the typed text must equal ``email`` (after
    normalizing). End of input or Ctrl-C counts as "no".

    >>> confirm_deletion(True, "a@b.vn", lambda _: "")
    True
    >>> confirm_deletion(False, "a@b.vn", lambda _: " A@B.vn ")
    True
    >>> confirm_deletion(False, "a@b.vn", lambda _: "c@b.vn")
    False
    """
    if yes:
        return True
    try:
        answer = prompt(PROMPT_VI)
    except (EOFError, KeyboardInterrupt):
        return False
    return normalize_email(answer) == email


def resolve_evidence_path(root: Path, storage_key: str) -> Path:
    """[pure] The file a ``storage_key`` points at, always inside ``root``.

    Raises ``EvidenceFileError`` for an empty key, a key with a NUL character, or a key that
    leaves ``root`` (``..``, an absolute path, a symlink that points outside). Touches no file.

    >>> resolve_evidence_path(Path("/data/evidence"), "ab/cd.pdf").as_posix().endswith("ab/cd.pdf")
    True
    """
    if not storage_key.strip() or "\x00" in storage_key:
        raise EvidenceFileError("Khóa lưu trữ tệp minh chứng không hợp lệ.")
    base = root.resolve()
    candidate = (base / storage_key).resolve()
    if candidate == base or not candidate.is_relative_to(base):
        raise EvidenceFileError("Khóa lưu trữ tệp minh chứng nằm ngoài thư mục minh chứng.")
    return candidate


def remove_evidence_files(root: Path, storage_keys: Sequence[str]) -> EvidenceResult:
    """[script] Delete the evidence files of one account.

    Every key is resolved first, so an invalid key stops the run before any file is removed.
    A file that is already gone counts as ``missing`` (a second run is safe). Any other OS error
    raises ``EvidenceFileError`` with the error class only.
    """
    paths = [resolve_evidence_path(root, key) for key in dict.fromkeys(storage_keys)]
    removed = 0
    missing = 0
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            missing += 1
        except OSError as error:
            raise EvidenceFileError(
                f"Không xóa được một tệp minh chứng ({type(error).__name__})."
            ) from None
        else:
            removed += 1
    return EvidenceResult(removed=removed, missing=missing)


def find_user_id(db: Session, email: str) -> UUID | None:
    """[script] The id of the account with this (normalized) email, or None."""
    return db.scalar(select(User.id).where(User.email == email))


def count_rows(db: Session, user_id: UUID) -> DeletionCounts:
    """[script] Count what the account owns and what stays de-linked. Counts only, no content."""
    removed = {name: _count(db, name, owner_column, user_id) for name, owner_column in OWNED_TABLES}
    delinked = {f"{name}.{col}": _count(db, name, col, user_id) for name, col in DELINKED_COLUMNS}
    return DeletionCounts(removed=removed, delinked=delinked)


def _count(db: Session, table_name: str, column_name: str, user_id: UUID) -> int:
    statement = (
        select(func.count())
        .select_from(table(table_name))
        .where(column(column_name, Uuid()) == user_id)
    )
    return int(db.scalar(statement) or 0)


def list_evidence_keys(db: Session, user_id: UUID) -> list[str]:
    """[script] Storage keys of the account's evidence files (rows without a file are skipped)."""
    evidence = table("evidence")
    rows = db.scalars(
        select(column("storage_key"))
        .select_from(evidence)
        .where(column("owner_id", Uuid()) == user_id, column("storage_key").is_not(None))
    )
    return [str(key) for key in rows]


def revoke_google_token(
    db: Session, user_id: UUID, *, calendar: object = calendar_service
) -> RevokeOutcome:
    """[script] Ask M7 to revoke the token and delete the connection. Does not commit.

    ``calendar.disconnect(db, user_id)`` is looked up with ``getattr`` because M7's service is
    still a skeleton. When it is missing, warn on stderr and return ``SKIPPED_MISSING``. Errors
    from ``disconnect`` propagate. M7 revokes on a best-effort basis, so ``REQUESTED`` means "the
    revoke was asked for", not "Google confirmed it".
    """
    disconnect = getattr(calendar, "disconnect", None)
    if disconnect is None:
        print(REVOKE_MISSING_VI, file=sys.stderr)
        return RevokeOutcome.SKIPPED_MISSING
    disconnect(db, user_id)
    return RevokeOutcome.REQUESTED


def delete_user_row(db: Session, user_id: UUID) -> int:
    """[script] ``DELETE FROM users``; the database cascades. Returns the rows deleted (0 or 1)."""
    result = db.execute(
        delete(User).where(User.id == user_id).execution_options(synchronize_session=False)
    )
    return int(result.rowcount)


def plan_lines(counts: DeletionCounts) -> list[str]:
    """[pure] The list shown before the confirmation. Table names and counts only."""
    lines = ["Sẽ xóa tài khoản và các dữ liệu cá nhân sau:"]
    lines += [f"  {name}: {number}" for name, number in counts.removed.items()]
    lines.append("Nội dung công khai được giữ lại nhưng bỏ liên kết với tài khoản:")
    lines += [f"  {name}: {number}" for name, number in counts.delinked.items()]
    return lines


def report_lines(
    counts: DeletionCounts, revoke: RevokeOutcome, evidence: EvidenceResult
) -> list[str]:
    """[pure] The final report. Counts only: no email, no token, no file name."""
    revoke_text = {
        RevokeOutcome.NOT_CONNECTED: "Google Calendar: không có kết nối.",
        RevokeOutcome.REQUESTED: "Google Calendar: đã gửi yêu cầu thu hồi token (best effort).",
        RevokeOutcome.SKIPPED_MISSING: "Google Calendar: token CHƯA được thu hồi (xem cảnh báo).",
    }[revoke]
    lines = ["Đã xóa tài khoản.", revoke_text]
    lines.append(
        f"Tệp minh chứng: đã xóa {evidence.removed}, đã không còn trên đĩa {evidence.missing}."
    )
    lines.append("Số dòng đã xóa:")
    lines += [f"  {name}: {number}" for name, number in counts.removed.items()]
    lines.append("Số dòng công khai được giữ lại (bỏ liên kết):")
    lines += [f"  {name}: {number}" for name, number in counts.delinked.items()]
    return lines


def _describe(error: Exception) -> str:
    """Safe text for an error: the Vietnamese message of an AppError, else the class name."""
    if isinstance(error, AppError):
        return error.message_vi
    return type(error).__name__


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] = input,
    session_factory: Callable[[], Session] | None = None,
    calendar: object = calendar_service,
) -> int:
    """[script] Delete one account. Returns the exit code (0 ok, 1 error, 2 usage, 3 not found)."""
    args = build_parser().parse_args(argv)  # argparse exits with code 2 on a usage error
    env = os.environ if environ is None else environ
    email = normalize_email(args.email)
    if not email:
        print(EMPTY_EMAIL_VI, file=sys.stderr)
        return EXIT_USAGE
    evidence_root = Path(args.evidence_dir or env.get(EVIDENCE_DIR_ENV) or DEFAULT_EVIDENCE_DIR)

    try:
        factory = session_factory if session_factory is not None else get_session_factory()
        with factory() as db:
            user_id = find_user_id(db, email)
            counts = count_rows(db, user_id) if user_id is not None else None
    except (SQLAlchemyError, AppError) as error:
        print(f"Không đọc được cơ sở dữ liệu ({_describe(error)}). Chưa xóa gì.", file=sys.stderr)
        return EXIT_ERROR
    if user_id is None or counts is None:
        print(NOT_FOUND_VI, file=sys.stderr)
        return EXIT_NOT_FOUND

    print("\n".join(plan_lines(counts)))
    if not confirm_deletion(args.yes, email, prompt):
        print(CANCELLED_VI, file=sys.stderr)
        return EXIT_ERROR

    # Step 1: Google token. A failure here stops everything: the token would stay valid.
    revoke = RevokeOutcome.NOT_CONNECTED
    if counts.removed.get(CONNECTION_TABLE, 0) > 0:
        try:
            with factory() as db:
                revoke = revoke_google_token(db, user_id, calendar=calendar)
                db.commit()
        except Exception as error:  # noqa: BLE001 - any failure must stop before the delete
            print(
                f"Không thu hồi được token Google ({_describe(error)}). "
                "Chưa xóa tài khoản; có thể chạy lại.",
                file=sys.stderr,
            )
            return EXIT_ERROR

    # Step 2: evidence files. Read the keys now: they vanish with the rows in step 3.
    try:
        with factory() as db:
            keys = list_evidence_keys(db, user_id)
        evidence = remove_evidence_files(evidence_root, keys)
    except EvidenceFileError as error:
        print(f"{error} Chưa xóa tài khoản; có thể chạy lại.", file=sys.stderr)
        return EXIT_ERROR
    except (SQLAlchemyError, AppError) as error:
        print(
            f"Không đọc được danh sách tệp minh chứng ({_describe(error)}). Chưa xóa tài khoản.",
            file=sys.stderr,
        )
        return EXIT_ERROR

    # Step 3: the account. The cascades remove everything else.
    try:
        with factory() as db:
            deleted = delete_user_row(db, user_id)
            db.commit()
    except (SQLAlchemyError, AppError) as error:
        print(f"Không xóa được tài khoản ({_describe(error)}). Có thể chạy lại.", file=sys.stderr)
        return EXIT_ERROR
    if deleted == 0:
        print(NOT_FOUND_VI, file=sys.stderr)
        return EXIT_NOT_FOUND

    print("\n".join(report_lines(counts, revoke, evidence)))
    return EXIT_OK


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
