"""app/models/calendar.py: calendar_connections, calendar_busy_intervals (docs/02 §4.7, owner M7).

INV-13 (no calendar event titles or details in the database) is tested here twice: on the model
and on the real table, each against the exact column set.
"""

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.contracts.enums import CalendarStatus
from app.models import Base
from app.models.base import enum_values
from app.models.calendar import (
    CALENDAR_PROVIDERS,
    CalendarBusyInterval,
    CalendarConnection,
    CalendarEventLink,
)

PG = postgresql.dialect()
TZ = "TIMESTAMP WITH TIME ZONE"

# INV-13: these are ALL the columns. A title, description, attendee or location column would be
# a privacy regression (AGENTS.md rule 8), and this test makes adding one a deliberate decision.
CONNECTION_COLUMNS = {
    "user_id",
    "provider",
    "encrypted_refresh_token",
    "scopes",
    "calendar_ids",
    "status",
    "last_synced_at",
    "last_error",
    "connected_at",
    "updated_at",
    "event_sync_enabled",
    "app_calendar_id",
    "event_sync_error",
    "event_sync_pushed_at",
    "reminder_rules",
}
LINK_COLUMNS = {
    "id",
    "user_id",
    "activity_id",
    "session_key",
    "google_event_id",
    "body",
    "content_hash",
    "pushed_hash",
    "state",
    "restore",
    "attempts",
    "next_attempt_at",
    "last_error",
    "updated_at",
}
INTERVAL_COLUMNS = {"id", "user_id", "calendar_id", "start_at", "end_at", "imported_at"}

CONNECTION_CONSTRAINTS = {
    "pk_calendar_connections",
    "fk_calendar_connections_user_id_users",
    "ck_calendar_connections_provider_valid",
    "ck_calendar_connections_status_valid",
}
INTERVAL_CONSTRAINTS = {
    "pk_calendar_busy_intervals",
    "fk_calendar_busy_intervals_user_id_calendar_connections",
    "ck_calendar_busy_intervals_range_valid",
}


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _declared(model: type[Base]) -> set[str]:
    return {c.name for c in model.__table__.constraints}


def _check(model: type[Base], name: str) -> str:
    return next(c.sqltext.text for c in model.__table__.constraints if c.name == name)


# --- structure (no database) --------------------------------------------------------------


def test_columns() -> None:
    assert _columns(CalendarConnection) == {
        "user_id": ("UUID", False),
        "provider": ("TEXT", False),
        "encrypted_refresh_token": ("BYTEA", False),
        "scopes": ("TEXT[]", False),
        "calendar_ids": ("TEXT[]", False),
        "status": ("TEXT", False),
        "last_synced_at": (TZ, True),
        "last_error": ("TEXT", True),
        "connected_at": (TZ, False),
        "updated_at": (TZ, False),
        "event_sync_enabled": ("BOOLEAN", False),
        "app_calendar_id": ("VARCHAR(255)", True),
        "event_sync_error": ("VARCHAR(64)", True),
        "event_sync_pushed_at": (TZ, True),
        "reminder_rules": ("JSONB", True),
    }
    assert _columns(CalendarEventLink) == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "activity_id": ("UUID", False),
        "session_key": ("VARCHAR(36)", False),
        "google_event_id": ("VARCHAR(64)", False),
        "body": ("JSONB", True),
        "content_hash": ("VARCHAR(64)", True),
        "pushed_hash": ("VARCHAR(64)", True),
        "state": ("VARCHAR(16)", False),
        "restore": ("BOOLEAN", False),
        "attempts": ("INTEGER", False),
        "next_attempt_at": (TZ, True),
        "last_error": ("VARCHAR(32)", True),
        "updated_at": (TZ, False),
    }
    assert _columns(CalendarBusyInterval) == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "calendar_id": ("TEXT", False),
        "start_at": (TZ, False),
        "end_at": (TZ, False),
        "imported_at": (TZ, False),
    }


def test_inv13_the_models_have_no_event_detail_columns() -> None:
    assert set(CalendarConnection.__table__.c.keys()) == CONNECTION_COLUMNS
    assert set(CalendarBusyInterval.__table__.c.keys()) == INTERVAL_COLUMNS


def test_event_link_structure() -> None:
    assert set(CalendarEventLink.__table__.c.keys()) == LINK_COLUMNS
    assert CalendarEventLink.__tablename__ == "calendar_event_links"
    rules = {
        fk.parent.name: (fk.target_fullname, fk.ondelete)
        for fk in CalendarEventLink.__table__.foreign_keys
    }
    # activity_id has no foreign key (another module's table).
    assert rules == {"user_id": ("calendar_connections.user_id", "CASCADE")}
    assert "uq_calendar_event_link" in _declared(CalendarEventLink)
    assert {i.name for i in CalendarEventLink.__table__.indexes} == {
        "ix_calendar_event_links_user_id",
        "ix_calendar_event_links_activity_id",
        "ix_calendar_event_links_pending",
    }
    table = CalendarEventLink.__table__.c
    assert table.restore.default.arg is False and table.attempts.default.arg == 0


def test_declared_constraints_and_checks() -> None:
    assert _declared(CalendarConnection) == CONNECTION_CONSTRAINTS
    assert _declared(CalendarBusyInterval) == INTERVAL_CONSTRAINTS
    assert CALENDAR_PROVIDERS == ("google",)
    assert _check(CalendarConnection, "ck_calendar_connections_provider_valid") == (
        "provider IN ('google')"
    )
    found = re.findall(
        r"'(\w+)'", _check(CalendarConnection, "ck_calendar_connections_status_valid")
    )
    assert found == list(enum_values(CalendarStatus))
    assert _check(CalendarBusyInterval, "ck_calendar_busy_intervals_range_valid") == (
        "start_at < end_at"
    )


def test_foreign_keys_indexes_and_defaults() -> None:
    connection_rules = {
        fk.parent.name: (fk.target_fullname, fk.ondelete)
        for fk in CalendarConnection.__table__.foreign_keys
    }
    assert connection_rules == {"user_id": ("users.id", "CASCADE")}
    interval_rules = {
        fk.parent.name: (fk.target_fullname, fk.ondelete)
        for fk in CalendarBusyInterval.__table__.foreign_keys
    }
    # The intervals hang off the connection (not the user), so a disconnect removes them.
    assert interval_rules == {"user_id": ("calendar_connections.user_id", "CASCADE")}
    ddl = {
        i.name: str(CreateIndex(i).compile(dialect=PG))
        for i in CalendarBusyInterval.__table__.indexes
    }
    assert set(ddl) == {"ix_calendar_busy_intervals_user_id"}
    assert ddl["ix_calendar_busy_intervals_user_id"].endswith("(user_id)")
    table = CalendarConnection.__table__.c
    assert table.scopes.server_default.arg.text == "'{}'::text[]"
    assert table.calendar_ids.server_default.arg.text == "'{}'::text[]"


# --- database ------------------------------------------------------------------------------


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


def _db_columns(engine: Engine, table: str) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
                {"t": table},
            ).scalars()
        )


def _interval(user: object, **over: object) -> dict[str, object]:
    start = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
    values: dict[str, object] = {
        "user_id": user,
        "calendar_id": "primary",
        "start_at": start,
        "end_at": start + timedelta(hours=1),
    }
    return values | over


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "calendar_connections") == CONNECTION_CONSTRAINTS
    assert _db_names(pg_models_engine, "calendar_busy_intervals") == INTERVAL_CONSTRAINTS


def test_inv13_the_tables_have_exactly_the_documented_columns(pg_models_engine: Engine) -> None:
    assert _db_columns(pg_models_engine, "calendar_connections") == CONNECTION_COLUMNS
    assert _db_columns(pg_models_engine, "calendar_busy_intervals") == INTERVAL_COLUMNS


def test_connection_defaults_token_roundtrip_and_one_per_user(
    pg_models_engine: Engine, seed, violation
) -> None:
    user = seed.user()
    token = bytes(range(256))  # arbitrary ciphertext bytes, including 0x00
    seed.calendar_connection(user, encrypted_refresh_token=token)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(CalendarConnection)).one()
    assert bytes(row.encrypted_refresh_token) == token
    assert row.scopes == [] and row.calendar_ids == []
    assert row.last_synced_at is None and row.last_error is None
    assert row.connected_at.tzinfo is not None and row.updated_at.tzinfo is not None
    diag = violation(
        pg_models_engine,
        insert(CalendarConnection).values(
            user_id=user, provider="google", encrypted_refresh_token=b"x", status="active"
        ),
    )
    assert diag.constraint_name == "pk_calendar_connections"
    with pg_models_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE calendar_connections SET scopes = :s, calendar_ids = :c, "
                "last_error = 'auth_expired'"
            ),
            {
                "s": ["https://www.googleapis.com/auth/calendar.freebusy"],
                "c": ["primary", "abc@group.calendar.google.com"],
            },
        )
        row = connection.execute(select(CalendarConnection)).one()
    assert row.calendar_ids == ["primary", "abc@group.calendar.google.com"]
    assert row.last_error == "auth_expired" and len(row.scopes) == 1


def test_connection_enums_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    for status in enum_values(CalendarStatus):
        seed.calendar_connection(seed.user(), status=status)
    base = {
        "user_id": seed.user(),
        "provider": "google",
        "encrypted_refresh_token": b"x",
        "status": "active",
    }
    for column, value, name in (
        ("provider", "outlook", "ck_calendar_connections_provider_valid"),
        ("status", "gone", "ck_calendar_connections_status_valid"),
    ):
        diag = violation(
            pg_models_engine, insert(CalendarConnection).values(**(base | {column: value}))
        )
        assert diag.constraint_name == name
    for column in base:
        values = dict(base)
        del values[column]
        if column == "user_id":  # a primary-key column: the ORM insert would warn, so use SQL
            statement = text(
                "INSERT INTO calendar_connections (provider, encrypted_refresh_token, status) "
                "VALUES ('google', '\\x00', 'active')"
            )
        else:
            statement = insert(CalendarConnection).values(**values)
        assert violation(pg_models_engine, statement).column_name == column


def test_inv8_an_interval_must_start_before_it_ends(
    pg_models_engine: Engine, seed, violation
) -> None:
    user = seed.user()
    seed.calendar_connection(user)
    moment = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(CalendarBusyInterval).values(**_interval(user)))
        # touching intervals are fine (half-open, IO-34)
        connection.execute(
            insert(CalendarBusyInterval).values(
                **_interval(
                    user, start_at=moment + timedelta(hours=1), end_at=moment + timedelta(hours=2)
                )
            )
        )
    for bad in (
        _interval(user, end_at=moment),  # empty
        _interval(user, end_at=moment - timedelta(minutes=1)),  # reversed
    ):
        diag = violation(pg_models_engine, insert(CalendarBusyInterval).values(**bad))
        assert diag.constraint_name == "ck_calendar_busy_intervals_range_valid"


def test_an_interval_needs_a_connection_and_its_columns(
    pg_models_engine: Engine, seed, violation
) -> None:
    user_without_connection = seed.user()
    diag = violation(
        pg_models_engine, insert(CalendarBusyInterval).values(**_interval(user_without_connection))
    )
    assert diag.constraint_name == "fk_calendar_busy_intervals_user_id_calendar_connections"
    connected = seed.user()
    seed.calendar_connection(connected)
    base = _interval(connected)
    for column in ("user_id", "calendar_id", "start_at", "end_at"):
        values = dict(base)
        del values[column]
        assert (
            violation(pg_models_engine, insert(CalendarBusyInterval).values(**values)).column_name
            == column
        )
    with pg_models_engine.begin() as connection:
        connection.execute(insert(CalendarBusyInterval).values(**base))
        imported = connection.execute(select(CalendarBusyInterval.imported_at)).scalar_one()
    assert imported.tzinfo is not None


def test_disconnecting_deletes_the_intervals_and_deleting_the_user_deletes_both(
    pg_models_engine: Engine, seed
) -> None:
    first, second = seed.user(), seed.user()
    seed.calendar_connection(first)
    seed.calendar_connection(second)
    with pg_models_engine.begin() as connection:
        for user in (first, first, second):
            connection.execute(insert(CalendarBusyInterval).values(**_interval(user)))
        # disconnect = delete the connection row (AGENTS.md rule 8)
        connection.execute(
            text("DELETE FROM calendar_connections WHERE user_id = :u"), {"u": first}
        )
        owners = connection.execute(select(CalendarBusyInterval.user_id)).scalars().all()
        assert owners == [second]
        connection.execute(text("DELETE FROM users WHERE id = :u"), {"u": second})
        assert (
            connection.execute(text("SELECT count(*) FROM calendar_busy_intervals")).scalar_one()
            == 0
        )
        assert (
            connection.execute(text("SELECT count(*) FROM calendar_connections")).scalar_one() == 0
        )


def test_updated_at_is_refreshed_by_the_orm(pg_models_engine: Engine, seed) -> None:
    user = seed.user()
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    seed.calendar_connection(user, updated_at=long_ago)
    with Session(pg_models_engine) as session:
        connection = session.get(CalendarConnection, user)
        connection.status = "expired"
        session.commit()
        session.refresh(connection)
        assert connection.updated_at > long_ago + timedelta(days=365)
