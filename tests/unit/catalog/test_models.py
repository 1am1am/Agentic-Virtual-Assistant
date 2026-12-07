"""Unit tests for M6-owned SQLAlchemy typed ORM mappings (M6-009).

Tests PostgreSQL DDL compilation, native types (UUID, timestamptz, JSONB, ARRAY, pgvector),
all indexes (including GIN, HNSW cosine, trigram), exact column sets, nullability,
foreign keys with cascade/set-null actions, contract enum check constraints,
FIELD_COLUMNS linkage, lazy UTC clock validation, mutable default freshness,
and thread-safe idempotent registration per DeclarativeBase.
"""

from __future__ import annotations

import uuid as uuid_pkg
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import (
    Column,
    Table,
    UniqueConstraint,
    insert,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import DeclarativeBase, configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from app.contracts.activity import FIELD_COLUMNS
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from tests.unit.catalog.legacy_models import _catalog_models_for, _CatalogModelsBundle

FIXED_NOW_UTC = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)


def _make_clock(dt: datetime = FIXED_NOW_UTC) -> Any:
    """Helper returning a mock clock returning dt."""
    mock = Mock(return_value=dt)
    return mock


@pytest.fixture
def fresh_base_with_standins() -> type[DeclarativeBase]:
    """Create an isolated DeclarativeBase with external test stand-in tables for FK resolution.

    Does not create database tables or interact with PostgreSQL.
    """

    class TestBase(DeclarativeBase):
        pass

    # External parent metadata stand-ins matching documented UUID PKs (for FK compile resolution only)
    Table(
        "users",
        TestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )
    Table(
        "raw_announcements",
        TestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )

    return TestBase


# --- Factory & Registration Tests -------------------------------------------------------------


def test_factory_arg_validation() -> None:
    """Factory validates that base is a DeclarativeBase subclass and now_fn is callable."""
    clock = _make_clock()

    class NotABase:
        pass

    with pytest.raises(TypeError, match="subclass of DeclarativeBase"):
        _catalog_models_for(NotABase, now_fn=clock)  # type: ignore[arg-type]

    class ValidBase(DeclarativeBase):
        pass

    with pytest.raises(TypeError, match="now_fn must be callable"):
        _catalog_models_for(ValidBase, now_fn="not_callable")  # type: ignore[arg-type]


def test_factory_does_not_invoke_clock_at_declaration(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Factory must not call clock or create engine/DB/schema at declaration time."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    assert isinstance(bundle, _CatalogModelsBundle)
    assert clock.call_count == 0


def test_factory_idempotent_per_base_and_clock(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Calling factory multiple times with same Base and clock returns identical bundle."""
    clock = _make_clock()
    bundle1 = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    bundle2 = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    assert bundle1 is bundle2
    assert bundle1.Activity is bundle2.Activity
    assert bundle1.ActivitySession is bundle2.ActivitySession


def test_factory_different_clock_for_same_base_fails(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Attempting to rebind an already mapped Base with a different clock callback fails explicitly."""
    clock1 = _make_clock()
    clock2 = _make_clock()

    _catalog_models_for(fresh_base_with_standins, now_fn=clock1)
    with pytest.raises(ValueError, match="already bound to a different clock callback"):
        _catalog_models_for(fresh_base_with_standins, now_fn=clock2)


def test_factory_different_bases_are_independent() -> None:
    """Different DeclarativeBase classes map independently."""
    clock = _make_clock()

    class BaseA(DeclarativeBase):
        pass

    class BaseB(DeclarativeBase):
        pass

    bundle_a = _catalog_models_for(BaseA, now_fn=clock)
    bundle_b = _catalog_models_for(BaseB, now_fn=clock)

    assert bundle_a.Activity is not bundle_b.Activity
    assert bundle_a.ActivitySession is not bundle_b.ActivitySession


def test_factory_thread_safety(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Multi-threaded concurrent access to factory for same Base is thread-safe and returns same bundle."""
    clock = _make_clock()

    def _worker() -> _CatalogModelsBundle:
        return _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(_worker) for _ in range(16)]
        results = [f.result() for f in futures]

    first = results[0]
    for r in results[1:]:
        assert r is first


# --- Timestamp & Default Freshness Tests ------------------------------------------------------


def _eval_default(col: Any) -> Any:
    """Safely invoke ColumnDefault without masking underlying exceptions."""
    default_obj = col.default
    if default_obj is None:
        return None
    fn = getattr(default_obj, "_fn", None)
    if fn is not None:
        return fn()
    arg = getattr(default_obj, "arg", None)
    if arg is not None:
        return arg(None)
    return None


def test_timestamp_default_lazy_evaluation_and_utc_validation(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Timestamp default is evaluated on flush/invocation and enforces timezone-aware UTC datetime."""
    clock = _make_clock(FIXED_NOW_UTC)
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    # Invoke the ColumnDefault callable on created_at:
    res = _eval_default(bundle.Activity.__table__.c.created_at)
    assert res == FIXED_NOW_UTC
    assert clock.call_count == 1

    # Non-UTC timezone-aware datetime:
    vn_clock = _make_clock(datetime(2026, 11, 20, 17, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")))

    class BaseVN(DeclarativeBase):
        pass

    bundle_vn = _catalog_models_for(BaseVN, now_fn=vn_clock)
    with pytest.raises(ValueError, match="timezone-aware UTC datetime"):
        _eval_default(bundle_vn.Activity.__table__.c.created_at)

    # Naive datetime:
    naive_clock = _make_clock(datetime(2026, 11, 20, 10, 0))

    class BaseNaive(DeclarativeBase):
        pass

    bundle_naive = _catalog_models_for(BaseNaive, now_fn=naive_clock)
    with pytest.raises(ValueError, match="timezone-aware UTC datetime"):
        _eval_default(bundle_naive.Activity.__table__.c.created_at)

    # Non-datetime:
    int_clock = _make_clock(123456789)

    class BaseInt(DeclarativeBase):
        pass

    bundle_int = _catalog_models_for(BaseInt, now_fn=int_clock)
    with pytest.raises(TypeError, match="now_fn must return datetime"):
        _eval_default(bundle_int.Activity.__table__.c.created_at)


def test_mutable_defaults_freshness(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Array and JSONB column defaults return fresh, independent list/dict instances on each evaluation."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    t = bundle.Activity.__table__

    # Fresh list defaults:
    for col_name in (
        "roles_offered",
        "tags",
        "explicit_drl",
        "missing_fields",
        "warnings",
        "uncertain_fields",
    ):
        col = t.c[col_name]
        d1 = _eval_default(col)
        d2 = _eval_default(col)
        assert isinstance(d1, list)
        assert isinstance(d2, list)
        assert d1 is not d2

    # Fresh dict defaults:
    for col_name in ("eligibility", "field_evidence", "field_sources"):
        col = t.c[col_name]
        d1 = _eval_default(col)
        d2 = _eval_default(col)
        assert isinstance(d1, dict)
        assert isinstance(d2, dict)
        assert d1 is not d2

    # Revisions changes list default:
    rev_t = bundle.ActivityRevision.__table__
    r1 = _eval_default(rev_t.c.changes)
    r2 = _eval_default(rev_t.c.changes)
    assert isinstance(r1, list)
    assert r1 is not r2


def test_uuid_pk_defaults_lazy_and_distinct(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """All 4 catalog tables have lazy uuid4 defaults on primary key id; distinct UUIDs generated and zero SAWarnings."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    dialect = postgresql.dialect()

    models = (
        bundle.Activity,
        bundle.ActivitySession,
        bundle.ActivitySourceLink,
        bundle.ActivityRevision,
    )

    for model in models:
        t = model.__table__
        id_col = t.c.id
        assert id_col.primary_key is True
        assert id_col.default is not None
        assert id_col.default.is_callable is True

        # Default unwraps to uuid_pkg.uuid4 callable
        fn = getattr(id_col.default, "_fn", None)
        assert fn is uuid_pkg.uuid4

        # Evaluates to distinct UUID instances
        u1 = _eval_default(id_col)
        u2 = _eval_default(id_col)
        assert isinstance(u1, uuid_pkg.UUID)
        assert isinstance(u2, uuid_pkg.UUID)
        assert u1 != u2

        # Compiling insert without explicit id emits zero SAWarnings and binds id parameter
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")
            stmt = insert(t)
            compiled = stmt.compile(dialect=dialect)
            sa_warnings = [w for w in recorded if issubclass(w.category, SAWarning)]
            assert len(sa_warnings) == 0, (
                f"Compiling insert for {t.name} emitted SAWarning: {sa_warnings}"
            )
            sql = str(compiled)
            assert "id" in sql
            assert "id" in compiled.params


# --- DDL Compilation Tests (All 4 Tables & Indexes) -------------------------------------------


def test_compile_pg_ddl_all_four_tables(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Compile CreateTable for all 4 catalog tables using postgresql dialect and assert native types."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    dialect = postgresql.dialect()

    for model in (
        bundle.Activity,
        bundle.ActivitySession,
        bundle.ActivitySourceLink,
        bundle.ActivityRevision,
    ):
        ddl = str(CreateTable(model.__table__).compile(dialect=dialect))
        assert f"CREATE TABLE {model.__table__.name}" in ddl

    # Specific native types verification in activities DDL:
    act_ddl = str(CreateTable(bundle.Activity.__table__).compile(dialect=dialect))
    assert "UUID NOT NULL" in act_ddl
    assert "TIMESTAMP WITH TIME ZONE" in act_ddl
    assert "JSONB" in act_ddl
    assert "TEXT[]" in act_ddl
    assert "VECTOR(768)" in act_ddl


def test_compile_pg_ddl_all_indexes(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Compile CreateIndex for all indexes across catalog tables and verify methods/operators."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    dialect = postgresql.dialect()

    act_t = bundle.Activity.__table__
    index_sql_map: dict[str, str] = {}
    for idx in act_t.indexes:
        index_sql_map[idx.name] = str(CreateIndex(idx).compile(dialect=dialect))

    # (status, start_at) index
    assert "ix_activities_status_start_at" in index_sql_map
    assert "(status, start_at)" in index_sql_map["ix_activities_status_start_at"]

    # (created_by, status) index
    assert "ix_activities_created_by_status" in index_sql_map
    assert "(created_by, status)" in index_sql_map["ix_activities_created_by_status"]

    # (canonical_url) index
    assert "ix_activities_canonical_url" in index_sql_map
    assert "(canonical_url)" in index_sql_map["ix_activities_canonical_url"]

    # GIN tags index
    assert "ix_activities_tags" in index_sql_map
    assert "USING gin (tags)" in index_sql_map["ix_activities_tags"]

    # HNSW cosine index on embedding
    assert "ix_activities_embedding_hnsw" in index_sql_map
    assert (
        "USING hnsw (embedding vector_cosine_ops)" in index_sql_map["ix_activities_embedding_hnsw"]
    )

    # Trigram index on title
    assert "ix_activities_title_trgm" in index_sql_map
    assert "USING gin (title gin_trgm_ops)" in index_sql_map["ix_activities_title_trgm"]

    # Session activity_id index
    sess_t = bundle.ActivitySession.__table__
    sess_indexes = [str(CreateIndex(i).compile(dialect=dialect)) for i in sess_t.indexes]
    assert any("ix_activity_sessions_activity_id" in sql for sql in sess_indexes)

    # Revision activity_id index
    rev_t = bundle.ActivityRevision.__table__
    rev_indexes = [str(CreateIndex(i).compile(dialect=dialect)) for i in rev_t.indexes]
    assert any("ix_activity_revisions_activity_id" in sql for sql in rev_indexes)


# --- Exact Columns, Nullability & Append-Only Properties ---------------------------------------


def test_exact_columns_and_nullability_activities(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Verify exact 38 owned columns on activities matching DB doc 4.4 and DTO alignment."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    cols = bundle.Activity.__table__.c

    assert len(cols) == 38

    # Non-nullable columns:
    expected_not_null = {
        "id",
        "title",
        "start_has_time",
        "attendance_requirement",
        "eligibility",
        "roles_offered",
        "tags",
        "explicit_drl",
        "status",
        "schedule_postponed",
        "confidence_level",
        "missing_fields",
        "warnings",
        "uncertain_fields",
        "year_inferred",
        "field_evidence",
        "field_sources",
        "created_at",
        "updated_at",
    }
    for col_name in expected_not_null:
        assert not cols[col_name].nullable, f"Column {col_name} should not be nullable"

    # Nullable columns:
    expected_null = {
        "summary",
        "organizer",
        "format",
        "location_text",
        "campus_code",
        "online_platform",
        "start_at",
        "end_at",
        "registration_url",
        "registration_deadline",
        "required_evidence",
        "reject_reason",
        "merged_into_id",
        "confirmed_by",
        "confirmed_at",
        "embedding",
        "canonical_url",
        "created_by",
        "last_retrieved_at",
    }
    for col_name in expected_null:
        assert cols[col_name].nullable, f"Column {col_name} should be nullable"


def test_exact_columns_and_append_only_revisions(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Verify exact 11 columns on activity_revisions and confirm append-only (no updated_at)."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    cols = bundle.ActivityRevision.__table__.c

    assert len(cols) == 11
    expected_cols = {
        "id",
        "activity_id",
        "changes",
        "value_source",
        "is_significant",
        "drl_relevant",
        "change_summary",
        "source_raw_announcement_id",
        "changed_by",
        "reason",
        "created_at",
    }
    assert set(cols.keys()) == expected_cols
    # Revisions is append-only: must NOT have updated_at column
    assert "updated_at" not in cols


def test_exact_columns_sessions_and_source_links(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Verify columns on activity_sessions and activity_source_links."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    sess_cols = set(bundle.ActivitySession.__table__.c.keys())
    assert sess_cols == {
        "id",
        "activity_id",
        "label",
        "start_at",
        "start_has_time",
        "end_at",
        "location_text",
        "campus_code",
        "position",
    }

    link_cols = set(bundle.ActivitySourceLink.__table__.c.keys())
    assert link_cols == {
        "id",
        "activity_id",
        "raw_announcement_id",
        "url",
        "first_seen_at",
        "last_seen_at",
    }


def test_position_required_no_invented_default(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Position column on activity_sessions is strictly required with no invented defaults."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    pos_col = bundle.ActivitySession.__table__.c.position

    assert pos_col.nullable is False
    assert pos_col.default is None
    assert pos_col.server_default is None


# --- Foreign Keys, Deletion Actions & Constraints ---------------------------------------------


def test_foreign_keys_and_delete_actions(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Verify foreign keys and exact deletion actions (CASCADE vs SET NULL)."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    # activities:
    act_fks = {fk.parent.name: fk for fk in bundle.Activity.__table__.foreign_keys}
    assert act_fks["merged_into_id"].target_fullname == "activities.id"
    assert act_fks["merged_into_id"].ondelete == "SET NULL"
    assert act_fks["confirmed_by"].target_fullname == "users.id"
    assert act_fks["confirmed_by"].ondelete == "SET NULL"
    assert act_fks["created_by"].target_fullname == "users.id"
    assert act_fks["created_by"].ondelete == "SET NULL"

    # activity_sessions:
    sess_fks = {fk.parent.name: fk for fk in bundle.ActivitySession.__table__.foreign_keys}
    assert sess_fks["activity_id"].target_fullname == "activities.id"
    assert sess_fks["activity_id"].ondelete == "CASCADE"

    # activity_source_links:
    link_fks = {fk.parent.name: fk for fk in bundle.ActivitySourceLink.__table__.foreign_keys}
    assert link_fks["activity_id"].target_fullname == "activities.id"
    assert link_fks["activity_id"].ondelete == "CASCADE"
    assert link_fks["raw_announcement_id"].target_fullname == "raw_announcements.id"
    assert link_fks["raw_announcement_id"].ondelete == "CASCADE"

    # activity_revisions:
    rev_fks = {fk.parent.name: fk for fk in bundle.ActivityRevision.__table__.foreign_keys}
    assert rev_fks["activity_id"].target_fullname == "activities.id"
    assert rev_fks["activity_id"].ondelete == "CASCADE"
    assert rev_fks["source_raw_announcement_id"].target_fullname == "raw_announcements.id"
    assert rev_fks["source_raw_announcement_id"].ondelete == "SET NULL"
    assert rev_fks["changed_by"].target_fullname == "users.id"
    assert rev_fks["changed_by"].ondelete == "SET NULL"


def test_unique_constraint_source_links(fresh_base_with_standins: type[DeclarativeBase]) -> None:
    """Verify unique constraint on (activity_id, raw_announcement_id) for activity_source_links."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    t = bundle.ActivitySourceLink.__table__

    uqs = [c for c in t.constraints if isinstance(c, UniqueConstraint)]
    assert len(uqs) == 1
    assert set(uqs[0].columns.keys()) == {"activity_id", "raw_announcement_id"}


def test_check_constraints_derived_from_contracts(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Check constraints on activities and revisions are generated from contract enums."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    act_checks = {
        c.name: str(c.sqltext)
        for c in bundle.Activity.__table__.constraints
        if c.name and c.name.startswith("ck_")
    }

    # Format check contains all ActivityFormat values
    assert "ck_activities_format" in act_checks
    for e in ActivityFormat:
        assert f"'{e.value}'" in act_checks["ck_activities_format"]

    # Attendance check contains all AttendanceRequirement values
    assert "ck_activities_attendance_requirement" in act_checks
    for e in AttendanceRequirement:
        assert f"'{e.value}'" in act_checks["ck_activities_attendance_requirement"]

    # Status check contains all ActivityStatus values
    assert "ck_activities_status" in act_checks
    for e in ActivityStatus:
        assert f"'{e.value}'" in act_checks["ck_activities_status"]

    # Reject reason check contains all RejectReason values
    assert "ck_activities_reject_reason" in act_checks
    for e in RejectReason:
        assert f"'{e.value}'" in act_checks["ck_activities_reject_reason"]

    # Confidence check contains all ConfidenceLevel values
    assert "ck_activities_confidence_level" in act_checks
    for e in ConfidenceLevel:
        assert f"'{e.value}'" in act_checks["ck_activities_confidence_level"]

    # Revisions checks
    rev_checks = {
        c.name: str(c.sqltext)
        for c in bundle.ActivityRevision.__table__.constraints
        if c.name and c.name.startswith("ck_")
    }

    assert "ck_activity_revisions_value_source" in rev_checks
    for e in ValueSource:
        assert f"'{e.value}'" in rev_checks["ck_activity_revisions_value_source"]

    assert "ck_activity_revisions_reason" in rev_checks
    for e in RevisionReason:
        assert f"'{e.value}'" in rev_checks["ck_activity_revisions_reason"]


# --- FIELD_COLUMNS Linkage & Relationships ----------------------------------------------------


def test_field_columns_linkage_to_orm_schema(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Every field in contract FIELD_COLUMNS maps to actual columns, with SESSIONS mapping to table."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)
    act_cols = set(bundle.Activity.__table__.c.keys())

    for field, columns in FIELD_COLUMNS.items():
        if field == ActivityField.SESSIONS:
            # activity_sessions is a child table, not a column of activities
            assert columns == ("activity_sessions",)
            assert bundle.ActivitySession.__table__.name == "activity_sessions"
        else:
            for col in columns:
                assert col in act_cols, f"Column {col} for {field} missing in activities table"


def test_relationships_and_mapper_configuration(
    fresh_base_with_standins: type[DeclarativeBase],
) -> None:
    """Verify internal relationships between Activity and child tables configure cleanly."""
    clock = _make_clock()
    bundle = _catalog_models_for(fresh_base_with_standins, now_fn=clock)

    # Configure mappers must execute without registry or FK resolution errors
    configure_mappers()

    # Relationship assertions on Activity
    assert hasattr(bundle.Activity, "sessions")
    assert hasattr(bundle.Activity, "source_links")
    assert hasattr(bundle.Activity, "revisions")

    # Relationship assertions on child models
    assert hasattr(bundle.ActivitySession, "activity")
    assert hasattr(bundle.ActivitySourceLink, "activity")
    assert hasattr(bundle.ActivityRevision, "activity")
