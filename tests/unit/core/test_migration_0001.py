"""alembic/versions/0001_initial.py against docs/02 and the models (T1.3, chunk G).

Every database test starts from an empty throwaway database (see conftest.py). The offline test
needs no database at all.
"""

import io
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, Engine, create_engine, insert, text

import app.contracts.enums as enums_module
from alembic import command
from app.models import Base
from app.models.drl_eval import (
    ACTIVITY_DRL_FILTER_VIEW_SQL,
    DrlAwardOption,
    DrlEvaluation,
    ScoreEntry,
)
from app.models.notifications import Notification
from app.models.tracker import Participation
from app.models.verification import ActivityFeedback, VerificationTask

ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "alembic" / "versions" / "0001_initial.py"
DOC_02 = ROOT / "docs" / "02_Database_Design.md"
TABLE_COUNT = 37


def _config(connection: Connection | None = None) -> Config:
    """A Config built in code. Without an .ini file, env.py does not call logging.fileConfig, so
    running a migration does not reset the logging of the other tests."""
    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def _upgrade(engine: Engine, revision: str = "head") -> None:
    with engine.begin() as connection:
        command.upgrade(_config(connection), revision)


def _downgrade(engine: Engine, revision: str = "base") -> None:
    with engine.begin() as connection:
        command.downgrade(_config(connection), revision)


@pytest.fixture
def pg_migrated_engine(pg_server: Engine) -> Iterator[Engine]:
    """A throwaway database after `alembic upgrade head`, separate from `pg_models_engine`.

    The schema comparison needs both: this one (built by the migration) and `pg_models_engine`
    (built by create_all from the models).
    """
    name = f"cq_t13_{uuid.uuid4().hex[:12]}"
    with pg_server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine: Engine | None = None
    try:
        engine = create_engine(
            pg_server.url.set(database=name), connect_args={"connect_timeout": 3}
        )
        _upgrade(engine)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        with pg_server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _tables(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                )
            ).scalars()
        )


def _doc_02_tables() -> set[str]:
    """The table names of docs/02 §4: lines that start with a bold snake_case name."""
    doc = DOC_02.read_text(encoding="utf-8")
    section = doc.split("## 4. Tables", 1)[1].split("## 5.", 1)[0]
    return set(re.findall(r"^\*\*([a-z0-9_]+)\*\*", section, flags=re.MULTILINE))


# --- the file itself ------------------------------------------------------------------------


def test_the_migration_does_not_import_the_application() -> None:
    """A migration must keep its meaning when models or enums change (decision: literal values)."""
    source = MIGRATION.read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+app\b", source, flags=re.MULTILINE)
    assert 'revision = "0001"' in source and "down_revision = None" in source


def test_the_view_sql_in_the_migration_equals_the_model_constant() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assert ACTIVITY_DRL_FILTER_VIEW_SQL in source


def test_offline_sql_mode_renders_every_table_and_the_view() -> None:
    """`alembic upgrade head --sql` needs no database."""
    config = _config()
    config.output_buffer = io.StringIO()
    command.upgrade(config, "head", sql=True)
    sql = config.output_buffer.getvalue()
    assert len(re.findall(r"^CREATE TABLE ", sql, flags=re.MULTILINE)) == TABLE_COUNT + 1
    assert "CREATE TABLE alembic_version" in sql
    assert "CREATE VIEW activity_drl_filter AS" in sql
    for extension in ("vector", "pgcrypto", "pg_trgm"):
        assert f"CREATE EXTENSION IF NOT EXISTS {extension}" in sql


# --- upgrade ---------------------------------------------------------------------------------


def test_upgrade_creates_exactly_the_tables_of_doc_02(pg_migrated_engine: Engine) -> None:
    created = _tables(pg_migrated_engine) - {"alembic_version"}
    documented = _doc_02_tables()
    assert len(documented) == TABLE_COUNT, "the parser of docs/02 §4 found a different count"
    assert created == documented
    assert created == set(Base.metadata.tables)


def test_upgrade_records_the_revision_and_creates_extensions_and_view(
    pg_migrated_engine: Engine,
) -> None:
    with pg_migrated_engine.connect() as connection:
        assert connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalars().all() == ["0010"]
        extensions = set(connection.execute(text("SELECT extname FROM pg_extension")).scalars())
        assert {"vector", "pgcrypto", "pg_trgm"} <= extensions
        assert (
            connection.execute(text("SELECT count(*) FROM activity_drl_filter")).scalar_one() == 0
        )


def test_account_security_upgrades_existing_admin_without_changing_credentials(
    pg_migrated_engine: Engine,
) -> None:
    engine = pg_migrated_engine
    _downgrade(engine, "0002")
    user_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, email, password_hash, display_name, role) "
                "VALUES (:uid, 'admin@example.test', 'legacy-hash', 'Admin demo', 'admin')"
            ),
            {"uid": user_id},
        )
    _upgrade(engine)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT email, password_hash, display_name, role, email_verified_at, "
                "password_changed_at FROM users WHERE id = :uid"
            ),
            {"uid": user_id},
        ).one()
        assert tuple(row) == (
            "admin@example.test",
            "legacy-hash",
            "Admin demo",
            "admin",
            None,
            None,
        )
        assert connection.scalar(text("SELECT count(*) FROM auth_sessions")) == 0

    _downgrade(engine, "0002")
    with engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT role FROM users WHERE id = :uid"), {"uid": user_id})
            == "admin"
        )


def test_upgrade_is_a_noop_when_run_twice(pg_migrated_engine: Engine) -> None:
    _upgrade(pg_migrated_engine)
    assert len(_tables(pg_migrated_engine)) == TABLE_COUNT + 1


# --- migration == models ---------------------------------------------------------------------


def _snapshot(engine: Engine) -> dict[str, set[tuple[Any, ...]]]:
    """Everything the schema consists of, as it is stored in the system catalogs."""
    queries = {
        "columns": """
            SELECT c.relname, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> 'alembic_version'
              AND a.attnum > 0 AND NOT a.attisdropped""",
        "constraints": """
            SELECT conrelid::regclass::text, conname, contype, pg_get_constraintdef(oid)
            FROM pg_constraint
            WHERE connamespace = 'public'::regnamespace AND contype <> 'n'
              AND conrelid::regclass::text <> 'alembic_version'""",
        "indexes": """
            SELECT tablename, indexname, indexdef FROM pg_indexes
            WHERE schemaname = 'public' AND tablename <> 'alembic_version'""",
        "view": "SELECT pg_get_viewdef('activity_drl_filter'::regclass, true)",
    }
    with engine.connect() as connection:
        return {
            name: {tuple(row) for row in connection.execute(text(sql)).all()}
            for name, sql in queries.items()
        }


def test_the_migrated_schema_equals_the_one_built_from_the_models(
    pg_migrated_engine: Engine, pg_models_engine: Engine
) -> None:
    """Columns (order, type, NULL, default), constraints, indexes and the view, one by one."""
    migrated = _snapshot(pg_migrated_engine)
    from_models = _snapshot(pg_models_engine)
    for kind in migrated:
        m_set = {(r[0], *r[2:]) for r in migrated[kind]} if kind == "columns" else migrated[kind]
        f_set = (
            {(r[0], *r[2:]) for r in from_models[kind]} if kind == "columns" else from_models[kind]
        )
        assert m_set - f_set == set(), f"only in the migration: {kind}"
        assert f_set - m_set == set(), f"only in the models: {kind}"
    # the snapshot is not empty: it holds every column and constraint the models declare
    tables = Base.metadata.tables.values()
    assert len(migrated["columns"]) == sum(len(t.columns) for t in tables)
    assert len(migrated["constraints"]) == sum(len(t.constraints) for t in tables)
    assert len(migrated["indexes"]) == sum(len(t.indexes) for t in tables) + sum(
        1 for t in tables if t.primary_key.columns
    ) + sum(1 for t in tables for c in t.constraints if c.__class__.__name__ == "UniqueConstraint")


def test_alembic_finds_no_difference_between_the_database_and_the_models(
    pg_migrated_engine: Engine,
) -> None:
    """The programmatic `alembic check`."""
    with pg_migrated_engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        assert compare_metadata(context, Base.metadata) == []


# --- enum CHECK literals ---------------------------------------------------------------------


def _enum_value_lists() -> list[tuple[str, ...]]:
    return [
        tuple(member.value for member in obj)
        for obj in vars(enums_module).values()
        if isinstance(obj, type)
        and issubclass(obj, enums_module.StrEnum)
        and obj is not enums_module.StrEnum
    ]


def test_every_enum_check_in_the_database_lists_exactly_the_current_enum_values(
    pg_migrated_engine: Engine,
) -> None:
    """The literals in 0001 were generated from the enums; this fails when an enum changes later
    (then the change needs its own migration, never an edit of 0001)."""
    with pg_migrated_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'c'")
        ).all()
    in_database = {
        name: tuple(re.findall(r"'([a-z0-9_/]+)'::text", definition)) for name, definition in rows
    }
    in_database = {
        name: values
        for name, values in in_database.items()
        if name.endswith("_valid") and values  # a value list, not e.g. `range_valid`
    }
    in_models = {
        str(c.name): tuple(re.findall(r"'([a-z0-9_/]+)'", c.sqltext.text))
        for t in Base.metadata.tables.values()
        for c in t.constraints
        if str(c.name).endswith("_valid") and " IN (" in c.sqltext.text
    }
    assert len(in_models) > 0
    assert in_database == in_models  # same constraints, same values, same order
    # Each list is exactly one enum, or an enum followed by literal extras, or a plain list.
    known = _enum_value_lists()
    plain = {
        "ck_calendar_connections_provider_valid": ("google",),
        "ck_discord_feed_entries_state_valid": ("queued", "posted", "needs_review", "unavailable"),
        "ck_discord_dm_jobs_kind_valid": ("test", "changes", "reminders"),
        "ck_discord_dm_jobs_state_valid": ("queued", "sent", "stopped"),
        "ck_raw_announcements_source_valid": ("facebook",),
        "ck_raw_media_mime_valid": ("image/jpeg", "image/png", "image/webp"),
    }
    for name, values in in_database.items():
        assert (
            values in known
            or plain.get(name) == values
            or any(values[: len(e)] == e and len(values) > len(e) for e in known)
        ), (name, values)


# --- downgrade -------------------------------------------------------------------------------


def test_downgrade_removes_everything_and_upgrade_works_again(pg_migrated_engine: Engine) -> None:
    _downgrade(pg_migrated_engine)
    with pg_migrated_engine.connect() as connection:
        assert _tables(pg_migrated_engine) <= {"alembic_version"}
        assert connection.execute(text("SELECT count(*) FROM alembic_version")).scalar_one() == 0
        views = connection.execute(
            text("SELECT count(*) FROM information_schema.views WHERE table_schema = 'public'")
        ).scalar_one()
        assert views == 0
        assert set(connection.execute(text("SELECT extname FROM pg_extension")).scalars()) == {
            "plpgsql"
        }
        leftovers = connection.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname NOT LIKE 'alembic_version%' "
                "AND c.relkind IN ('r', 'v', 'i', 'S')"
            )
        ).scalar_one()
        assert leftovers == 0  # no table, view, index or sequence left behind
    _upgrade(pg_migrated_engine)
    assert len(_tables(pg_migrated_engine)) == TABLE_COUNT + 1


# --- constraints on the MIGRATED schema (not on create_all) ------------------------------------


@pytest.fixture
def seeded(pg_migrated_engine: Engine, seed_factory: Callable[..., Any]) -> Any:
    return seed_factory(pg_migrated_engine)


def test_inv1_one_active_regulation_version(pg_migrated_engine, seeded, violation) -> None:
    seeded.regulation(status="active")
    seeded.regulation(status="draft")
    diag = violation(
        pg_migrated_engine,
        text(
            "INSERT INTO regulation_versions (id, code, name, is_test_fixture, term_scope, status) "
            "VALUES (:i, 'X', 'n', false, 'semester', 'active')"
        ),
        {"i": uuid.uuid4()},
    )
    assert diag.constraint_name == "uq_regulation_versions_one_active"


def test_inv2_one_current_evaluation_per_activity(pg_migrated_engine, seeded, violation) -> None:
    activity, version = seeded.activity(), seeded.regulation()
    seeded.evaluation(activity, version)
    seeded.evaluation(activity, version, is_current=False)
    diag = violation(
        pg_migrated_engine,
        insert(DrlEvaluation).values(
            activity_id=activity,
            regulation_version_id=version,
            evaluator_version="v",
            organizer_level="faculty",
            overall_basis="estimated",
            is_current=True,
        ),
    )
    assert diag.constraint_name == "uq_drl_evaluations_one_current"


def test_inv3_an_estimated_award_needs_a_rule(pg_migrated_engine, seeded, violation) -> None:
    evaluation = seeded.evaluation(seeded.activity(), seeded.regulation())
    option = {
        "evaluation_id": evaluation,
        "combination_group": 0,
        "confidence": "low",
        "explanation": "x",
    }
    with pg_migrated_engine.begin() as connection:
        connection.execute(insert(DrlAwardOption).values(**option, basis="unknown"))
    diag = violation(pg_migrated_engine, insert(DrlAwardOption).values(**option, basis="estimated"))
    assert diag.constraint_name == "ck_drl_award_options_estimated_requires_rule"


def test_inv4_one_participation_per_user_and_activity(
    pg_migrated_engine, seeded, violation
) -> None:
    user, activity, term = seeded.user(), seeded.activity(), seeded.term()
    seeded.participation(user, activity, term)
    diag = violation(
        pg_migrated_engine,
        insert(Participation).values(
            user_id=user, activity_id=activity, term_id=term, status="interested"
        ),
    )
    assert diag.constraint_name == "uq_participations_user_id_activity_id"


def test_inv5_scores_are_not_negative_and_ranges_are_ordered(
    pg_migrated_engine, seeded, violation
) -> None:
    base = {
        "user_id": seeded.user(),
        "term_id": seeded.term(),
        "category_code": "C1",
        "regulation_version_id": seeded.regulation(),
        "source_type": "self_reported",
    }
    diag = violation(pg_migrated_engine, insert(ScoreEntry).values(**base, points=-1))
    assert diag.constraint_name == "ck_score_entries_points_nonnegative"
    diag = violation(pg_migrated_engine, insert(ScoreEntry).values(**base, points=5, points_max=4))
    assert diag.constraint_name == "ck_score_entries_points_range"


def test_inv7_notification_dedupe_key_is_unique(pg_migrated_engine, seeded, violation) -> None:
    values = {
        "user_id": seeded.user(),
        "type": "reminder_start",
        "title_vi": "t",
        "message_vi": "m",
        "dedupe_key": "same",
        "due_at": text("now()"),
    }
    with pg_migrated_engine.begin() as connection:
        connection.execute(insert(Notification).values(**values))
    diag = violation(pg_migrated_engine, insert(Notification).values(**values))
    assert diag.constraint_name == "uq_notifications_dedupe_key"


def test_inv8_busy_ranges_are_valid(pg_migrated_engine, seeded, violation) -> None:
    user, term = seeded.user(), seeded.term()
    diag = violation(
        pg_migrated_engine,
        text(
            "INSERT INTO busy_slots (id, user_id, term_id, kind, weekday, start_time, end_time, "
            "source) VALUES (:i, :u, :t, 'weekly', 1, '09:00', '08:00', 'manual')"
        ),
        {"i": uuid.uuid4(), "u": user, "t": term},
    )
    assert diag.constraint_name == "ck_busy_slots_time_range"
    seeded.calendar_connection(user)
    diag = violation(
        pg_migrated_engine,
        text(
            "INSERT INTO calendar_busy_intervals (id, user_id, calendar_id, start_at, end_at) "
            "VALUES (:i, :u, 'primary', now(), now())"
        ),
        {"i": uuid.uuid4(), "u": user},
    )
    assert diag.constraint_name == "ck_calendar_busy_intervals_range_valid"


def test_inv12_one_open_task_and_one_report_per_user(pg_migrated_engine, seeded, violation) -> None:
    user, activity = seeded.user(), seeded.activity()
    task = {
        "type": "uncertain_fields",
        "user_id": user,
        "activity_id": activity,
        "payload": {"report_field": None},
        "status": "open",
        "expires_at": text("now() + interval '14 days'"),
    }
    with pg_migrated_engine.begin() as connection:
        connection.execute(insert(VerificationTask).values(**task))
    assert (
        violation(pg_migrated_engine, insert(VerificationTask).values(**task)).constraint_name
        == "uq_verification_tasks_one_open"
    )
    report = {"user_id": user, "activity_id": activity, "kind": "wrong", "field": "start"}
    with pg_migrated_engine.begin() as connection:
        connection.execute(insert(ActivityFeedback).values(**report))
    assert (
        violation(pg_migrated_engine, insert(ActivityFeedback).values(**report)).constraint_name
        == "uq_activity_feedback_user_id_activity_id_field_kind"
    )


def test_inv13_the_calendar_tables_have_no_event_detail_columns(pg_migrated_engine: Engine) -> None:
    with pg_migrated_engine.connect() as connection:
        columns = {
            table: set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE table_name = :t"
                    ),
                    {"t": table},
                ).scalars()
            )
            for table in ("calendar_connections", "calendar_busy_intervals")
        }
    assert columns["calendar_busy_intervals"] == {
        "id",
        "user_id",
        "calendar_id",
        "start_at",
        "end_at",
        "imported_at",
    }
    assert columns["calendar_connections"] == {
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
        # migration 0009 (Plan 6): event auto-sync state only, no event detail
        "app_calendar_id",
        "event_sync_enabled",
        "event_sync_error",
        "event_sync_pushed_at",
        # migration 0010 (Plan 7): the student's reminder rules, NULL = default
        "reminder_rules",
    }


def test_deleting_a_user_cascades_on_the_migrated_schema(pg_migrated_engine, seeded) -> None:
    """The ON DELETE rules of the migration, end to end (docs/02 §6)."""
    user, term, activity = seeded.user(), seeded.term(), seeded.activity()
    seeded.participation(user, activity, term)
    seeded.calendar_connection(user)
    with pg_migrated_engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = :u"), {"u": user})
        for table in ("participations", "calendar_connections"):
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM activities")).scalar_one() == 1
