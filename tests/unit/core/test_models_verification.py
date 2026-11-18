"""app/models/verification.py: verification_tasks, activity_feedback (docs/02 §4.2).

The first part checks the declared structure (no database); the second part runs on a throwaway
PostgreSQL database (conftest.py) and covers INV-12 and the feedback rules.
"""

import re
import uuid
from datetime import date

from sqlalchemy import Engine, UniqueConstraint, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from app.contracts.enums import (
    ActivityField,
    FeedbackKind,
    FeedbackStatus,
    TaskStatus,
    VerificationTaskType,
)
from app.models.base import enum_values
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.models.platform import User
from app.models.verification import ActivityFeedback, VerificationTask

PG = postgresql.dialect()
TASKS = VerificationTask.__table__
FEEDBACK = ActivityFeedback.__table__


def _names(table) -> set[str]:
    return {c.name for c in table.constraints}


def _check(table, name: str) -> str:
    return next(c.sqltext.text for c in table.constraints if c.name == name)


def _nullable(table) -> dict[str, bool]:
    return {c.name: c.nullable for c in table.columns}


def _fks(table) -> dict[str, tuple[str, str | None]]:
    return {fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in table.foreign_keys}


def test_verification_tasks_nullability() -> None:
    assert _nullable(TASKS) == {
        "id": False,
        "type": False,
        "user_id": False,
        "activity_id": False,
        "candidate_activity_id": True,
        "raw_announcement_id": True,
        "payload": False,
        "status": False,
        "answer": True,
        "answered_at": True,
        "expires_at": False,
        "created_at": False,
    }


def test_verification_tasks_foreign_keys() -> None:
    assert _fks(TASKS) == {
        "user_id": ("users.id", "CASCADE"),
        "activity_id": ("activities.id", "CASCADE"),
        "candidate_activity_id": ("activities.id", "CASCADE"),
        "raw_announcement_id": ("raw_announcements.id", "SET NULL"),
    }


def test_verification_tasks_constraint_names_and_enum_checks() -> None:
    assert _names(TASKS) == {
        "pk_verification_tasks",
        "fk_verification_tasks_user_id_users",
        "fk_verification_tasks_activity_id_activities",
        "fk_verification_tasks_candidate_activity_id_activities",
        "fk_verification_tasks_raw_announcement_id_raw_announcements",
        "ck_verification_tasks_type_valid",
        "ck_verification_tasks_status_valid",
    }
    type_values = re.findall(r"'(\w+)'", _check(TASKS, "ck_verification_tasks_type_valid"))
    assert type_values == list(enum_values(VerificationTaskType))
    status_values = re.findall(r"'(\w+)'", _check(TASKS, "ck_verification_tasks_status_valid"))
    assert status_values == list(enum_values(TaskStatus))


def test_verification_tasks_indexes_including_the_inv12_index() -> None:
    ddl = {i.name: str(CreateIndex(i).compile(dialect=PG)) for i in TASKS.indexes}
    assert set(ddl) == {
        "ix_verification_tasks_activity_id",
        "ix_verification_tasks_status",
        "ix_verification_tasks_user_id_status",
        "uq_verification_tasks_one_open",
    }
    assert ddl["ix_verification_tasks_user_id_status"].endswith("(user_id, status)")
    assert ddl["uq_verification_tasks_one_open"] == (
        "CREATE UNIQUE INDEX uq_verification_tasks_one_open ON verification_tasks "
        "(user_id, type, activity_id, coalesce(payload ->> 'report_field', '')) "
        "WHERE status = 'open'"
    )


def test_activity_feedback_nullability_and_foreign_keys() -> None:
    assert _nullable(FEEDBACK) == {
        "id": False,
        "user_id": False,
        "activity_id": False,
        "kind": False,
        "field": False,
        "suggested_value": True,
        "status": False,
        "created_at": False,
    }
    assert _fks(FEEDBACK) == {
        "user_id": ("users.id", "CASCADE"),
        "activity_id": ("activities.id", "CASCADE"),
    }
    assert FEEDBACK.c.status.server_default.arg.text == "'open'"


def test_activity_feedback_constraints() -> None:
    assert _names(FEEDBACK) == {
        "pk_activity_feedback",
        "fk_activity_feedback_user_id_users",
        "fk_activity_feedback_activity_id_activities",
        "uq_activity_feedback_user_id_activity_id_field_kind",
        "ck_activity_feedback_kind_valid",
        "ck_activity_feedback_field_valid",
        "ck_activity_feedback_status_valid",
        "ck_activity_feedback_suggested_value_max_300",
    }
    (unique,) = (c for c in FEEDBACK.constraints if isinstance(c, UniqueConstraint))
    assert [c.name for c in unique.columns] == ["user_id", "activity_id", "field", "kind"]
    kinds = re.findall(r"'(\w+)'", _check(FEEDBACK, "ck_activity_feedback_kind_valid"))
    assert kinds == list(enum_values(FeedbackKind))
    statuses = re.findall(r"'(\w+)'", _check(FEEDBACK, "ck_activity_feedback_status_valid"))
    assert statuses == list(enum_values(FeedbackStatus))
    fields = re.findall(r"'(\w+)'", _check(FEEDBACK, "ck_activity_feedback_field_valid"))
    assert fields == [*enum_values(ActivityField), "all"]
    assert _check(FEEDBACK, "ck_activity_feedback_suggested_value_max_300") == (
        "char_length(suggested_value) <= 300"
    )
    assert [i.name for i in FEEDBACK.indexes] == ["ix_activity_feedback_activity_id"]


# --- database ------------------------------------------------------------------------------


def _user(engine: Engine, email: str) -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(User).values(email=email, password_hash="h").returning(User.id)
        ).scalar_one()


def _activity(engine: Engine, title: str = "A") -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(Activity)
            .values(title=title, status="pending_confirmation", confidence_level="low")
            .returning(Activity.id)
        ).scalar_one()


def _raw(engine: Engine) -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(RawAnnouncement)
            .values(
                input_type="text",
                reference_date=date(2026, 11, 16),
                fetch_status="not_applicable",
                status="received",
            )
            .returning(RawAnnouncement.id)
        ).scalar_one()


def _task(user_id: object, activity_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "type": "uncertain_fields",
        "user_id": user_id,
        "activity_id": activity_id,
        "payload": {"report_field": None},
        "status": "open",
        "expires_at": text("now() + interval '14 days'"),
    }
    return values | over


def _report(user_id: object, activity_id: object, field: str, **over: object) -> dict[str, object]:
    return _task(
        user_id,
        activity_id,
        type="report_resolution",
        payload={"report_field": field},
        **over,
    )


def _db_names(engine: Engine, table: str) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = CAST(:t AS regclass) AND contype <> 'n'"
                ),
                {"t": table},
            ).scalars()
        )


def test_constraint_names_and_column_types_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "verification_tasks") == _names(TASKS)
    assert _db_names(pg_models_engine, "activity_feedback") == _names(FEEDBACK)
    with pg_models_engine.connect() as connection:
        types = dict(
            connection.execute(
                text(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'verification_tasks'"
                )
            ).all()
        )
    assert types["activity_id"] == types["candidate_activity_id"] == types["user_id"] == "uuid"
    assert types["payload"] == "jsonb" and types["expires_at"] == "timestamp with time zone"


def test_task_enum_checks_and_not_null(pg_models_engine: Engine, violation) -> None:
    user_id, activity_id = _user(pg_models_engine, "a@example.com"), _activity(pg_models_engine)
    for column in ("type", "status"):
        diag = violation(
            pg_models_engine,
            insert(VerificationTask).values(**_task(user_id, activity_id, **{column: "x"})),
        )
        assert diag.constraint_name == f"ck_verification_tasks_{column}_valid"
    for column in ("type", "user_id", "activity_id", "payload", "status", "expires_at"):
        values = _task(user_id, activity_id)
        del values[column]
        diag = violation(pg_models_engine, insert(VerificationTask).values(**values))
        assert diag.column_name == column
    with pg_models_engine.begin() as connection:
        for task_type in enum_values(VerificationTaskType):
            for status in enum_values(TaskStatus):
                if status != "open":
                    connection.execute(
                        insert(VerificationTask).values(
                            **_task(user_id, activity_id, type=task_type, status=status)
                        )
                    )


def test_inv12_one_open_task_per_user_type_activity(pg_models_engine: Engine, violation) -> None:
    alice, bob = _user(pg_models_engine, "a@example.com"), _user(pg_models_engine, "b@example.com")
    activity_id, other_activity = _activity(pg_models_engine), _activity(pg_models_engine, "B")
    unique = "uq_verification_tasks_one_open"
    with pg_models_engine.begin() as connection:
        connection.execute(insert(VerificationTask).values(**_task(alice, activity_id)))
    # the same (user, type, activity) while open is rejected
    assert (
        violation(
            pg_models_engine, insert(VerificationTask).values(**_task(alice, activity_id))
        ).constraint_name
        == unique
    )
    # ... but another type, user or activity is fine
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(VerificationTask).values(**_task(alice, activity_id, type="possible_duplicate"))
        )
        connection.execute(
            insert(VerificationTask).values(**_task(alice, activity_id, type="conflicting_update"))
        )
        connection.execute(insert(VerificationTask).values(**_task(bob, activity_id)))
        connection.execute(insert(VerificationTask).values(**_task(alice, other_activity)))
    # a second conflicting_update for the same user and activity is rejected (M9 must supersede)
    assert (
        violation(
            pg_models_engine,
            insert(VerificationTask).values(**_task(alice, activity_id, type="conflicting_update")),
        ).constraint_name
        == unique
    )


def test_inv12_answered_and_expired_tasks_do_not_block(pg_models_engine: Engine) -> None:
    user_id, activity_id = _user(pg_models_engine, "a@example.com"), _activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        for status in ("answered", "expired", "answered", "open"):
            connection.execute(
                insert(VerificationTask).values(**_task(user_id, activity_id, status=status))
            )
        count = connection.execute(text("SELECT count(*) FROM verification_tasks")).scalar_one()
    assert count == 4


def test_inv12_report_resolution_is_one_open_task_per_reported_field(
    pg_models_engine: Engine, violation
) -> None:
    user_id, activity_id = _user(pg_models_engine, "a@example.com"), _activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(VerificationTask).values(**_report(user_id, activity_id, "title"))
        )
        connection.execute(
            insert(VerificationTask).values(**_report(user_id, activity_id, "start"))
        )
        connection.execute(
            insert(VerificationTask).values(
                **_report(user_id, activity_id, "title", status="answered")
            )
        )
    diag = violation(
        pg_models_engine, insert(VerificationTask).values(**_report(user_id, activity_id, "title"))
    )
    assert diag.constraint_name == "uq_verification_tasks_one_open"


def test_foreign_key_actions_of_tasks(pg_models_engine: Engine, violation) -> None:
    user_id = _user(pg_models_engine, "a@example.com")
    activity_id, candidate_id = _activity(pg_models_engine), _activity(pg_models_engine, "B")
    raw_id = _raw(pg_models_engine)
    values = _task(
        user_id, activity_id, candidate_activity_id=candidate_id, raw_announcement_id=raw_id
    )
    with pg_models_engine.begin() as connection:
        connection.execute(insert(VerificationTask).values(**values))
        # deleting the raw announcement only clears the link
        connection.execute(text("DELETE FROM raw_announcements WHERE id = :i"), {"i": raw_id})
        row = connection.execute(select(VerificationTask)).one()
        assert row.raw_announcement_id is None
        # deleting the candidate activity deletes the task (docs/02: candidate FK CASCADE)
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": candidate_id})
        assert connection.execute(text("SELECT count(*) FROM verification_tasks")).scalar_one() == 0
    assert (
        violation(
            pg_models_engine, insert(VerificationTask).values(**_task(uuid.uuid4(), activity_id))
        ).constraint_name
        == "fk_verification_tasks_user_id_users"
    )
    assert (
        violation(
            pg_models_engine, insert(VerificationTask).values(**_task(user_id, uuid.uuid4()))
        ).constraint_name
        == "fk_verification_tasks_activity_id_activities"
    )


def test_deleting_the_user_or_the_activity_deletes_their_tasks(pg_models_engine: Engine) -> None:
    alice, bob = _user(pg_models_engine, "a@example.com"), _user(pg_models_engine, "b@example.com")
    first, second = _activity(pg_models_engine), _activity(pg_models_engine, "B")
    with pg_models_engine.begin() as connection:
        connection.execute(insert(VerificationTask).values(**_task(alice, first)))
        connection.execute(insert(VerificationTask).values(**_task(bob, first)))
        connection.execute(insert(VerificationTask).values(**_task(bob, second)))
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": alice})
        assert connection.execute(text("SELECT count(*) FROM verification_tasks")).scalar_one() == 2
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": first})
        assert connection.execute(text("SELECT count(*) FROM verification_tasks")).scalar_one() == 1


def _feedback(user_id: object, activity_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "user_id": user_id,
        "activity_id": activity_id,
        "kind": "wrong",
        "field": "start",
    }
    return values | over


def test_feedback_defaults_and_unique_report(pg_models_engine: Engine, violation) -> None:
    alice, bob = _user(pg_models_engine, "a@example.com"), _user(pg_models_engine, "b@example.com")
    activity_id = _activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(ActivityFeedback).values(**_feedback(alice, activity_id)))
        row = connection.execute(select(ActivityFeedback)).one()
        # same user and field with the other kind, or another user, or another field: allowed
        connection.execute(
            insert(ActivityFeedback).values(
                **_feedback(alice, activity_id, kind="correct", field="all")
            )
        )
        connection.execute(insert(ActivityFeedback).values(**_feedback(bob, activity_id)))
        connection.execute(
            insert(ActivityFeedback).values(**_feedback(alice, activity_id, field="end"))
        )
    assert row.status == "open" and row.suggested_value is None and row.created_at.tzinfo
    diag = violation(
        pg_models_engine, insert(ActivityFeedback).values(**_feedback(alice, activity_id))
    )
    assert diag.constraint_name == "uq_activity_feedback_user_id_activity_id_field_kind"


def test_feedback_field_accepts_every_activity_field_and_all_only(
    pg_models_engine: Engine, violation
) -> None:
    user_id, activity_id = _user(pg_models_engine, "a@example.com"), _activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        for field in (*enum_values(ActivityField), "all"):
            connection.execute(
                insert(ActivityFeedback).values(**_feedback(user_id, activity_id, field=field))
            )
    for column, bad in (("field", "bogus"), ("kind", "maybe"), ("status", "closed")):
        diag = violation(
            pg_models_engine,
            insert(ActivityFeedback).values(**_feedback(user_id, activity_id, **{column: bad})),
        )
        assert diag.constraint_name == f"ck_activity_feedback_{column}_valid"
    with pg_models_engine.begin() as connection:
        for field, status in zip(
            ("title", "end", "tags"), enum_values(FeedbackStatus), strict=True
        ):
            connection.execute(
                insert(ActivityFeedback).values(
                    **_feedback(
                        user_id, activity_id, kind="correct", field=f"{field}", status=status
                    )
                )
            )


def test_feedback_suggested_value_is_limited_to_300_characters(
    pg_models_engine: Engine, violation
) -> None:
    user_id, activity_id = _user(pg_models_engine, "a@example.com"), _activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(ActivityFeedback).values(
                **_feedback(user_id, activity_id, suggested_value="ế" * 300)
            )
        )
    diag = violation(
        pg_models_engine,
        insert(ActivityFeedback).values(
            **_feedback(user_id, activity_id, field="end", suggested_value="ế" * 301)
        ),
    )
    assert diag.constraint_name == "ck_activity_feedback_suggested_value_max_300"


def test_feedback_not_null_and_cascades(pg_models_engine: Engine, violation) -> None:
    alice = _user(pg_models_engine, "a@example.com")
    activity_id = _activity(pg_models_engine)
    for column in ("user_id", "activity_id", "kind", "field"):
        values = _feedback(alice, activity_id)
        del values[column]
        assert (
            violation(pg_models_engine, insert(ActivityFeedback).values(**values)).column_name
            == column
        )
    with pg_models_engine.begin() as connection:
        connection.execute(insert(ActivityFeedback).values(**_feedback(alice, activity_id)))
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": alice})
        assert connection.execute(text("SELECT count(*) FROM activity_feedback")).scalar_one() == 0
        bob = connection.execute(
            insert(User).values(email="b@example.com", password_hash="h").returning(User.id)
        ).scalar_one()
        connection.execute(insert(ActivityFeedback).values(**_feedback(bob, activity_id)))
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity_id})
        assert connection.execute(text("SELECT count(*) FROM activity_feedback")).scalar_one() == 0
