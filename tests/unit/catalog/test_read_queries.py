"""Unit tests for private owned read-query builders (M6-013).

Tests PostgreSQL SELECT compilation, parameter binding, boolean grouping,
visibility scoping, uncapped canonical candidate matching, and ordered child queries:
- _activity_read_visibility_clause
- _select_activity_by_id
- _select_activities_by_ids
- _dedup_candidate_visibility_clause
- _select_canonical_url_candidate_ids
- _count_canonical_url_candidates
- _select_activity_sessions
- _select_activity_source_urls

Verifies:
- Read visibility: published/cancelled public; pending ONLY when viewer is known and created_by == viewer.
- Viewer None NEVER matches created_by IS NULL pending rows.
- Bulk IDs SELECT: published/cancelled only; empty IDs compiles WHERE false without broad scans.
- Dedup candidate visibility strictly excludes cancelled (unlike public read).
- Canonical URL queries: exact matching, uncapped (no LIMIT), same predicates for count, false on None/empty.
- Child queries: explicit activity_id scope, deterministic tie-breaking, url-only selection, no joins to external tables.
- Truth-table evaluation of visibility predicates across all statuses.
- No I/O, no DB execution, no clock invocation, no changes to public service exports.
"""

from __future__ import annotations

import operator
import uuid as uuid_pkg
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, Table, and_, or_
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    False_,
    Grouping,
    Null,
    True_,
)
from sqlalchemy.sql.operators import in_op, is_

import app.modules.catalog.search as catalog_search
import app.modules.catalog.service as catalog_service
from app.contracts.enums import ActivityStatus
from app.modules.catalog.search import (
    _activity_read_visibility_clause,
    _count_canonical_url_candidates,
    _dedup_candidate_visibility_clause,
    _select_activities_by_ids,
    _select_activity_by_id,
    _select_activity_sessions,
    _select_activity_source_urls,
    _select_canonical_url_candidate_ids,
)
from tests.unit.catalog.legacy_models import _catalog_models_for, _CatalogModelsBundle

PG_DIALECT = postgresql.dialect()


@pytest.fixture
def orm_bundle() -> _CatalogModelsBundle:
    """Create an isolated DeclarativeBase with external stand-in tables and M6 models bundle."""

    class TestBase(DeclarativeBase):
        pass

    # External parent metadata stand-ins matching documented UUID PKs (no DB/SQLite)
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

    clock = Mock()
    return _catalog_models_for(TestBase, now_fn=clock)


def _compile_sql(stmt: Select[Any]) -> tuple[str, dict[str, Any]]:
    """Compile statement with PostgreSQL dialect and return SQL string and bound params."""
    compiled = stmt.compile(dialect=PG_DIALECT)
    return str(compiled), compiled.params


def _compile_literal_sql(stmt: Select[Any]) -> str:
    """Compile statement with PostgreSQL dialect rendering literal parameter values."""
    compiled = stmt.compile(dialect=PG_DIALECT, compile_kwargs={"literal_binds": True})
    return str(compiled)


# --- Public Service Invariant ----------------------------------------------------------------


def test_public_service_exports_unchanged() -> None:
    """Preserve the pure API; documented read additions must not export private builders."""
    assert {"decide", "dedup_features", "similarity"} <= set(catalog_service.__all__)
    assert not any(name.startswith("_") for name in catalog_service.__all__)


def test_search_module_builders_are_private() -> None:
    """All read-query builders in search.py are private functions."""
    expected_private_names = [
        "_activity_read_visibility_clause",
        "_select_activity_by_id",
        "_select_activities_by_ids",
        "_dedup_candidate_visibility_clause",
        "_select_canonical_url_candidate_ids",
        "_count_canonical_url_candidates",
        "_select_activity_sessions",
        "_select_activity_source_urls",
    ]
    for name in expected_private_names:
        assert hasattr(catalog_search, name), f"Missing expected builder: {name}"
        assert name.startswith("_"), f"Builder must be private: {name}"


# --- Read Visibility Clause Tests ------------------------------------------------------------


def test_read_visibility_clause_anonymous_viewer(orm_bundle: _CatalogModelsBundle) -> None:
    """Anonymous viewer (None) sees published and cancelled only; pending is NEVER visible."""
    clause = _activity_read_visibility_clause(orm_bundle, viewer_id=None)
    stmt = Select(orm_bundle.Activity).where(clause)
    sql, params = _compile_sql(stmt)

    assert "activities.status IN" in sql
    literal_sql = _compile_literal_sql(stmt)
    assert "activities.status IN ('published', 'cancelled')" in literal_sql

    # Must NOT mention pending_confirmation or created_by in WHERE clause
    where_sql = literal_sql[literal_sql.index("WHERE") :]
    assert "pending_confirmation" not in where_sql
    assert "created_by" not in where_sql


def test_read_visibility_clause_known_viewer(orm_bundle: _CatalogModelsBundle) -> None:
    """Known viewer sees published, cancelled, and their own pending_confirmation activities."""
    viewer_id = uuid_pkg.uuid4()
    clause = _activity_read_visibility_clause(orm_bundle, viewer_id=viewer_id)
    stmt = Select(orm_bundle.Activity).where(clause)
    sql, params = _compile_sql(stmt)

    # Must contain OR grouping
    assert " OR " in sql
    assert "activities.created_by = " in sql
    assert viewer_id in params.values()

    # Literal SQL shows clean boolean logic
    literal_sql = _compile_literal_sql(stmt)
    assert (
        "activities.status IN ('published', 'cancelled') OR activities.status IN ('pending_confirmation', 'pending_review') AND activities.created_by = "
        in literal_sql
    )
    assert str(viewer_id) in literal_sql


# --- Activity by ID SELECT Tests -------------------------------------------------------------


def test_select_activity_by_id_scoping(orm_bundle: _CatalogModelsBundle) -> None:
    """_select_activity_by_id scopes lookup by both activity ID and visibility clause."""
    activity_id = uuid_pkg.uuid4()
    viewer_id = uuid_pkg.uuid4()

    # 1. Anonymous viewer
    stmt_anon = _select_activity_by_id(orm_bundle, activity_id, viewer_id=None)
    sql_anon, params_anon = _compile_sql(stmt_anon)
    assert "WHERE activities.id = " in sql_anon
    assert activity_id in params_anon.values()
    assert "activities.status IN" in sql_anon
    where_anon = sql_anon[sql_anon.index("WHERE") :]
    assert "created_by" not in where_anon

    # 2. Known viewer
    stmt_known = _select_activity_by_id(orm_bundle, activity_id, viewer_id=viewer_id)
    sql_known, params_known = _compile_sql(stmt_known)
    assert "WHERE activities.id = " in sql_known
    assert activity_id in params_known.values()
    assert viewer_id in params_known.values()
    assert "activities.created_by = " in sql_known

    # 3. None activity_id raises ValueError
    with pytest.raises(ValueError, match="activity_id is required"):
        _select_activity_by_id(orm_bundle, None)  # type: ignore[arg-type]


# --- Bulk Activities SELECT Tests ------------------------------------------------------------


def test_select_activities_by_ids_contract(orm_bundle: _CatalogModelsBundle) -> None:
    """_select_activities_by_ids returns published/cancelled only and handles empty IDs with false predicate."""
    id1 = uuid_pkg.uuid4()
    id2 = uuid_pkg.uuid4()

    stmt = _select_activities_by_ids(orm_bundle, [id1, id2])
    sql, params = _compile_sql(stmt)

    assert "WHERE activities.id IN (" in sql
    flat_params: list[Any] = []
    for v in params.values():
        if isinstance(v, list):
            flat_params.extend(v)
        else:
            flat_params.append(v)
    assert id1 in flat_params
    assert id2 in flat_params
    assert "activities.status IN" in sql

    literal_sql = _compile_literal_sql(stmt)
    assert "activities.status IN ('published', 'cancelled')" in literal_sql
    # Own pending is NOT returned in bulk query per get_activities contract
    assert "pending_confirmation" not in literal_sql


def test_select_activities_by_ids_empty_list_compiles_false(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Empty sequence of IDs compiles to WHERE false without table scan."""
    stmt = _select_activities_by_ids(orm_bundle, [])
    literal_sql = _compile_literal_sql(stmt)
    assert "WHERE false" in literal_sql


def test_select_activities_by_ids_invalid_input_types(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Invalid input types (None, str, bytes) are rejected with TypeError."""
    with pytest.raises(TypeError, match="activity_ids must be a sequence"):
        _select_activities_by_ids(orm_bundle, None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="activity_ids must be a sequence"):
        _select_activities_by_ids(orm_bundle, "not-a-sequence")  # type: ignore[arg-type]


# --- Dedup Candidate Visibility vs Read Visibility Separation --------------------------------


def test_dedup_candidate_visibility_excludes_cancelled(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Dedup candidate visibility strictly excludes cancelled activities (B06 not enabled)."""
    submitter_id = uuid_pkg.uuid4()

    # Anonymous submitter (None)
    clause_anon = _dedup_candidate_visibility_clause(orm_bundle, submitter_id=None)
    stmt_anon = Select(orm_bundle.Activity).where(clause_anon)
    literal_anon = _compile_literal_sql(stmt_anon)
    assert "activities.status IN ('published', 'pending_review')" in literal_anon
    assert "cancelled" not in literal_anon
    assert "pending_confirmation" not in literal_anon

    # Known submitter
    clause_known = _dedup_candidate_visibility_clause(orm_bundle, submitter_id=submitter_id)
    stmt_known = Select(orm_bundle.Activity).where(clause_known)
    literal_known = _compile_literal_sql(stmt_known)
    assert (
        "activities.status IN ('published', 'pending_review') OR activities.status = 'pending_confirmation' AND activities.created_by = "
        in literal_known
    )
    # Strictly excludes cancelled
    assert "cancelled" not in literal_known


# --- Canonical URL Candidate Queries Tests ---------------------------------------------------


def test_select_canonical_url_candidates_uncapped_and_ordered(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """_select_canonical_url_candidate_ids matches exact URL, candidate visibility, and has NO LIMIT."""
    submitter_id = uuid_pkg.uuid4()
    raw_url = "https://example.edu.vn/activities/item?a=1&b=2"

    stmt = _select_canonical_url_candidate_ids(
        orm_bundle,
        raw_url,
        submitter_id=submitter_id,
    )
    sql, params = _compile_sql(stmt)

    assert "SELECT activities.id" in sql
    assert "FROM activities" in sql
    assert "activities.canonical_url = " in sql
    assert raw_url in params.values()
    assert submitter_id in params.values()

    # Uncapped: no LIMIT or OFFSET
    assert "LIMIT" not in sql
    assert "OFFSET" not in sql

    # Deterministic tie-breaking order
    assert "ORDER BY activities.id ASC" in sql


def test_count_canonical_url_candidates_same_predicates(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """_count_canonical_url_candidates uses exact same WHERE predicates as candidate IDs query without LIMIT."""
    submitter_id = uuid_pkg.uuid4()
    raw_url = "https://example.edu.vn/activities/item"

    stmt_ids = _select_canonical_url_candidate_ids(orm_bundle, raw_url, submitter_id=submitter_id)
    stmt_count = _count_canonical_url_candidates(orm_bundle, raw_url, submitter_id=submitter_id)

    lit_ids = _compile_literal_sql(stmt_ids)
    lit_count = _compile_literal_sql(stmt_count)

    # Both must have identical WHERE clause
    where_ids = lit_ids[lit_ids.index("WHERE") :]
    if "ORDER BY" in where_ids:
        where_ids = where_ids[: where_ids.index("ORDER BY")].strip()

    where_count = lit_count[lit_count.index("WHERE") :].strip()
    assert where_ids == where_count

    assert "count(*)" in lit_count
    assert "LIMIT" not in lit_count


def test_canonical_url_empty_or_none_compiles_false(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """None or empty canonical URL compiles to false predicate (never matches NULL/empty or queries all)."""
    for bad_url in (None, ""):
        stmt_ids = _select_canonical_url_candidate_ids(orm_bundle, bad_url)
        assert "WHERE false" in _compile_literal_sql(stmt_ids)

        stmt_count = _count_canonical_url_candidates(orm_bundle, bad_url)
        assert "WHERE false" in _compile_literal_sql(stmt_count)


def test_canonical_url_untrimmed_parameter_binding(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Exact untrimmed URL with spaces/quotes is bound directly as parameter without alteration."""
    raw_untrimmed = "  https://example.edu.vn/path'with'quotes  "
    stmt = _select_canonical_url_candidate_ids(orm_bundle, raw_untrimmed)
    _, params = _compile_sql(stmt)
    assert raw_untrimmed in params.values()


# --- Owned Child Queries Tests ---------------------------------------------------------------


def test_select_activity_sessions(orm_bundle: _CatalogModelsBundle) -> None:
    """_select_activity_sessions selects sessions ordered by position then id, scoped to activity_id."""
    activity_id = uuid_pkg.uuid4()
    stmt = _select_activity_sessions(orm_bundle, activity_id)
    sql, params = _compile_sql(stmt)

    assert "FROM activity_sessions" in sql
    assert "WHERE activity_sessions.activity_id = " in sql
    assert activity_id in params.values()
    assert "ORDER BY activity_sessions.position ASC, activity_sessions.id ASC" in sql

    # No external joins
    assert "JOIN" not in sql
    assert "users" not in sql
    assert "raw_announcements" not in sql


def test_select_activity_source_urls(orm_bundle: _CatalogModelsBundle) -> None:
    """_select_activity_source_urls selects url column only, filters IS NOT NULL, ordered first_seen_at then id."""
    activity_id = uuid_pkg.uuid4()
    stmt = _select_activity_source_urls(orm_bundle, activity_id)
    sql, params = _compile_sql(stmt)

    # SELECT url only
    assert "SELECT activity_source_links.url" in sql
    assert "FROM activity_source_links" in sql
    assert "WHERE activity_source_links.activity_id = " in sql
    assert "activity_source_links.url IS NOT NULL" in sql
    assert activity_id in params.values()
    assert "ORDER BY activity_source_links.first_seen_at ASC, activity_source_links.id ASC" in sql

    # No external joins
    assert "JOIN" not in sql


def test_child_queries_require_explicit_activity_id(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Passing None activity_id raises ValueError."""
    with pytest.raises(ValueError, match="activity_id is required"):
        _select_activity_sessions(orm_bundle, None)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="activity_id is required"):
        _select_activity_source_urls(orm_bundle, None)  # type: ignore[arg-type]


# --- Generic SQL AST Evaluator & Visibility Truth Table --------------------------------------


def _eval_node_val(node: Any, row: dict[str, Any]) -> Any:
    """Extract literal value from AST leaf node or row column."""
    if node is None or isinstance(node, Null):
        return None
    if isinstance(node, BindParameter):
        return node.value
    if hasattr(node, "key") and node.key in row:
        return row[node.key]
    if hasattr(node, "name") and node.name in row:
        return row[node.name]
    raise NotImplementedError(f"Cannot extract value from node: {node!r} ({type(node)})")


def _eval_sql_ast(node: Any, row: dict[str, Any]) -> bool | None:
    """Generic AST evaluator for SQLAlchemy boolean expressions implementing SQL 3-valued logic.

    Evaluates:
    - Grouping: unwraps element
    - BooleanClauseList: SQL three-valued AND/OR
    - BinaryExpression:
      - operator.eq: None (UNKNOWN) if either side is NULL; otherwise equality
      - in_op: SQL NULL propagation, including NULL in the value list
      - is_: left is right (for IS NULL checks)
    - True_ / False_: boolean literal values

    None denotes UNKNOWN; WHERE accepts only True. This deliberately small
    test evaluator does not execute PostgreSQL or emulate a database.
    """
    if isinstance(node, Grouping):
        return _eval_sql_ast(node.element, row)
    if isinstance(node, BooleanClauseList):
        if node.operator is operator.or_:
            values = [_eval_sql_ast(c, row) for c in node.clauses]
            return True if True in values else None if None in values else False
        elif node.operator is operator.and_:
            values = [_eval_sql_ast(c, row) for c in node.clauses]
            return False if False in values else None if None in values else True
        else:
            raise NotImplementedError(f"Unsupported BooleanClauseList operator: {node.operator}")
    if isinstance(node, BinaryExpression):
        left_val = _eval_node_val(node.left, row)
        right_val = _eval_node_val(node.right, row)
        if node.operator is operator.eq:
            if left_val is None or right_val is None:
                return None
            return bool(left_val == right_val)
        elif node.operator is in_op:
            if left_val is None or right_val is None:
                return None
            if left_val in right_val:
                return True
            return None if None in right_val else False
        elif node.operator is is_:
            if right_val is not None and not isinstance(right_val, bool):
                raise NotImplementedError("Only IS NULL/TRUE/FALSE is supported")
            return left_val is right_val
        else:
            raise NotImplementedError(f"Unsupported BinaryExpression operator: {node.operator}")
    if isinstance(node, True_):
        return True
    if isinstance(node, False_):
        return False
    raise NotImplementedError(f"Unsupported AST node type: {type(node)}")


def test_visibility_truth_table_via_actual_sql_ast(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Characterization truth table evaluating ACTUAL production clauses via generic SQL AST evaluator."""
    creator_id = uuid_pkg.uuid4()
    other_viewer_id = uuid_pkg.uuid4()

    test_matrix = [
        # (status, created_by, viewer/submitter, expected_read, expected_candidate)
        # 1. Published: readable by all, candidate for all
        (ActivityStatus.PUBLISHED, creator_id, None, True, True),
        (ActivityStatus.PUBLISHED, creator_id, creator_id, True, True),
        (ActivityStatus.PUBLISHED, creator_id, other_viewer_id, True, True),
        (ActivityStatus.PUBLISHED, None, None, True, True),
        (ActivityStatus.PUBLISHED, None, other_viewer_id, True, True),
        # 2. Cancelled: readable publicly, but NEVER a dedup candidate (B06 not enabled)
        (ActivityStatus.CANCELLED, creator_id, None, True, False),
        (ActivityStatus.CANCELLED, creator_id, creator_id, True, False),
        (ActivityStatus.CANCELLED, creator_id, other_viewer_id, True, False),
        (ActivityStatus.CANCELLED, None, None, True, False),
        (ActivityStatus.CANCELLED, None, other_viewer_id, True, False),
        # 3. Pending confirmation: visible ONLY to known matching creator
        (ActivityStatus.PENDING_CONFIRMATION, creator_id, creator_id, True, True),
        (ActivityStatus.PENDING_CONFIRMATION, creator_id, other_viewer_id, False, False),
        (ActivityStatus.PENDING_CONFIRMATION, creator_id, None, False, False),
        (ActivityStatus.PENDING_CONFIRMATION, None, None, False, False),
        (ActivityStatus.PENDING_CONFIRMATION, None, creator_id, False, False),
        # 3b. Pending review (Plan 4A): readable ONLY by matching creator; dedup candidate for cross-source merge
        (ActivityStatus.PENDING_REVIEW, creator_id, creator_id, True, True),
        (ActivityStatus.PENDING_REVIEW, creator_id, other_viewer_id, False, True),
        (ActivityStatus.PENDING_REVIEW, creator_id, None, False, True),
        (ActivityStatus.PENDING_REVIEW, None, None, False, True),
        (ActivityStatus.PENDING_REVIEW, None, creator_id, False, True),
        # 4. Draft: never readable, never dedup candidate
        (ActivityStatus.DRAFT, creator_id, creator_id, False, False),
        (ActivityStatus.DRAFT, creator_id, None, False, False),
        (ActivityStatus.DRAFT, None, None, False, False),
        (ActivityStatus.DRAFT, None, creator_id, False, False),
        # 5. Rejected: never readable, never dedup candidate
        (ActivityStatus.REJECTED, creator_id, creator_id, False, False),
        (ActivityStatus.REJECTED, creator_id, None, False, False),
        (ActivityStatus.REJECTED, None, None, False, False),
        (ActivityStatus.REJECTED, None, creator_id, False, False),
    ]

    for status, created_by, actor_id, exp_read, exp_cand in test_matrix:
        row = {
            "status": status.value,
            "created_by": created_by,
        }
        # Evaluate actual production read visibility clause
        read_clause = _activity_read_visibility_clause(orm_bundle, viewer_id=actor_id)
        actual_read = _eval_sql_ast(read_clause, row) is True
        assert actual_read == exp_read, (
            f"Read visibility clause failed for status={status.value}, creator={created_by}, viewer={actor_id}: "
            f"got {actual_read}, expected {exp_read}"
        )

        # Evaluate actual production dedup candidate visibility clause
        cand_clause = _dedup_candidate_visibility_clause(orm_bundle, submitter_id=actor_id)
        actual_cand = _eval_sql_ast(cand_clause, row) is True
        assert actual_cand == exp_cand, (
            f"Candidate visibility clause failed for status={status.value}, creator={created_by}, submitter={actor_id}: "
            f"got {actual_cand}, expected {exp_cand}"
        )


def test_visibility_matrix_mutation_witness_catches_regressions(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Witness test proving that an incorrect predicate fails the matrix assertions."""
    # 1. Buggy read clause: incorrectly allows pending_confirmation when created_by IS NULL for anonymous viewer
    buggy_read_clause = or_(
        orm_bundle.Activity.status.in_(["published", "cancelled"]),
        and_(
            orm_bundle.Activity.status == "pending_confirmation",
            orm_bundle.Activity.created_by.is_(None),  # BUG: leaks NULL creator pending
        ),
    )
    # The matrix specifies expected_read=False for (PENDING_CONFIRMATION, None, None)
    null_creator_pending_row = {"status": "pending_confirmation", "created_by": None}
    buggy_read_eval = _eval_sql_ast(buggy_read_clause, null_creator_pending_row)
    # Must evaluate to True (the bug), proving it would fail the matrix assertion!
    assert buggy_read_eval is True, "Buggy clause must evaluate to True on leaked row"
    with pytest.raises(AssertionError):
        assert buggy_read_eval is False

    # 2. Buggy candidate clause: incorrectly includes cancelled activities
    buggy_cand_clause = or_(
        orm_bundle.Activity.status.in_(["published", "cancelled"]),  # BUG: cancelled allowed
        and_(
            orm_bundle.Activity.status == "pending_confirmation",
            orm_bundle.Activity.created_by == uuid_pkg.uuid4(),
        ),
    )
    cancelled_row = {"status": "cancelled", "created_by": uuid_pkg.uuid4()}
    buggy_cand_eval = _eval_sql_ast(buggy_cand_clause, cancelled_row)
    assert buggy_cand_eval is True, "Buggy clause must evaluate to True on cancelled row"
    with pytest.raises(AssertionError):
        assert buggy_cand_eval is False


# --- Safety, Purity, and Table Isolation Tests -----------------------------------------------


def test_only_owned_from_tables(orm_bundle: _CatalogModelsBundle) -> None:
    """All builder queries reference ONLY owned M6 catalog tables without external joins."""
    activity_id = uuid_pkg.uuid4()
    viewer_id = uuid_pkg.uuid4()

    queries = [
        (
            "activity_by_id",
            _select_activity_by_id(orm_bundle, activity_id, viewer_id=viewer_id),
            ["activities"],
        ),
        (
            "activities_by_ids",
            _select_activities_by_ids(orm_bundle, [activity_id]),
            ["activities"],
        ),
        (
            "canonical_candidate_ids",
            _select_canonical_url_candidate_ids(
                orm_bundle, "https://ex.vn", submitter_id=viewer_id
            ),
            ["activities"],
        ),
        (
            "canonical_candidate_count",
            _count_canonical_url_candidates(orm_bundle, "https://ex.vn", submitter_id=viewer_id),
            ["activities"],
        ),
        (
            "activity_sessions",
            _select_activity_sessions(orm_bundle, activity_id),
            ["activity_sessions"],
        ),
        (
            "activity_source_urls",
            _select_activity_source_urls(orm_bundle, activity_id),
            ["activity_source_links"],
        ),
    ]

    for name, stmt, expected_tables in queries:
        from_table_names = [t.name for t in stmt.get_final_froms()]
        assert from_table_names == expected_tables, (
            f"{name} query references unexpected tables: {from_table_names}"
        )

        sql, _ = _compile_sql(stmt)
        # Ensure no external joins
        assert "JOIN" not in sql, f"{name} query unexpectedly contains JOIN"
        assert "users" not in sql, f"{name} query unexpectedly references users table"
        assert "raw_announcements" not in sql, (
            f"{name} query unexpectedly references raw_announcements table"
        )


def test_no_io_during_query_build(monkeypatch) -> None:
    """Building queries performs zero clock, file, socket, or DB I/O."""

    class ClockTestBase(DeclarativeBase):
        pass

    Table(
        "users",
        ClockTestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )
    Table(
        "raw_announcements",
        ClockTestBase.metadata,
        Column("id", PG_UUID(as_uuid=True), primary_key=True),
    )

    clock_mock = Mock()
    clock_bundle = _catalog_models_for(ClockTestBase, now_fn=clock_mock)

    import builtins
    import socket
    from pathlib import Path

    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

    def forbidden(*args, **kwargs):
        raise AssertionError("Query builder attempted IO")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(Session, "execute", forbidden)
    monkeypatch.setattr(Connection, "execute", forbidden)
    monkeypatch.setattr(Connection, "exec_driver_sql", forbidden)

    aid = uuid_pkg.uuid4()
    # Execute all builders
    _select_activity_by_id(clock_bundle, aid, viewer_id=aid)
    _select_activities_by_ids(clock_bundle, [aid])
    _select_canonical_url_candidate_ids(clock_bundle, "https://ex.vn", submitter_id=aid)
    _count_canonical_url_candidates(clock_bundle, "https://ex.vn", submitter_id=aid)
    _select_activity_sessions(clock_bundle, aid)
    _select_activity_source_urls(clock_bundle, aid)

    # Clock must not be called during query build
    assert clock_mock.call_count == 0


def test_metadata_not_mutated_by_query_builders(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Building queries does not mutate the DeclarativeBase metadata or model definitions."""
    metadata = orm_bundle.Activity.metadata
    table_names_before = set(metadata.tables.keys())
    column_counts_before = {name: len(t.columns) for name, t in metadata.tables.items()}

    aid = uuid_pkg.uuid4()
    _select_activity_by_id(orm_bundle, aid, viewer_id=aid)
    _select_activities_by_ids(orm_bundle, [aid])
    _select_canonical_url_candidate_ids(orm_bundle, "https://ex.vn", submitter_id=aid)
    _count_canonical_url_candidates(orm_bundle, "https://ex.vn", submitter_id=aid)
    _select_activity_sessions(orm_bundle, aid)
    _select_activity_source_urls(orm_bundle, aid)

    table_names_after = set(metadata.tables.keys())
    column_counts_after = {name: len(t.columns) for name, t in metadata.tables.items()}

    assert table_names_before == table_names_after
    assert column_counts_before == column_counts_after


@pytest.mark.parametrize(
    "left,right,expected",
    [
        (True, True, True),
        (True, False, False),
        (None, True, None),
        (None, None, None),
    ],
)
def test_ast_equality_keeps_sql_unknown(left, right, expected):
    from sqlalchemy import literal

    assert _eval_sql_ast(literal(left) == literal(right), {}) is expected


def test_ast_boolean_literals_and_null_combinations():
    from sqlalchemy import false, literal, true

    unknown = literal(None) == literal("known")
    known_true = literal(1) == literal(1)
    known_false = literal(1) == literal(2)
    assert _eval_sql_ast(true(), {}) is True
    assert _eval_sql_ast(false(), {}) is False
    assert _eval_sql_ast(and_(unknown, known_true), {}) is None
    assert _eval_sql_ast(and_(unknown, known_false), {}) is False
    assert _eval_sql_ast(or_(unknown, known_true), {}) is True
    assert _eval_sql_ast(or_(unknown, known_false), {}) is None
    assert (_eval_sql_ast(unknown, {}) is True) is False


def test_ast_in_with_null_and_unsupported_operator():
    from sqlalchemy import literal

    assert _eval_sql_ast(literal("x").in_(["x", None]), {}) is True
    assert _eval_sql_ast(literal("y").in_(["x", None]), {}) is None
    assert _eval_sql_ast(literal("y").in_(["x"]), {}) is False
    with pytest.raises(NotImplementedError):
        _eval_sql_ast(literal(1) > literal(0), {})
