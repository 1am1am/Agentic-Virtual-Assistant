"""PostgreSQL test for scripts/delete_user.py (T1.11): the real SQL, the cascades, the files.

Owner: M1 | Layer: test | Status: implemented (T1.11)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Uses the throwaway-database fixtures of tests/unit/core/conftest.py (`pg_models_engine`, `seed`):
skipped locally without PostgreSQL, failing in CI. The Google client is never involved: the
calendar service is replaced by a recorder.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import Engine, insert, text

from app.core.accounts import digest
from app.db import session_factory_for
from app.models.calendar import CalendarBusyInterval
from app.models.catalog import ActivityRevision
from app.models.drl_eval import ScoreEntry, TermTarget
from app.models.ingestion import RawAnnouncement
from app.models.notifications import Notification
from app.models.platform import AuthChallenge, AuthSession, LLMCallLog
from app.models.profile import BusySlot, StudentProfile
from app.models.recommendation import HiddenActivity
from app.models.tracker import Evidence
from app.models.verification import ActivityFeedback, VerificationTask
from scripts import delete_user as du

LEAVING = "leaving@example.com"
STAYING = "staying@example.com"
TOKEN_BYTES = "gAAAAA-not-a-real-token"  # the value Seed.calendar_connection stores
NOW = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)

EXPECTED_REMOVED = {name: 1 for name, _ in du.OWNED_TABLES} | {"evidence": 2}
EXPECTED_DELINKED = {f"{name}.{column}": 1 for name, column in du.DELINKED_COLUMNS}


def populate(engine: Engine, seed, email: str, term, version, evidence_dir: Path) -> UUID:
    """Give the user one row in every owned and de-linked table (two evidence rows, one a file)."""
    user = seed.user(email)
    activity = seed.activity(created_by=user, confirmed_by=user)
    shared = seed.activity()
    participation = seed.participation(user, shared, term)
    seed.calendar_connection(user)
    key = f"{user}/proof.pdf"
    (evidence_dir / str(user)).mkdir(parents=True)
    (evidence_dir / key).write_bytes(b"pdf")
    with engine.begin() as connection:
        connection.execute(
            insert(AuthSession).values(
                user_id=user, digest=digest(f"session:{user}"), role="user", expires_at=NOW
            )
        )
        connection.execute(
            insert(AuthChallenge).values(
                user_id=user, digest=digest(f"challenge:{user}"), purpose="verify", expires_at=NOW
            )
        )
        connection.execute(insert(StudentProfile).values(user_id=user))
        connection.execute(
            insert(BusySlot).values(
                user_id=user,
                term_id=term,
                kind="one_off",
                start_at=NOW,
                end_at=NOW + timedelta(hours=1),
                source="manual",
            )
        )
        connection.execute(
            insert(CalendarBusyInterval).values(
                user_id=user, calendar_id="primary", start_at=NOW, end_at=NOW + timedelta(hours=1)
            )
        )
        connection.execute(
            insert(ScoreEntry).values(
                user_id=user,
                term_id=term,
                category_code="C1",
                regulation_version_id=version,
                source_type="self_reported",
                points=10,
            )
        )
        connection.execute(insert(TermTarget).values(user_id=user, term_id=term))
        connection.execute(
            insert(Evidence).values(
                participation_id=participation, owner_id=user, kind="note", text_or_url="x"
            )
        )
        connection.execute(
            insert(Evidence).values(
                participation_id=participation,
                owner_id=user,
                kind="file",
                storage_key=key,
                mime_type="application/pdf",
                size_bytes=3,
                sha256="0" * 64,
            )
        )
        connection.execute(
            insert(Notification).values(
                user_id=user,
                activity_id=shared,
                type="reminder_start",
                title_vi="Nhắc nhở",
                message_vi="Sắp diễn ra",
                dedupe_key=f"reminder_start:{user}:{shared}",
                due_at=NOW,
            )
        )
        connection.execute(insert(HiddenActivity).values(user_id=user, activity_id=shared))
        connection.execute(
            insert(VerificationTask).values(
                type="uncertain_fields",
                user_id=user,
                activity_id=activity,
                payload={},
                status="open",
                expires_at=NOW + timedelta(days=14),
            )
        )
        connection.execute(
            insert(ActivityFeedback).values(
                user_id=user, activity_id=shared, kind="wrong", field="title"
            )
        )
        connection.execute(
            insert(RawAnnouncement).values(
                input_type="text",
                submitted_by=user,
                raw_text="Thông báo công khai",
                reference_date=date(2026, 11, 20),
                fetch_status="not_applicable",
                status="done",
            )
        )
        connection.execute(
            insert(ActivityRevision).values(
                activity_id=activity,
                changes=[],
                value_source="user",
                is_significant=False,
                drl_relevant=False,
                reason="submitter_edit",
                changed_by=user,
            )
        )
        connection.execute(
            insert(LLMCallLog).values(
                purpose="timetable",
                model_id="m",
                input_hash="h",
                cache_hit=False,
                latency_ms=1,
                status="ok",
                user_id=user,
            )
        )
    return user


def user_exists(engine: Engine, user: UUID) -> bool:
    with engine.connect() as connection:
        return (
            connection.execute(
                text("SELECT count(*) FROM users WHERE id = :u"), {"u": user}
            ).scalar_one()
            == 1
        )


def count_for(engine: Engine, user: UUID) -> du.DeletionCounts:
    with session_factory_for(engine)() as db:
        return du.count_rows(db, user)


class Recorder:
    """Stands in for calendar.service: records calls, deletes nothing (the cascade does)."""

    def __init__(self) -> None:
        self.calls: list[UUID] = []

    def disconnect(self, db: object, user_id: UUID) -> None:
        self.calls.append(user_id)


@pytest.fixture
def world(pg_models_engine: Engine, seed, tmp_path: Path) -> SimpleNamespace:
    """Two populated accounts, one evidence directory, and a `run(*argv)` helper."""
    term, version = seed.term(), seed.regulation()
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    leaving = populate(pg_models_engine, seed, LEAVING, term, version, evidence_dir)
    staying = populate(pg_models_engine, seed, STAYING, term, version, evidence_dir)
    calendar = Recorder()
    factory = session_factory_for(pg_models_engine)

    def run(*argv: str, email: str = LEAVING, calendar_service: object = calendar) -> int:
        return du.main(
            [email, "--yes", "--evidence-dir", str(evidence_dir), *argv],
            environ={},
            session_factory=factory,
            calendar=calendar_service,
        )

    return SimpleNamespace(
        engine=pg_models_engine,
        leaving=leaving,
        staying=staying,
        evidence_dir=evidence_dir,
        calendar=calendar,
        run=run,
    )


# ------------------------------------------------------------------------------------- counting


def test_count_rows_binds_the_user_id_and_counts_every_table(world: SimpleNamespace) -> None:
    for user in (world.leaving, world.staying):
        counts = count_for(world.engine, user)
        assert dict(counts.removed) == EXPECTED_REMOVED
        assert dict(counts.delinked) == EXPECTED_DELINKED


def test_a_user_with_no_rows_counts_zero_everywhere(world: SimpleNamespace, seed) -> None:
    counts = count_for(world.engine, seed.user("empty@example.com"))
    assert set(counts.removed.values()) == {0}
    assert set(counts.delinked.values()) == {0}


def test_the_tables_of_the_script_exist_and_match_the_columns_of_the_schema(
    world: SimpleNamespace,
) -> None:
    """A renamed table or column would make `count_rows` raise here, not in the maintainer's run."""
    assert set(count_for(world.engine, world.leaving).removed) == {n for n, _ in du.OWNED_TABLES}


def test_evidence_keys_are_listed_for_the_owner_only(world: SimpleNamespace) -> None:
    with session_factory_for(world.engine)() as db:
        keys = du.list_evidence_keys(db, world.leaving)
    assert keys == [f"{world.leaving}/proof.pdf"]


# ------------------------------------------------------------------------------------- deletion


def test_the_account_is_deleted_with_its_data_and_its_files_and_nobody_else_is_touched(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run() == du.EXIT_OK
    out = capsys.readouterr()
    shown = out.out + out.err

    assert not user_exists(world.engine, world.leaving)
    assert user_exists(world.engine, world.staying)
    assert world.calendar.calls == [world.leaving]

    leaving_counts = count_for(world.engine, world.leaving)
    assert set(leaving_counts.removed.values()) == {0}
    assert set(leaving_counts.delinked.values()) == {0}
    staying_counts = count_for(world.engine, world.staying)
    assert dict(staying_counts.removed) == EXPECTED_REMOVED
    assert dict(staying_counts.delinked) == EXPECTED_DELINKED

    assert not (world.evidence_dir / str(world.leaving) / "proof.pdf").exists()
    assert (world.evidence_dir / str(world.staying) / "proof.pdf").exists()

    # public content stays, de-linked (docs/02 §6)
    with world.engine.connect() as connection:

        def scalar(sql: str) -> int:
            return connection.execute(text(sql)).scalar_one()

        assert scalar("SELECT count(*) FROM activities") == 4
        assert scalar("SELECT count(*) FROM raw_announcements") == 2
        assert scalar("SELECT count(*) FROM activity_revisions") == 2
        assert scalar("SELECT count(*) FROM llm_call_logs") == 2
        assert scalar("SELECT count(*) FROM raw_announcements WHERE submitted_by IS NULL") == 1
        assert scalar("SELECT count(*) FROM llm_call_logs WHERE user_id IS NULL") == 1
        # two shared activities were seeded without a creator; the leaving user's own one joins them
        assert (
            scalar(
                "SELECT count(*) FROM activities WHERE created_by IS NULL AND confirmed_by IS NULL"
            )
            == 3
        )
        assert scalar("SELECT count(*) FROM activities WHERE created_by IS NOT NULL") == 1

    # the report holds counts only
    assert "@" not in shown
    assert LEAVING not in shown and TOKEN_BYTES not in shown and "proof.pdf" not in shown
    assert "evidence: 2" in out.out
    assert "Tệp minh chứng: đã xóa 1, đã không còn trên đĩa 0." in out.out


def test_a_second_run_finds_nothing_and_changes_nothing(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run() == du.EXIT_OK
    capsys.readouterr()
    assert world.run() == du.EXIT_NOT_FOUND
    assert "Không tìm thấy tài khoản" in capsys.readouterr().err
    assert dict(count_for(world.engine, world.staying).removed) == EXPECTED_REMOVED
    assert world.calendar.calls == [world.leaving]  # not called again


def test_an_unknown_email_is_reported_and_nothing_is_changed(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run(email="nobody@example.com") == du.EXIT_NOT_FOUND
    captured = capsys.readouterr()
    assert "Không tìm thấy tài khoản" in captured.err
    assert "nobody@example.com" not in captured.out + captured.err
    assert user_exists(world.engine, world.leaving) and user_exists(world.engine, world.staying)
    assert world.calendar.calls == []


def test_the_email_is_matched_after_lowercasing_and_trimming(world: SimpleNamespace) -> None:
    assert world.run(email="  LEAVING@Example.COM ") == du.EXIT_OK
    assert not user_exists(world.engine, world.leaving)


def test_a_missing_disconnect_warns_and_the_cascade_still_removes_the_connection(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run(calendar_service=SimpleNamespace()) == du.EXIT_OK
    captured = capsys.readouterr()
    assert "chưa có hàm disconnect" in captured.err
    assert "token CHƯA được thu hồi" in captured.out
    assert not user_exists(world.engine, world.leaving)
    assert count_for(world.engine, world.staying).removed["calendar_connections"] == 1


def test_a_failing_disconnect_leaves_the_account_and_its_files_untouched(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(db: object, user_id: UUID) -> None:
        raise RuntimeError(f"google said {TOKEN_BYTES}")

    assert world.run(calendar_service=SimpleNamespace(disconnect=failing)) == du.EXIT_ERROR
    captured = capsys.readouterr()
    assert TOKEN_BYTES not in captured.out + captured.err
    assert user_exists(world.engine, world.leaving)
    assert (world.evidence_dir / str(world.leaving) / "proof.pdf").exists()
    assert dict(count_for(world.engine, world.leaving).removed) == EXPECTED_REMOVED


def test_an_evidence_key_that_leaves_the_directory_stops_before_the_delete(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    with world.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE evidence SET storage_key = '../outside.pdf' "
                "WHERE owner_id = :u AND kind = 'file'"
            ),
            {"u": world.leaving},
        )
    assert world.run() == du.EXIT_ERROR
    assert "Chưa xóa tài khoản" in capsys.readouterr().err
    assert user_exists(world.engine, world.leaving)
    assert dict(count_for(world.engine, world.leaving).removed) == EXPECTED_REMOVED


def test_a_file_that_is_already_gone_does_not_block_the_deletion(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    (world.evidence_dir / str(world.leaving) / "proof.pdf").unlink()
    assert world.run() == du.EXIT_OK
    assert "đã xóa 0, đã không còn trên đĩa 1" in capsys.readouterr().out
    assert not user_exists(world.engine, world.leaving)
