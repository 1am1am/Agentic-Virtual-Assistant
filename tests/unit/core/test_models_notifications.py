"""app/models/notifications.py: notifications (docs/02 §4.5), INV-7."""

import re

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.contracts.enums import NotificationType
from app.models.base import enum_values
from app.models.notifications import Notification

PG = postgresql.dialect()
TABLE = Notification.__table__
TZ = "TIMESTAMP WITH TIME ZONE"
CONSTRAINTS = {
    "pk_notifications",
    "fk_notifications_user_id_users",
    "fk_notifications_activity_id_activities",
    "uq_notifications_dedupe_key",
    "ck_notifications_type_valid",
}


def _notification(user_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "user_id": user_id,
        "type": "reminder_start",
        "title_vi": "Sắp diễn ra",
        "message_vi": "Hoạt động bắt đầu lúc 8:00",
        "dedupe_key": "k1",
        "due_at": text("now()"),
    }
    return values | over


def test_columns_and_constraints() -> None:
    columns = {c.name: (c.type.compile(dialect=PG), c.nullable) for c in TABLE.columns}
    assert columns == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "activity_id": ("UUID", True),
        "type": ("TEXT", False),
        "title_vi": ("TEXT", False),
        "message_vi": ("TEXT", False),
        "payload": ("JSONB", False),
        "dedupe_key": ("TEXT", False),
        "due_at": (TZ, False),
        "delivered_at": (TZ, True),
        "read_at": (TZ, True),
        "cancelled": ("BOOLEAN", False),
        "email_attempts": ("INTEGER", False),
        "email_next_at": (TZ, True),
        "email_sent_at": (TZ, True),
        "email_done_at": (TZ, True),
        "created_at": (TZ, False),
    }
    ddl = str(CreateTable(TABLE).compile(dialect=PG))
    assert set(re.findall(r"CONSTRAINT (\w+)", ddl)) == CONSTRAINTS
    check = next(
        c.sqltext.text for c in TABLE.constraints if c.name == "ck_notifications_type_valid"
    )
    assert re.findall(r"'(\w+)'", check) == list(enum_values(NotificationType))
    assert {i.name for i in TABLE.indexes} == {
        "ix_notifications_due_pending",
        "ix_notifications_user_id_delivered_at",
        "ix_notifications_email_pending",
    }


def test_database_names_indexes_and_defaults(pg_models_engine: Engine, seed) -> None:
    user_id = seed.user()
    with pg_models_engine.begin() as connection:
        connection.execute(insert(Notification).values(**_notification(user_id)))
        names = set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'notifications'::regclass AND contype <> 'n'"
                )
            ).scalars()
        )
        indexes = dict(
            connection.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'notifications'")
            ).all()
        )
        row = connection.execute(select(Notification)).one()
    assert names == CONSTRAINTS
    assert "(user_id, delivered_at DESC)" in indexes["ix_notifications_user_id_delivered_at"]
    pending = indexes["ix_notifications_due_pending"]
    assert (
        "(due_at)" in pending and "delivered_at IS NULL" in pending and "NOT cancelled" in pending
    )
    assert row.cancelled is False and row.payload == {} and row.activity_id is None
    assert row.delivered_at is None and row.read_at is None and row.created_at.tzinfo
    assert row.email_attempts == 0
    assert row.email_next_at is None and row.email_sent_at is None and row.email_done_at is None
    email_index = indexes["ix_notifications_email_pending"]
    assert "(delivered_at)" in email_index and "email_done_at IS NULL" in email_index
    assert "activity_changed" in email_index


def test_inv7_dedupe_key_is_unique(pg_models_engine: Engine, seed, violation) -> None:
    user_id, other = seed.user(), seed.user()
    with pg_models_engine.begin() as connection:
        connection.execute(insert(Notification).values(**_notification(user_id)))
    diag = violation(pg_models_engine, insert(Notification).values(**_notification(other)))
    assert diag.constraint_name == "uq_notifications_dedupe_key"
    with pg_models_engine.begin() as connection:
        connection.execute(insert(Notification).values(**_notification(user_id, dedupe_key="k2")))


def test_type_check_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    user_id = seed.user()
    with pg_models_engine.begin() as connection:
        for number, value in enumerate(enum_values(NotificationType)):
            connection.execute(
                insert(Notification).values(
                    **_notification(user_id, type=value, dedupe_key=f"t{number}")
                )
            )
    diag = violation(
        pg_models_engine, insert(Notification).values(**_notification(user_id, type="x"))
    )
    assert diag.constraint_name == "ck_notifications_type_valid"
    for column in ("user_id", "type", "title_vi", "message_vi", "dedupe_key", "due_at"):
        values = _notification(user_id)
        del values[column]
        assert (
            violation(pg_models_engine, insert(Notification).values(**values)).column_name == column
        )


def test_cascades_and_the_partial_index_is_usable(pg_models_engine: Engine, seed) -> None:
    user_id, activity_id = seed.user(), seed.activity()
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(Notification).values(**_notification(user_id, activity_id=activity_id))
        )
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            connection.execute(
                text(
                    "EXPLAIN SELECT id FROM notifications WHERE delivered_at IS NULL "
                    "AND NOT cancelled AND due_at < now() + interval '1 day'"
                )
            ).scalars()
        )
        assert "ix_notifications_due_pending" in plan, plan
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity_id})
        assert connection.execute(text("SELECT count(*) FROM notifications")).scalar_one() == 0
        connection.execute(insert(Notification).values(**_notification(user_id, dedupe_key="k9")))
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user_id})
        assert connection.execute(text("SELECT count(*) FROM notifications")).scalar_one() == 0
