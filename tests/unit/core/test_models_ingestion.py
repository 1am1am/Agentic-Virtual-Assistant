"""app/models/ingestion.py: raw_announcements (docs/02 §4.2)."""

import re
import uuid
from datetime import date

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.contracts.enums import FetchStatus, InputType, RawStatus
from app.models.base import enum_values
from app.models.ingestion import RawAnnouncement
from app.models.platform import User

PG = postgresql.dialect()
TABLE = RawAnnouncement.__table__


def _raw(**over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "input_type": "text",
        "reference_date": date(2026, 11, 16),
        "fetch_status": "not_applicable",
        "status": "received",
    }
    return values | over


def test_columns() -> None:
    columns = {c.name: (c.type.compile(dialect=PG), c.nullable) for c in TABLE.columns}
    assert columns == {
        "id": ("UUID", False),
        "input_type": ("TEXT", False),
        "submitted_by": ("UUID", True),
        "url": ("TEXT", True),
        "raw_text": ("TEXT", True),
        "content_hash": ("TEXT", True),
        "reference_date": ("DATE", False),
        "extraction_prompt_version": ("TEXT", True),
        "fetch_status": ("TEXT", False),
        "fetch_error": ("TEXT", True),
        "status": ("TEXT", False),
        "outcome": ("JSONB", False),
        "source": ("TEXT", True),
        "source_post_id": ("TEXT", True),
        "source_page_id": ("TEXT", True),
        "claimed_at": ("TIMESTAMP WITH TIME ZONE", True),
        "attempts": ("INTEGER", False),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
    }


EXPECTED_CONSTRAINTS = {
    "pk_raw_announcements",
    "fk_raw_announcements_submitted_by_users",
    "ck_raw_announcements_input_type_valid",
    "ck_raw_announcements_fetch_status_valid",
    "ck_raw_announcements_status_valid",
    "ck_raw_announcements_source_valid",
    "ck_raw_announcements_source_post_id_with_source",
    "ck_raw_announcements_attempts_non_negative",
}
EXPECTED_INDEXES = {
    "ix_raw_announcements_content_hash",
    "ix_raw_announcements_url",
    "ix_raw_announcements_submitted_by_created_at",
    "uq_raw_announcements_source_post",
    "ix_raw_announcements_source_queue",
}


def test_declared_constraints_and_indexes() -> None:
    ddl = str(CreateTable(TABLE).compile(dialect=PG))
    assert set(re.findall(r"CONSTRAINT (\w+)", ddl)) == EXPECTED_CONSTRAINTS
    assert {index.name for index in TABLE.indexes} == EXPECTED_INDEXES


def test_enum_checks_come_from_the_enums() -> None:
    checks = {c.name: c.sqltext.text for c in TABLE.constraints if hasattr(c, "sqltext")}
    for column, enum in (
        ("input_type", InputType),
        ("fetch_status", FetchStatus),
        ("status", RawStatus),
    ):
        found = re.findall(r"'(\w+)'", checks[f"ck_raw_announcements_{column}_valid"])
        assert found == list(enum_values(enum))


def test_submitted_by_is_set_null() -> None:
    (fk,) = TABLE.foreign_key_constraints
    assert (fk.referred_table.name, fk.ondelete) == ("users", "SET NULL")


# --- database ------------------------------------------------------------------------------


def test_constraints_and_indexes_in_the_database(pg_models_engine: Engine) -> None:
    with pg_models_engine.connect() as connection:
        names = set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'raw_announcements'::regclass AND contype <> 'n'"
                )
            ).scalars()
        )
        indexes = dict(
            connection.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'raw_announcements' "
                    "AND (indexname LIKE 'ix\\_%' OR indexname LIKE 'uq\\_%')"
                )
            ).all()
        )
    assert names == EXPECTED_CONSTRAINTS
    assert set(indexes) == EXPECTED_INDEXES
    assert (
        "(submitted_by, created_at DESC)" in indexes["ix_raw_announcements_submitted_by_created_at"]
    )
    assert "(content_hash)" in indexes["ix_raw_announcements_content_hash"]
    assert "(url)" in indexes["ix_raw_announcements_url"]


def test_valid_rows_every_enum_value_and_defaults(pg_models_engine: Engine) -> None:
    with pg_models_engine.begin() as connection:
        for input_type in enum_values(InputType):
            connection.execute(insert(RawAnnouncement).values(**_raw(input_type=input_type)))
        for fetch_status in enum_values(FetchStatus):
            connection.execute(insert(RawAnnouncement).values(**_raw(fetch_status=fetch_status)))
        for status in enum_values(RawStatus):
            connection.execute(insert(RawAnnouncement).values(**_raw(status=status)))
        row = connection.execute(select(RawAnnouncement).limit(1)).one()
    assert row.outcome == []
    assert row.created_at.tzinfo is not None
    assert row.submitted_by is None and row.url is None and row.raw_text is None


def test_enum_checks_reject_unknown_values(pg_models_engine: Engine, violation) -> None:
    for column in ("input_type", "fetch_status", "status"):
        diag = violation(pg_models_engine, insert(RawAnnouncement).values(**_raw(**{column: "x"})))
        assert diag.constraint_name == f"ck_raw_announcements_{column}_valid"


def test_not_null_columns(pg_models_engine: Engine, violation) -> None:
    for column in ("input_type", "reference_date", "fetch_status", "status"):
        values = _raw()
        del values[column]
        diag = violation(pg_models_engine, insert(RawAnnouncement).values(**values))
        assert diag.column_name == column


def test_outcome_round_trips_a_list_of_objects(pg_models_engine: Engine) -> None:
    outcome = [
        {"kind": "created_published", "activity_id": str(uuid.uuid4()), "message_vi": "Đã đăng"}
    ]
    with pg_models_engine.begin() as connection:
        connection.execute(insert(RawAnnouncement).values(**_raw(outcome=outcome)))
        stored = connection.execute(select(RawAnnouncement.outcome)).scalar_one()
    assert stored == outcome


def test_deleting_the_submitter_keeps_the_raw_row(pg_models_engine: Engine, violation) -> None:
    with pg_models_engine.begin() as connection:
        user_id = connection.execute(
            insert(User).values(email="a@example.com", password_hash="h").returning(User.id)
        ).scalar_one()
        connection.execute(insert(RawAnnouncement).values(**_raw(submitted_by=user_id)))
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user_id})
        assert connection.execute(select(RawAnnouncement.submitted_by)).scalars().all() == [None]
    diag = violation(
        pg_models_engine, insert(RawAnnouncement).values(**_raw(submitted_by=uuid.uuid4()))
    )
    assert diag.constraint_name == "fk_raw_announcements_submitted_by_users"
