"""Whole-schema guards on Base.metadata (final form; no database needed).

Chunks B-E allowed foreign keys to tables of later chunks. With chunk F every table of docs/02 is
defined, so the allowance is gone: a mistyped foreign-key target now fails here.
"""

from sqlalchemy.dialects import postgresql

from app.models import Base

# docs/02 §2 (table ownership), P1, Discord and Plan 4B tables included: 36 tables. The view activity_drl_filter is not
# a table and is not in Base.metadata.
EXPECTED_TABLES = {
    # M1
    "users",
    "auth_sessions",
    "auth_challenges",
    "auth_rate_limits",
    "llm_call_logs",
    "llm_cache",
    # M9
    "raw_announcements",
    "raw_media",
    "verification_tasks",
    "activity_feedback",
    # M2
    "extraction_runs",
    # M6
    "activities",
    "activity_sessions",
    "activity_source_links",
    "activity_revisions",
    # M4
    "regulation_versions",
    "drl_categories",
    "drl_rules",
    "regulation_passages",
    "notifications",
    # M5
    "drl_evaluations",
    "drl_award_options",
    "score_entries",
    "term_targets",
    # M7
    "hidden_activities",
    "calendar_connections",
    "calendar_busy_intervals",
    "calendar_event_links",  # Plan 6 (migration 0009)
    # M8
    "terms",
    "student_profiles",
    "busy_slots",
    "participations",
    "evidence",
    # Discord MVP
    "discord_feed_entries",
    "discord_oauth_requests",
    "discord_links",
    "discord_dm_jobs",
}

POSTGRES_NAME_LIMIT = 63


def test_the_table_set_is_exactly_the_one_of_docs_02() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert len(EXPECTED_TABLES) == 37


def test_every_foreign_key_points_to_a_defined_table_and_column() -> None:
    tables = Base.metadata.tables
    for table in tables.values():
        for fk in table.foreign_keys:
            target_table, target_column = fk.target_fullname.split(".")
            assert target_table in tables, f"{table.name}: {fk.target_fullname}"
            assert target_column in tables[target_table].c, f"{table.name}: {fk.target_fullname}"


def test_every_foreign_key_states_its_delete_rule() -> None:
    """docs/02 §1 'Deletion': no foreign key may rely on the silent NO ACTION default."""
    missing = [
        f"{table.name}.{fk.parent.name}"
        for table in Base.metadata.tables.values()
        for fk in table.foreign_keys
        if fk.ondelete is None
    ]
    assert missing == []


def test_every_table_has_a_primary_key_and_every_constraint_is_named() -> None:
    for table in Base.metadata.tables.values():
        assert table.primary_key.columns, table.name
        for constraint in table.constraints:
            assert constraint.name, f"{table.name}: unnamed {type(constraint).__name__}"


def test_no_constraint_or_index_name_exceeds_the_postgres_limit() -> None:
    """Names as they appear in the DDL.

    SQLAlchemy shortens a convention-generated name over 63 characters with a hash suffix (for
    example `fk_activity_revisions_source_raw_announcement_id_raw_an_33d6`); the result is
    deterministic. Postgres would otherwise cut the name silently and two long names could
    collide, so uniqueness is checked after the shortening.
    """
    preparer = postgresql.dialect().identifier_preparer
    names = [
        *(
            preparer.format_constraint(constraint).strip('"')
            for table in Base.metadata.tables.values()
            for constraint in table.constraints
        ),
        *(
            preparer.format_index(index).strip('"')
            for table in Base.metadata.tables.values()
            for index in table.indexes
        ),
    ]
    assert len(names) == len(set(names)), "constraint and index names must be unique"
    assert [n for n in names if len(n) > POSTGRES_NAME_LIMIT] == []
