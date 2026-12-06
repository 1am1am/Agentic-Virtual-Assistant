"""Unit tests for public list_recommendable_activities (M6-027).

Contract: docs/03 §4.4 | Module: M06 §7 | Database: docs/02 §4.4
IO-06 (no commits), IO-31 (aware UTC), IO-44 (transaction boundaries).

Covers:
1. Public contract & signature:
   - Exported in service.__all__ with exact signature `(db, now)`.
   - Validates now is finite aware UTC datetime before executing SQL.
2. Query compilation in search.py:
   - Initial SELECT: status == published AND (end_at > now OR end_at IS NULL).
   - Ordered by start_at ASC NULLS LAST, id ASC.
   - Defer embedding; no LIMIT clause; no registration deadline predicate; no JOINs.
   - Assert embedding column absent in actual compiled and executed parent SELECT.
3. Production WHERE AST Truth Table & Mutation Witnesses:
   - Generic AST evaluator with 3-valued SQL logic and operator.gt with NULL propagation.
   - Truth table: all statuses x (future, None, equal, past) where only published future/None is True.
   - Mutation witnesses: detecting in-memory outer OR, missing status, and missing end predicates.
4. Unknown end time:
   - Published rows with unknown end times are returned unchanged alongside rows with known ends.
   - Non-published rows are excluded even when their end time is missing.
5. Identity-map & stale state filtering:
   - Rows mutated to non-published status in identity-map are filtered out.
   - Rows mutated to definitely-ended (end_at <= now) in identity-map are filtered out.
6. Batching, cardinality & detached DTO independence:
   - At most 3 SQL queries without M5 view, 4 with M5 view.
   - Empty results return [] after exactly 1 query (0 child queries).
   - Detached DTOs returned with nested list independence (sessions and source URLs).
   - View enabled with no evaluation records returns overall_basis=None.
7. Scope, loadedness & error propagation guards:
   - Real SQLAlchemy Session expiration/unloaded id/status/end_at with do_orm_execute guard.
   - Invalid/non-UUID parent ID and invalid timestamps fail before child/view queries.
   - Out-of-scope child rows and conflicting M5 view bases fail closed.
   - DB/driver error identity propagation without masking or fallback.
   - No writes, flushes, or commits.
"""

from __future__ import annotations

import inspect
import operator
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Select, event, or_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, defer
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    Grouping,
    Null,
)
from sqlalchemy.sql.operators import in_op, is_

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityStatus, OverallBasis
from app.modules.catalog import service
from app.modules.catalog.search import _select_recommendable_activities
from tests.unit.catalog import test_read_projection as fixtures

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
FIXED_NOW = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)


class SimulatedNotFound(Exception):
    message_vi = "Không tìm thấy hoạt động"
    code = "NOT_FOUND"


class CustomDBError(Exception):
    """Custom database driver exception for error propagation testing."""


class ScriptedRows:
    def __init__(self, rows: Any) -> None:
        self.rows = list(rows)

    def all(self) -> list[Any]:
        return list(self.rows)

    def one_or_none(self) -> Any:
        assert len(self.rows) <= 1, f"Expected at most 1 row, got {len(self.rows)}"
        return self.rows[0] if self.rows else None


class ScriptedSession:
    """Record actual compiled statements; return explicit fixtures, not SQL execution."""

    def __init__(
        self,
        steps: list[tuple[str, Any]],
        *,
        fail_at: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[str, Select[Any], str, dict[str, Any]]] = []
        self.fail_at = fail_at
        self.error = error

    def _next(self, method: str, stmt: Any) -> ScriptedRows:
        assert isinstance(stmt, Select), (
            f"Recommendable API attempted a non-SELECT statement: {type(stmt)}"
        )
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.calls.append((method, stmt, str(compiled), dict(compiled.params)))
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            assert self.error is not None
            raise self.error
        assert self.steps, f"ScriptedSession received unexpected call #{len(self.calls)}: {method}"
        expected_method, rows = self.steps.pop(0)
        assert method == expected_method, (
            f"Call #{len(self.calls)}: expected {expected_method}, got {method}"
        )
        return ScriptedRows(rows)

    def scalars(self, stmt: Any) -> ScriptedRows:
        return self._next("scalars", stmt)

    def execute(self, stmt: Any) -> ScriptedRows:
        return self._next("execute", stmt)

    def commit(self) -> None:
        raise AssertionError("Recommendable API committed the caller transaction")

    def flush(self) -> None:
        raise AssertionError("Recommendable API explicitly flushed the caller transaction")


@pytest.fixture
def models(monkeypatch: Any) -> Any:
    monkeypatch.setattr(service, "_read_runtime", None)
    return fixtures.orm_bundle.__wrapped__()


def bind(models: Any, *, view: bool = False, error_factory: Any = SimulatedNotFound) -> Any:
    return service._bind_catalog_reads(
        models, not_found_error_factory=error_factory, use_drl_filter_view=view
    )


# --- Generic SQL AST Evaluator for Three-Valued Logic -----------------------------------------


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
      - operator.gt: None (UNKNOWN) if either side is NULL; otherwise left > right
      - in_op: SQL NULL propagation
      - is_: left is right (for IS NULL checks)

    None denotes UNKNOWN; WHERE accepts only True.
    """
    if isinstance(node, Grouping):
        return _eval_sql_ast(node.element, row)
    if isinstance(node, BooleanClauseList):
        if node.operator is operator.or_:
            values = [_eval_sql_ast(c, row) for c in node.clauses]
            return True if True in values else None if None in values else False
        if node.operator is operator.and_:
            values = [_eval_sql_ast(c, row) for c in node.clauses]
            return False if False in values else None if None in values else True
        raise NotImplementedError(f"Unsupported BooleanClauseList operator: {node.operator}")
    if isinstance(node, BinaryExpression):
        left_val = _eval_node_val(node.left, row)
        right_val = _eval_node_val(node.right, row)
        if node.operator is operator.eq:
            if left_val is None or right_val is None:
                return None
            return bool(left_val == right_val)
        if node.operator is operator.gt:
            if left_val is None or right_val is None:
                return None
            return bool(left_val > right_val)
        if node.operator is is_:
            if right_val is not None and not isinstance(right_val, bool):
                raise NotImplementedError(f"Unsupported is_ right operand: {right_val!r}")
            return bool(left_val is right_val)
        if node.operator is in_op:
            if left_val is None or right_val is None:
                return None
            if left_val in right_val:
                return True
            return None if None in right_val else False
        raise NotImplementedError(f"Unsupported BinaryExpression operator: {node.operator}")
    raise NotImplementedError(f"Cannot evaluate AST node of type {type(node)}")


# --- Part 1: Public Contract, Signature & Input Validation ------------------------------------


def test_list_recommendable_activities_signature_and_export() -> None:
    assert "list_recommendable_activities" in service.__all__
    sig = inspect.signature(service.list_recommendable_activities)
    assert list(sig.parameters) == ["db", "now"]
    assert sig.parameters["now"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


def test_unbound_runtime_fails_closed(models: Any) -> None:
    db = ScriptedSession([])
    with pytest.raises(RuntimeError, match="platform binding is pending"):
        service.list_recommendable_activities(db, FIXED_NOW)
    assert db.calls == []


@pytest.mark.parametrize(
    "bad_now",
    [None, 123, "2026-11-20T10:00:00Z", date(2026, 11, 20), True, False, [], {}],
)
def test_now_rejects_non_datetime_before_sql(models: Any, bad_now: Any) -> None:
    bind(models)
    db = ScriptedSession([])
    with pytest.raises(TypeError, match="now must be a datetime"):
        service.list_recommendable_activities(db, bad_now)
    assert db.calls == []


def test_now_rejects_naive_datetime_before_sql(models: Any) -> None:
    bind(models)
    db = ScriptedSession([])
    naive = datetime(2026, 11, 20, 10, 0, 0)
    with pytest.raises(ValueError, match="now must be timezone-aware UTC"):
        service.list_recommendable_activities(db, naive)
    assert db.calls == []


@pytest.mark.parametrize(
    "non_utc_now",
    [
        datetime(2026, 11, 20, 17, 0, 0, tzinfo=VN_TZ),
        datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=5))),
        datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=-5))),
    ],
)
def test_now_rejects_non_zero_utc_offset_before_sql(models: Any, non_utc_now: datetime) -> None:
    bind(models)
    db = ScriptedSession([])
    with pytest.raises(ValueError, match="now must have UTC timezone"):
        service.list_recommendable_activities(db, non_utc_now)
    assert db.calls == []


# --- Part 2: Query Builder Compilation in search.py -------------------------------------------


def test_select_recommendable_activities_sql_compilation(models: Any) -> None:
    stmt = _select_recommendable_activities(models, FIXED_NOW).options(
        defer(models.Activity.embedding)
    )
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql_str = str(compiled)

    # Status must be published
    assert "activities.status = %(status_1)s" in sql_str
    assert compiled.params["status_1"] == "published"

    # End at must be > now OR NULL
    assert "activities.end_at > %(end_at_1)s" in sql_str
    assert "activities.end_at IS NULL" in sql_str
    assert compiled.params["end_at_1"] == FIXED_NOW

    # Ordering must be start_at ASC NULLS LAST, id ASC
    assert "ORDER BY activities.start_at ASC NULLS LAST, activities.id ASC" in sql_str

    # Must NOT have LIMIT or OFFSET
    assert "LIMIT" not in sql_str
    assert "OFFSET" not in sql_str

    # Must NOT have registration deadline predicate or filters on campus/tags/format in WHERE
    where_clause = sql_str.split("WHERE", 1)[1]
    assert "activities.registration_deadline" not in where_clause
    assert "activities.campus_code" not in where_clause
    assert "activities.tags" not in where_clause
    assert "activities.format" not in where_clause

    # Embedding must be completely absent from compiled SELECT SQL
    assert "embedding" not in sql_str

    # Must NOT join sessions, views, or sources
    assert "JOIN" not in sql_str


def test_select_recommendable_activities_validates_inputs(models: Any) -> None:
    with pytest.raises(TypeError, match="models must be a _CatalogModelsBundle"):
        _select_recommendable_activities("not-models", FIXED_NOW)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="now must be a datetime"):
        _select_recommendable_activities(models, "not-a-datetime")  # type: ignore[arg-type]

    naive = datetime(2026, 11, 20, 10, 0, 0)
    with pytest.raises(ValueError, match="now must be timezone-aware UTC"):
        _select_recommendable_activities(models, naive)

    non_utc = datetime(2026, 11, 20, 17, 0, 0, tzinfo=VN_TZ)
    with pytest.raises(ValueError, match="now must have UTC timezone"):
        _select_recommendable_activities(models, non_utc)


# --- Part 3: Production WHERE AST Truth Table & Mutation Witnesses ----------------------------


@pytest.mark.parametrize(
    "status",
    [
        ActivityStatus.PUBLISHED,
        ActivityStatus.CANCELLED,
        ActivityStatus.PENDING_CONFIRMATION,
        ActivityStatus.REJECTED,
        "draft",
    ],
)
@pytest.mark.parametrize(
    ("end_delta", "is_none"),
    [
        (timedelta(hours=1), False),  # future
        (None, True),  # unknown / None
        (timedelta(0), False),  # exact equality (now)
        (timedelta(hours=-1), False),  # past
    ],
)
def test_where_ast_truth_table_all_combinations(
    models: Any,
    status: Any,
    end_delta: timedelta | None,
    is_none: bool,
) -> None:
    """Evaluate actual production WHERE AST using 3-valued SQL logic across all statuses x ends."""
    stmt = _select_recommendable_activities(models, FIXED_NOW)
    clause = stmt.whereclause
    assert clause is not None

    end_at = None if is_none else FIXED_NOW + end_delta  # type: ignore[operator]
    status_str = status.value if hasattr(status, "value") else status
    row = {"status": status_str, "end_at": end_at}

    eval_result = _eval_sql_ast(clause, row)
    # WHERE accepts only rows where expression evaluates to True
    admitted = eval_result is True

    # Expected: only published status AND (future end_at OR None end_at)
    expected_admitted = status == ActivityStatus.PUBLISHED and (is_none or end_at > FIXED_NOW)
    assert admitted == expected_admitted, (
        f"WHERE truth table failed for status={status_str}, end_at={end_at}: "
        f"got {admitted}, expected {expected_admitted} (raw eval: {eval_result})"
    )


def test_mutation_witness_detects_outer_or_mutant(models: Any) -> None:
    """Witness proving that an in-memory outer AND->OR mutation fails truth-table assertions."""
    act = models.Activity
    # Mutant: outer AND replaced with OR (as reproduced in Codex review)
    mutant_clause = or_(
        act.status == ActivityStatus.PUBLISHED.value,
        or_(act.end_at > FIXED_NOW, act.end_at.is_(None)),
    )

    # 1. Cancelled activity with future end: correctly excluded by production, but admitted by mutant!
    cancelled_future_row = {"status": "cancelled", "end_at": FIXED_NOW + timedelta(hours=1)}
    mutant_eval_1 = _eval_sql_ast(mutant_clause, cancelled_future_row)
    assert mutant_eval_1 is True, "Mutant must erroneously admit cancelled future activity"

    # Production clause correctly rejects this row:
    prod_stmt = _select_recommendable_activities(models, FIXED_NOW)
    assert _eval_sql_ast(prod_stmt.whereclause, cancelled_future_row) is False

    # 2. Published activity in past: correctly excluded by production, but admitted by mutant!
    published_past_row = {"status": "published", "end_at": FIXED_NOW - timedelta(hours=1)}
    mutant_eval_2 = _eval_sql_ast(mutant_clause, published_past_row)
    assert mutant_eval_2 is True, "Mutant must erroneously admit published past activity"

    assert _eval_sql_ast(prod_stmt.whereclause, published_past_row) is False


def test_mutation_witness_detects_missing_status_or_end_predicates(models: Any) -> None:
    """Witness proving that missing status or missing end predicate fails truth-table assertions."""
    act = models.Activity

    # Mutant A: missing status predicate entirely
    mutant_no_status = or_(act.end_at > FIXED_NOW, act.end_at.is_(None))
    cancelled_future_row = {"status": "cancelled", "end_at": FIXED_NOW + timedelta(hours=1)}
    assert _eval_sql_ast(mutant_no_status, cancelled_future_row) is True

    # Mutant B: missing end predicate entirely
    mutant_no_end = act.status == ActivityStatus.PUBLISHED.value
    published_past_row = {"status": "published", "end_at": FIXED_NOW - timedelta(hours=1)}
    assert _eval_sql_ast(mutant_no_end, published_past_row) is True


# --- Part 4: Happy Path Execution & Result Projection -----------------------------------------


def test_list_recommendable_activities_happy_path_without_view(models: Any) -> None:
    bind(models, view=False)

    aid1 = uuid4()
    aid2 = uuid4()
    aid3 = uuid4()
    aid4 = uuid4()

    # 1. Ongoing activity (started in past, ends in future)
    row1 = fixtures._make_valid_orm_activity(
        models,
        id=aid1,
        title="Ongoing Seminar",
        start_at=FIXED_NOW - timedelta(hours=2),
        start_has_time=True,
        end_at=FIXED_NOW + timedelta(hours=3),
        status="published",
    )
    # 2. Future activity (starts in future, ends in future)
    row2 = fixtures._make_valid_orm_activity(
        models,
        id=aid2,
        title="Future Workshop",
        start_at=FIXED_NOW + timedelta(days=2),
        start_has_time=True,
        end_at=FIXED_NOW + timedelta(days=3),
        status="published",
    )
    # 3. Date-only start activity
    row3 = fixtures._make_valid_orm_activity(
        models,
        id=aid3,
        title="Date-Only Activity",
        start_at=fixtures.VALID_VN_DATE_ONLY_UTC + timedelta(days=7),
        start_has_time=False,
        end_at=FIXED_NOW + timedelta(days=10),
        status="published",
    )
    # 4. Unknown start activity (start_at=None, end_at known)
    row4 = fixtures._make_valid_orm_activity(
        models,
        id=aid4,
        title="Unknown Start Activity",
        start_at=None,
        start_has_time=False,
        end_at=FIXED_NOW + timedelta(days=15),
        status="published",
    )

    parent_rows = [row1, row2, row3, row4]

    # Sessions
    sess1_1 = fixtures._make_valid_orm_session(models, aid1, position=1, label="S1")
    sess1_2 = fixtures._make_valid_orm_session(models, aid1, position=2, label="S2")
    sess2_1 = fixtures._make_valid_orm_session(models, aid2, position=1, label="S3")
    session_rows = [sess1_1, sess1_2, sess2_1]

    # Source URLs (with duplicates)
    url_rows = [
        (aid1, "https://example.edu.vn/link1"),
        (aid1, "https://example.edu.vn/link1"),  # Duplicate preserved
        (aid2, "https://example.edu.vn/link2"),
    ]

    # ScriptedSession with exactly 3 steps: parent, sessions, source URLs
    db = ScriptedSession(
        [
            ("scalars", parent_rows),
            ("scalars", session_rows),
            ("execute", url_rows),
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)

    # Exactly 3 statements executed
    assert len(db.calls) == 3
    assert len(results) == 4
    assert all(isinstance(r, ActivityDTO) for r in results)

    # Assert embedding column was absent in actual executed parent SELECT
    parent_sql = db.calls[0][2]
    assert "activities.embedding" not in parent_sql

    # Preserves order
    assert [r.id for r in results] == [aid1, aid2, aid3, aid4]

    # Check sessions attached
    assert len(results[0].sessions) == 2
    assert results[0].sessions[0].label == "S1"
    assert results[0].sessions[1].label == "S2"
    assert len(results[1].sessions) == 1
    assert results[1].sessions[0].label == "S3"
    assert len(results[2].sessions) == 0
    assert len(results[3].sessions) == 0

    # Check URLs attached
    assert results[0].source_urls == [
        "https://example.edu.vn/link1",
        "https://example.edu.vn/link1",
    ]
    assert results[1].source_urls == ["https://example.edu.vn/link2"]
    assert results[2].source_urls == []
    assert results[3].source_urls == []

    # Check overall_basis is None without view
    assert all(r.overall_basis is None for r in results)


def test_list_recommendable_activities_detached_dto_independence(models: Any) -> None:
    """Mutating returned DTO nested lists does not alter internal state or other DTOs."""
    bind(models, view=False)
    aid = uuid4()
    row = fixtures._make_valid_orm_activity(
        models,
        id=aid,
        end_at=FIXED_NOW + timedelta(days=1),
        status="published",
    )
    sess = fixtures._make_valid_orm_session(models, aid, position=1, label="Original")
    urls = [(aid, "https://example.edu.vn/link")]

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", [sess]),
            ("execute", urls),
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)
    dto = results[0]

    # Mutate sessions list on DTO
    dto.sessions.append(
        SessionDTO(
            id=uuid4(),
            label="Injected",
            start_at=None,
            start_has_time=False,
            end_at=None,
            location_text=None,
            campus_code=None,
        )
    )
    assert len(dto.sessions) == 2

    # Mutate source_urls list on DTO
    dto.source_urls.append("https://injected.com")
    assert len(dto.source_urls) == 2

    # Second call returns fresh detached lists
    db2 = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", [sess]),
            ("execute", urls),
        ]
    )
    results2 = service.list_recommendable_activities(db2, FIXED_NOW)
    assert len(results2[0].sessions) == 1
    assert results2[0].sessions[0].label == "Original"
    assert results2[0].source_urls == ["https://example.edu.vn/link"]


def test_list_recommendable_activities_with_m5_view(models: Any) -> None:
    bind(models, view=True)

    aid1 = uuid4()
    aid2 = uuid4()
    aid3 = uuid4()

    row1 = fixtures._make_valid_orm_activity(
        models,
        id=aid1,
        title="Act 1",
        start_at=FIXED_NOW + timedelta(days=1),
        end_at=FIXED_NOW + timedelta(days=2),
        status="published",
    )
    row2 = fixtures._make_valid_orm_activity(
        models,
        id=aid2,
        title="Act 2",
        start_at=FIXED_NOW + timedelta(days=3),
        end_at=FIXED_NOW + timedelta(days=4),
        status="published",
    )
    # Act 3 has no evaluation in view
    row3 = fixtures._make_valid_orm_activity(
        models,
        id=aid3,
        title="Act 3 (No Evaluation)",
        start_at=FIXED_NOW + timedelta(days=5),
        end_at=FIXED_NOW + timedelta(days=6),
        status="published",
    )

    db = ScriptedSession(
        [
            ("scalars", [row1, row2, row3]),
            ("scalars", []),  # sessions
            ("execute", []),  # urls
            ("execute", [(aid1, "explicit"), (aid2, "estimated")]),  # view (aid3 omitted)
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)

    # Exactly 4 statements executed
    assert len(db.calls) == 4
    assert len(results) == 3
    assert results[0].overall_basis == OverallBasis.EXPLICIT
    assert results[1].overall_basis == OverallBasis.ESTIMATED
    # Verified: returned no-evaluation basis is None with view enabled
    assert results[2].overall_basis is None


def test_list_recommendable_activities_empty_results_executes_one_query(models: Any) -> None:
    bind(models, view=True)
    db = ScriptedSession([("scalars", [])])

    results = service.list_recommendable_activities(db, FIXED_NOW)

    assert results == []
    assert len(db.calls) == 1  # 0 child/view queries


# --- Part 5: Unknown end time ---------------------------------------------------------------


def test_published_missing_end_is_returned_with_known_end(models: Any) -> None:
    bind(models, view=True)
    unknown_end = fixtures._make_valid_orm_activity(
        models,
        start_at=FIXED_NOW - timedelta(days=1),
        start_has_time=True,
        end_at=None,
        status="published",
    )
    known_end = fixtures._make_valid_orm_activity(
        models,
        start_at=FIXED_NOW + timedelta(days=1),
        start_has_time=True,
        end_at=FIXED_NOW + timedelta(days=2),
        status="published",
    )
    db = ScriptedSession(
        [("scalars", [unknown_end, known_end]), ("scalars", []), ("execute", []), ("execute", [])]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)

    assert [(row.id, row.end_at) for row in results] == [
        (unknown_end.id, None),
        (known_end.id, known_end.end_at),
    ]
    assert len(db.calls) == 4


def test_cancelled_missing_end_is_excluded(models: Any) -> None:
    bind(models, view=False)

    aid_cancelled = uuid4()
    aid_eligible = uuid4()

    # Cancelled activity with end_at=None (present in identity map / returned)
    row_cancelled = fixtures._make_valid_orm_activity(
        models,
        id=aid_cancelled,
        title="Cancelled Act",
        start_at=FIXED_NOW + timedelta(days=1),
        end_at=None,
        status="cancelled",
    )
    # Published activity with known end_at
    row_eligible = fixtures._make_valid_orm_activity(
        models,
        id=aid_eligible,
        title="Eligible Act",
        start_at=FIXED_NOW + timedelta(days=2),
        end_at=FIXED_NOW + timedelta(days=3),
        status="published",
    )

    db = ScriptedSession(
        [
            ("scalars", [row_cancelled, row_eligible]),
            ("scalars", []),
            ("execute", []),
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)

    assert len(results) == 1
    assert results[0].id == aid_eligible


# --- Part 6: Stale Identity-Map Filtering & Boundary Checks -----------------------------------


@pytest.mark.parametrize(
    "non_published_status",
    [
        ActivityStatus.CANCELLED,
        ActivityStatus.PENDING_CONFIRMATION,
        ActivityStatus.REJECTED,
        "draft",
    ],
)
def test_identity_map_stale_status_is_filtered_out(models: Any, non_published_status: Any) -> None:
    bind(models)

    aid_stale = uuid4()
    aid_good = uuid4()

    row_stale = fixtures._make_valid_orm_activity(
        models,
        id=aid_stale,
        status=non_published_status,
        end_at=FIXED_NOW + timedelta(days=1),
    )
    row_good = fixtures._make_valid_orm_activity(
        models,
        id=aid_good,
        status="published",
        end_at=FIXED_NOW + timedelta(days=1),
    )

    db = ScriptedSession(
        [
            ("scalars", [row_stale, row_good]),
            ("scalars", []),
            ("execute", []),
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)
    assert len(results) == 1
    assert results[0].id == aid_good


@pytest.mark.parametrize(
    "ended_delta",
    [
        timedelta(0),  # Exact equality (end_at == now) is excluded
        timedelta(seconds=-1),  # Past
        timedelta(days=-5),  # Long past
    ],
)
def test_identity_map_definitely_ended_is_filtered_out(models: Any, ended_delta: timedelta) -> None:
    bind(models)

    aid_ended = uuid4()
    aid_good = uuid4()

    row_ended = fixtures._make_valid_orm_activity(
        models,
        id=aid_ended,
        status="published",
        end_at=FIXED_NOW + ended_delta,
    )
    row_good = fixtures._make_valid_orm_activity(
        models,
        id=aid_good,
        status="published",
        end_at=FIXED_NOW + timedelta(seconds=1),  # Barely in future
    )

    db = ScriptedSession(
        [
            ("scalars", [row_ended, row_good]),
            ("scalars", []),
            ("execute", []),
        ]
    )

    results = service.list_recommendable_activities(db, FIXED_NOW)
    assert len(results) == 1
    assert results[0].id == aid_good


def test_identity_map_all_stale_filtered_out_returns_empty_without_child_queries(
    models: Any,
) -> None:
    bind(models)

    row_cancelled = fixtures._make_valid_orm_activity(
        models,
        status="cancelled",
        end_at=FIXED_NOW + timedelta(days=1),
    )
    row_ended = fixtures._make_valid_orm_activity(
        models,
        status="published",
        end_at=FIXED_NOW - timedelta(days=1),
    )

    db = ScriptedSession([("scalars", [row_cancelled, row_ended])])

    results = service.list_recommendable_activities(db, FIXED_NOW)
    assert results == []
    assert len(db.calls) == 1  # 0 child queries


# --- Part 7: Scope, Loadedness, Error Propagation & Integrity Guards -------------------------


@pytest.mark.parametrize("unloaded_attr", ["id", "status", "end_at"])
def test_real_sqlalchemy_session_expiration_guard_with_do_orm_execute(
    models: Any,
    unloaded_attr: str,
) -> None:
    """Real Session expiration: unloaded id/status/end_at fails without triggering do_orm_execute."""
    bind(models)
    session = Session()

    # Guard: if do_orm_execute is triggered, fail immediately
    @event.listens_for(session, "do_orm_execute")
    def do_orm_execute_guard(orm_execute_state: Any) -> None:
        raise AssertionError(
            f"Unexpected do_orm_execute SQL execution triggered: {orm_execute_state}"
        )

    act = fixtures._make_valid_orm_activity(
        models,
        status="published",
        end_at=FIXED_NOW + timedelta(days=1),
    )
    # Register instance state key as persistent in session identity map
    state = sa_inspect(act)
    state.key = (type(act), (act.id,), None)
    session.identity_map.add(state)

    # Real SQLAlchemy expiration of the specific attribute
    session.expire(act, [unloaded_attr])
    assert unloaded_attr in state.unloaded

    # Scripted parent query return
    session.scalars = lambda stmt: ScriptedRows([act])  # type: ignore[assignment]

    with pytest.raises(ValueError, match=f"Projection requires loaded attributes: {unloaded_attr}"):
        service.list_recommendable_activities(session, FIXED_NOW)


@pytest.mark.parametrize("bad_id", [123, "not-a-uuid", None, True])
def test_invalid_parent_id_fails_before_child_queries(models: Any, bad_id: Any) -> None:
    bind(models)
    row = fixtures._make_valid_orm_activity(models, end_at=FIXED_NOW + timedelta(days=1))
    row.id = bad_id

    db = ScriptedSession([("scalars", [row])])
    with pytest.raises(TypeError, match="Activity id must be a UUID"):
        service.list_recommendable_activities(db, FIXED_NOW)
    assert len(db.calls) == 1  # 0 child queries


@pytest.mark.parametrize(
    ("bad_end_at", "err_type", "match_str"),
    [
        (12345, TypeError, "Activity end_at must be a datetime or None"),
        ("2026-11-25T10:00:00Z", TypeError, "Activity end_at must be a datetime or None"),
        (True, TypeError, "Activity end_at must be a datetime or None"),
        (datetime(2026, 11, 25, 10, 0, 0), ValueError, "timezone-aware UTC"),
    ],
)
def test_invalid_loaded_end_at_timestamp_fails_before_child_queries(
    models: Any,
    bad_end_at: Any,
    err_type: type[Exception],
    match_str: str,
) -> None:
    bind(models)
    row = fixtures._make_valid_orm_activity(models, status="published", end_at=bad_end_at)

    db = ScriptedSession([("scalars", [row])])
    with pytest.raises(err_type, match=match_str):
        service.list_recommendable_activities(db, FIXED_NOW)
    assert len(db.calls) == 1  # 0 child queries


def test_aware_non_utc_loaded_end_at_normalizes_to_utc(models: Any) -> None:
    bind(models)
    vn_start = (FIXED_NOW + timedelta(hours=1)).astimezone(VN_TZ)
    vn_end = (FIXED_NOW + timedelta(hours=3)).astimezone(VN_TZ)
    row = fixtures._make_valid_orm_activity(
        models, status="published", start_at=vn_start, end_at=vn_end
    )

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", []),
            ("execute", []),
        ]
    )
    items = service.list_recommendable_activities(db, FIXED_NOW)
    assert len(items) == 1
    assert items[0].end_at == FIXED_NOW + timedelta(hours=3)
    assert items[0].end_at is not None and items[0].end_at.utcoffset() == timedelta(0)


def test_duplicate_parent_id_raises_value_error(models: Any) -> None:
    bind(models)

    aid = uuid4()
    row1 = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))
    row2 = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))

    db = ScriptedSession([("scalars", [row1, row2])])

    with pytest.raises(ValueError, match="Duplicate activity ID in result"):
        service.list_recommendable_activities(db, FIXED_NOW)
    assert len(db.calls) == 1


def test_session_outside_visible_scope_raises_value_error(models: Any) -> None:
    bind(models)

    aid = uuid4()
    foreign_aid = uuid4()
    row = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))
    bad_session = fixtures._make_valid_orm_session(models, activity_id=foreign_aid)

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", [bad_session]),
        ]
    )

    with pytest.raises(ValueError, match="Session result is outside the visible activity scope"):
        service.list_recommendable_activities(db, FIXED_NOW)


def test_source_url_outside_visible_scope_raises_value_error(models: Any) -> None:
    bind(models)

    aid = uuid4()
    foreign_aid = uuid4()
    row = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", [(foreign_aid, "https://example.edu.vn/bad")]),
        ]
    )

    with pytest.raises(ValueError, match="Source URL result is outside the visible activity scope"):
        service.list_recommendable_activities(db, FIXED_NOW)


def test_conflicting_overall_basis_raises_value_error(models: Any) -> None:
    bind(models, view=True)

    aid = uuid4()
    row = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", []),
            ("execute", [(aid, "explicit"), (aid, "estimated")]),  # Conflicting view rows
        ]
    )

    with pytest.raises(ValueError, match="Conflicting overall basis values for one activity"):
        service.list_recommendable_activities(db, FIXED_NOW)


@pytest.mark.parametrize("fail_step", [1, 2, 3, 4])
def test_database_driver_errors_propagate_unchanged(models: Any, fail_step: int) -> None:
    """Any database exception during parent or child queries propagates without mask or commit."""
    bind(models, view=True)
    aid = uuid4()
    row = fixtures._make_valid_orm_activity(models, id=aid, end_at=FIXED_NOW + timedelta(days=1))

    db = ScriptedSession(
        [
            ("scalars", [row]),
            ("scalars", []),
            ("execute", []),
            ("execute", []),
        ],
        fail_at=fail_step,
        error=CustomDBError(f"Simulated DB error at step {fail_step}"),
    )

    with pytest.raises(CustomDBError, match=f"Simulated DB error at step {fail_step}"):
        service.list_recommendable_activities(db, FIXED_NOW)
