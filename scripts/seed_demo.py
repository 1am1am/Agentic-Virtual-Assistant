"""Seed: --base (term, accounts sv1-sv4), --activities, --reset-demo. Owners M3 + M4 (base seed by M1).

Owner: M3 | Layer: edge | Status: --base implemented (T1.8, M1); --activities and --reset-demo implemented (M3); refuses to run in production (T1.12.3, M1)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md

Run from the repository root: ``python -m scripts.seed_demo --base`` (docs/planning/04 §5).

Production guard (T1.12.3): with ``APP_ENV=production`` every option is refused (exit code 2)
before any database or prompt, because the demo accounts share a known password and
``--reset-demo`` deletes data. ``APP_ENV`` is read with ``app.config.read_app_env`` so the refusal
also works when the other production settings are missing.

``--base`` makes the data every demo needs and nothing else:
- the current term, through ``profile.service.get_current_term`` (M8 creates the default term of
  today's date when the table is empty; this script never writes ``terms`` itself);
- the accounts sv1 (main persona, onboarded), sv2 (submitter), sv3 and sv4 (reporters).

It is idempotent: an existing account is left untouched (its password is never changed). The shared
password is NEVER stored in the repository: it comes from the environment variable
DEMO_SEED_PASSWORD or from a hidden prompt, and is never printed or logged.

``--activities`` (needs ``--base`` first) publishes the demo activities of
``data/demo/seed_activities.yaml``: content of real public announcements (golden set), dates counted
from the day of the run so they are upcoming during the demo. Each one is a manual activity
submitted by ``sv2`` through ``catalog.create_manual_activity`` (USER-sourced values, no Gemini
extraction); M5's evaluation then estimates its ĐRL from the active regulation. Idempotent: an
activity whose title is already in the catalog is skipped. An item with ``planned_by`` (one activity
that happened yesterday) is put on that account's tracker as "planned", for demo part 8.

``--reset-demo`` (asks to type RESET, or ``--yes``) brings the demo back to its start between
rehearsals: it deletes the activities and submissions that sv1–sv4 created (the database cascades
to their sources, revisions, tasks, reports, evaluations, participations and notifications), then
everything personal of sv1–sv4 (profile, busy slots, scores, targets, tracker, notifications; the
Google connection through M7's ``calendar.service.disconnect``, which revokes the token first). The
accounts come back with the SAME id and password hash, so nobody types a password again; sv1 is
marked onboarded again like ``--base`` does. The term, the regulations, the LLM cache (replay) and
everything of other users are kept. Combine: ``--reset-demo --activities``.
"""

import argparse
import getpass
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import AppEnv, read_app_env
from app.contracts.activity import ActivityEdit, ActivitySearchQuery
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.extraction import ExplicitDRLClaim
from app.contracts.tracker import TransitionRequest
from app.core import timeutil
from app.core.errors import AppError, ValidationError
from app.core.security import hash_password, password_error
from app.db import get_session_factory
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.models.platform import User
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service
from app.modules.profile import service as profile_service
from app.modules.tracker import service as tracker_service

PASSWORD_ENV = "DEMO_SEED_PASSWORD"
MIN_SEED_PASSWORD_LENGTH = 12
SEED_ACTIVITIES_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "demo" / "seed_activities.yaml"
)
SUBMITTER_KEY = "sv2"  # docs/planning/04 §6: sv2 is the submitter of the seeded activities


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


# --- --activities ------------------------------------------------------------------------------


class SeedClaim(BaseModel):
    """An explicit ĐRL promise copied from the announcement (``excerpt`` is its exact sentence)."""

    model_config = ConfigDict(extra="forbid")

    points_text: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)
    points_min: float | None = None
    points_max: float | None = None
    category_text: str | None = None


class SeedActivity(BaseModel):
    """One demo activity of ``data/demo/seed_activities.yaml`` (see the file's header)."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    golden: str = Field(pattern=r"^G\d{3}$")
    source_url: str = Field(min_length=1)
    title: str = Field(min_length=1)
    summary: str | None = None
    organizer: str | None = None
    format: ActivityFormat
    location_text: str | None = None
    campus_code: str | None = None
    online_platform: str | None = None
    tags: list[ActivityTag] = Field(default_factory=list)
    day_offset: int = Field(ge=-7, le=60)  # negative = already happened (demo part 8)
    start: time
    end: time | None = None
    planned_by: str | None = None  # a DEMO_ACCOUNTS key: put on that account's tracker as planned
    explicit_drl: list[SeedClaim] = Field(default_factory=list)

    @model_validator(mode="after")
    def _end_after_start(self) -> "SeedActivity":
        if self.end is not None and self.end <= self.start:
            raise ValueError(f"{self.key}: end must be after start")
        if self.planned_by is not None and self.planned_by not in {a.key for a in DEMO_ACCOUNTS}:
            raise ValueError(f"{self.key}: planned_by must be one of sv1–sv4")
        return self


class SeedActivitiesFile(BaseModel):
    """The whole file: unique keys and titles (a title is how a second run recognises an activity)."""

    model_config = ConfigDict(extra="forbid")

    activities: list[SeedActivity] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> "SeedActivitiesFile":
        for field in ("key", "title"):
            values = [getattr(a, field) for a in self.activities]
            if len(values) != len(set(values)):
                raise ValueError(f"activity {field}s must be unique")
        return self


def load_seed_activities(path: Path | None = None) -> list[SeedActivity]:
    """Read and validate ``data/demo/seed_activities.yaml``."""
    with (path or SEED_ACTIVITIES_PATH).open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return SeedActivitiesFile.model_validate(raw).activities


def local_moment(day: date, at: time) -> datetime:
    """[pure] ``day`` at ``at`` in Asia/Ho_Chi_Minh, as an aware UTC datetime (stored in UTC).

    >>> local_moment(date(2026, 12, 3), time(14, 0)).isoformat()
    '2026-12-03T07:00:00+00:00'
    """
    return datetime.combine(day, at, tzinfo=timeutil.LOCAL_TZ).astimezone(UTC)


def activity_edit(item: SeedActivity, today: date) -> ActivityEdit:
    """[pure] The manual-activity values of ``item``, dated ``day_offset`` days after ``today``."""
    day = today + timedelta(days=item.day_offset)
    return ActivityEdit(
        title=item.title,
        summary=item.summary,
        organizer=item.organizer,
        format=item.format,
        location_text=item.location_text,
        campus_code=item.campus_code,
        online_platform=item.online_platform,
        start_at=local_moment(day, item.start),
        start_has_time=True,
        end_at=local_moment(day, item.end) if item.end is not None else None,
        roles_offered=[ParticipantRole.PARTICIPANT],
        tags=list(item.tags),
        explicit_drl=[
            ExplicitDRLClaim(
                category_text=c.category_text,
                points_text=c.points_text,
                points_min=c.points_min,
                points_max=c.points_max,
                applies_to_role=None,
                combination_hint=None,
                excerpt=c.excerpt,
            )
            for c in item.explicit_drl
        ],
    )


@dataclass(frozen=True)
class ActivitiesReport:
    """What ``seed_activities`` did (activity keys), for the message printed at the end."""

    created: tuple[str, ...]
    existing: tuple[str, ...]
    pending: tuple[str, ...]  # the catalog asked sv2 to confirm (e.g. a possible duplicate)
    planned: tuple[str, ...] = ()  # "<activity key> (<account key>)" put on a tracker as planned


def _catalog_id(db: Session, title: str) -> UUID | None:
    """The id of the published or cancelled activity titled ``title`` (past ones included)."""
    page = catalog_service.search_activities(
        db,
        ActivitySearchQuery(text=title, include_past=True, include_cancelled=True, page_size=50),
    )
    return next((summary.id for summary in page.items if summary.title == title), None)


def _plan(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """Track the activity and move it to "planned" (M8's tracker; no-op when already further)."""
    participation = tracker_service.track(db, user_id, activity_id)
    if participation.status == ParticipationStatus.INTERESTED:
        tracker_service.transition(
            db,
            user_id,
            participation.id,
            TransitionRequest(to_status=ParticipationStatus.PLANNED),
        )


def seed_activities(db: Session, items: Sequence[SeedActivity], *, today: date) -> ActivitiesReport:
    """[script] Publish the missing demo activities as ``sv2``'s manual activities. Idempotent.

    Does not commit (IO-06). Needs the catalog runtime bound (``create_app()``) and ``--base``.
    """
    submitter_email = next(a.email for a in DEMO_ACCOUNTS if a.key == SUBMITTER_KEY)
    submitter = _find_user(db, submitter_email)
    if submitter is None:
        raise ValidationError(
            f"Chưa có tài khoản {SUBMITTER_KEY}: chạy 'python -m scripts.seed_demo --base' trước."
        )
    created: list[str] = []
    existing: list[str] = []
    pending: list[str] = []
    planned: list[str] = []
    for item in items:
        activity_id = _catalog_id(db, item.title)
        if activity_id is not None:
            existing.append(item.key)
        else:
            outcome = catalog_service.create_manual_activity(
                db, submitter.id, None, activity_edit(item, today)
            )
            if outcome.status != ActivityStatus.PUBLISHED:
                pending.append(item.key)
                continue
            created.append(item.key)
            activity_id = outcome.activity_id
        if item.planned_by is not None:
            email = next(a.email for a in DEMO_ACCOUNTS if a.key == item.planned_by)
            planner = _find_user(db, email)
            if planner is not None:
                _plan(db, planner.id, activity_id)
                planned.append(f"{item.key} ({item.planned_by})")
    return ActivitiesReport(tuple(created), tuple(existing), tuple(pending), tuple(planned))


# --- --reset-demo ------------------------------------------------------------------------------

RESET_WORD = "RESET"


@dataclass(frozen=True)
class ResetReport:
    """What ``reset_demo`` did (counts only: no email, no title)."""

    accounts: tuple[str, ...]  # keys of the accounts that were reset
    missing: tuple[str, ...]  # keys with no account (run --base)
    activities: int  # activities created by sv1–sv4, deleted with what hangs on them
    submissions: int  # raw announcements submitted by sv1–sv4


def reset_demo(db: Session, *, calendar: object = calendar_service) -> ResetReport:
    """[script] Delete what sv1–sv4 created and everything personal of them; keep the accounts.

    Does not commit (IO-06). Each account comes back with its id, email, display name and
    password hash; failed logins and locks are cleared. ``calendar.disconnect`` (M7) revokes a
    Google token before the rows go, as ``scripts/delete_user.py`` does.
    """
    disconnect = getattr(calendar, "disconnect", None)
    accounts: list[str] = []
    missing: list[str] = []
    activities = submissions = 0
    for account in DEMO_ACCOUNTS:
        user = _find_user(db, account.email)
        if user is None:
            missing.append(account.key)
            continue
        if disconnect is not None:
            disconnect(db, user.id)
        activities += db.execute(
            delete(Activity)
            .where(Activity.created_by == user.id)
            .execution_options(synchronize_session=False)
        ).rowcount
        submissions += db.execute(
            delete(RawAnnouncement)
            .where(RawAnnouncement.submitted_by == user.id)
            .execution_options(synchronize_session=False)
        ).rowcount
        kept = {
            "id": user.id,
            "email": user.email,
            "password_hash": user.password_hash,
            "display_name": user.display_name,
            "is_active": user.is_active,
        }
        db.expunge(user)
        # The database cascades to the profile, busy slots, scores, targets, tracker,
        # notifications, tasks and reports of this account (docs/02 §6).
        db.execute(
            delete(User).where(User.id == kept["id"]).execution_options(synchronize_session=False)
        )
        db.add(User(**kept))
        db.flush()
        accounts.append(account.key)

    complete = getattr(profile_service, "complete_onboarding", None)
    if complete is not None:
        for account in DEMO_ACCOUNTS:
            if account.onboarded and account.key in accounts:
                user = _find_user(db, account.email)
                if user is not None:
                    complete(db, user.id)
    return ResetReport(tuple(accounts), tuple(missing), activities, submissions)


def _run_reset() -> ResetReport:
    with get_session_factory()() as db:
        report = reset_demo(db)
        db.commit()
    return report


def _run_activities() -> ActivitiesReport:
    """[script] Bind the app runtime, seed the activities and commit (events run after the commit)."""
    from app.main import create_app  # composition root: binds the catalog runtime and handlers

    create_app()
    today = timeutil.to_local(timeutil.now()).date()
    with get_session_factory()() as db:
        report = seed_activities(db, load_seed_activities(), today=today)
        db.commit()
    return report


def build_parser() -> argparse.ArgumentParser:
    """[pure] The command line: at least one of --base, --activities, --reset-demo."""
    parser = argparse.ArgumentParser(description="Dữ liệu mẫu cho bản demo CampusQuest.")
    parser.add_argument(
        "--base", action="store_true", help="Học kỳ hiện tại và tài khoản sv1–sv4 (idempotent)"
    )
    parser.add_argument(
        "--activities",
        action="store_true",
        help="Hoạt động mẫu từ data/demo/seed_activities.yaml, do sv2 gửi (chạy sau --base)",
    )
    parser.add_argument(
        "--reset-demo",
        action="store_true",
        help="Xoá những gì sv1–sv4 đã tạo và dữ liệu cá nhân của họ, giữ tài khoản và mật khẩu",
    )
    parser.add_argument(
        "--yes", action="store_true", help="Không hỏi xác nhận khi --reset-demo (dùng trong script)"
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] = getpass.getpass,
    confirm: Callable[[str], str] = input,
) -> int:
    """[script] Run the requested seed steps. Returns the process exit code (0 ok, 1 error, 2 usage).

    In production it prints one English line to stderr and raises ``SystemExit(2)`` (T1.12.3).
    """
    if read_app_env() == AppEnv.PRODUCTION:
        print(
            "seed_demo refuses to run when APP_ENV=production: "
            "it would create demo accounts or delete data on the live server.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.base or args.activities or args.reset_demo):
        parser.error("Chọn ít nhất một tùy chọn: --base, --activities hoặc --reset-demo.")
    if args.reset_demo and not args.yes:
        answer = confirm(
            "Xoá mọi hoạt động, thông báo và dữ liệu cá nhân của sv1–sv4 (giữ tài khoản). "
            f"Gõ {RESET_WORD} để tiếp tục: "
        )
        if answer.strip() != RESET_WORD:
            print("Đã huỷ, không xoá gì.", file=sys.stderr)
            return 1

    try:
        if args.reset_demo:
            _print_reset_report(_run_reset())
        if args.base:
            password = resolve_password(os.environ if environ is None else environ, prompt)
            with get_session_factory()() as db:
                report = seed_base(db, password)
                db.commit()
            _print_base_report(report)
        if args.activities:
            _print_activities_report(_run_activities())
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

    return 0


def _print_base_report(report: SeedReport) -> None:
    print(f"Học kỳ hiện tại: {report.term_code}")
    print(f"Tài khoản mới: {', '.join(report.created) or 'không'}")
    print(f"Tài khoản đã có (giữ nguyên): {', '.join(report.existing) or 'không'}")
    if report.onboarding_pending:
        print(
            "Lưu ý: sv1 chưa được đánh dấu đã onboarding "
            "(chờ M8 xuất complete_onboarding trong profile/service.py).",
            file=sys.stderr,
        )


def _print_reset_report(report: ResetReport) -> None:
    print(f"Tài khoản đã đặt lại (giữ mật khẩu): {', '.join(report.accounts) or 'không'}")
    print(f"Hoạt động đã xoá: {report.activities}; thông báo đã gửi đã xoá: {report.submissions}")
    if report.missing:
        print(
            f"Chưa có tài khoản: {', '.join(report.missing)} (chạy --base).",
            file=sys.stderr,
        )


def _print_activities_report(report: ActivitiesReport) -> None:
    print(f"Hoạt động mới đã đăng: {len(report.created)} ({', '.join(report.created) or 'không'})")
    print(f"Hoạt động đã có (bỏ qua): {', '.join(report.existing) or 'không'}")
    if report.planned:
        print(f"Đã thêm vào trang Theo dõi (Dự định tham gia): {', '.join(report.planned)}")
    if report.pending:
        print(
            f"Cần sv2 xác nhận (nghi trùng): {', '.join(report.pending)}. "
            "Đăng nhập sv2 và mở /tasks.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
