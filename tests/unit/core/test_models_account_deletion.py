"""Account deletion across the whole schema (docs/02 §6, `scripts/delete_user.py`).

`DELETE FROM users` must remove everything a student owns, keep public content (de-linked), and
leave other students untouched. The tests cover the foreign keys of every module at once, which
no single model test can.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, insert, text

from app.models.calendar import CalendarBusyInterval
from app.models.drl_eval import ScoreEntry, TermTarget
from app.models.notifications import Notification
from app.models.platform import LLMCallLog
from app.models.profile import BusySlot, StudentProfile
from app.models.recommendation import HiddenActivity
from app.models.tracker import Evidence
from app.models.verification import ActivityFeedback, VerificationTask

# Tables that hold rows of one user and that doc 02 §6 says are deleted with the account.
OWNED_TABLES = (
    "student_profiles",
    "busy_slots",
    "calendar_connections",
    "calendar_busy_intervals",
    "score_entries",
    "term_targets",
    "participations",
    "evidence",
    "notifications",
    "hidden_activities",
    "verification_tasks",
    "activity_feedback",
)


def _populate(engine: Engine, seed, user: object, term: object, version: object) -> object:
    """Give `user` one row in every owned table; return the id of an activity they created."""
    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    activity = seed.activity(created_by=user, confirmed_by=user)
    shared = seed.activity()
    participation = seed.participation(user, shared, term)
    seed.calendar_connection(user)
    with engine.begin() as connection:
        connection.execute(insert(StudentProfile).values(user_id=user))
        connection.execute(
            insert(BusySlot).values(
                user_id=user,
                term_id=term,
                kind="one_off",
                start_at=now,
                end_at=now + timedelta(hours=1),
                source="manual",
            )
        )
        connection.execute(
            insert(CalendarBusyInterval).values(
                user_id=user, calendar_id="primary", start_at=now, end_at=now + timedelta(hours=1)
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
            insert(Notification).values(
                user_id=user,
                activity_id=shared,
                type="reminder_start",
                title_vi="Nhắc nhở",
                message_vi="Sắp diễn ra",
                dedupe_key=f"reminder_start:{user}:{shared}",
                due_at=now,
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
                expires_at=now + timedelta(days=14),
            )
        )
        connection.execute(
            insert(ActivityFeedback).values(
                user_id=user, activity_id=shared, kind="wrong", field="title"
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
    return activity


def _counts(engine: Engine, user: object | None = None) -> dict[str, int]:
    with engine.connect() as connection:
        result = {}
        for table in OWNED_TABLES:
            owner = "owner_id" if table == "evidence" else "user_id"
            sql = f"SELECT count(*) FROM {table}"
            if user is not None:
                sql += f" WHERE {owner} = :u"
            result[table] = connection.execute(text(sql), {"u": user}).scalar_one()
        return result


def test_deleting_a_user_removes_everything_they_own_and_nothing_else(
    pg_models_engine: Engine, seed
) -> None:
    leaving, staying = seed.user(), seed.user()
    term, version = seed.term(), seed.regulation()
    created = _populate(pg_models_engine, seed, leaving, term, version)
    _populate(pg_models_engine, seed, staying, term, version)
    assert _counts(pg_models_engine, leaving) == {table: 1 for table in OWNED_TABLES}
    assert _counts(pg_models_engine, staying) == {table: 1 for table in OWNED_TABLES}

    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = :u"), {"u": leaving})

    assert _counts(pg_models_engine, leaving) == {table: 0 for table in OWNED_TABLES}
    assert _counts(pg_models_engine) == {table: 1 for table in OWNED_TABLES}  # the other user's
    with pg_models_engine.connect() as connection:
        # public content stays, de-linked (docs/02 §6)
        row = connection.execute(
            text("SELECT created_by, confirmed_by FROM activities WHERE id = :a"), {"a": created}
        ).one()
        assert row == (None, None)
        # the usage log keeps its row without the link (SET NULL)
        log_users = connection.execute(text("SELECT user_id FROM llm_call_logs")).scalars().all()
        assert sorted(map(str, log_users)) == sorted([str(staying), "None"])
        assert connection.execute(text("SELECT count(*) FROM activities")).scalar_one() == 4
