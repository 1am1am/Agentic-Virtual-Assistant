"""Search API orchestration, query compilation, SQL AST, and scoped pagination tests.

Contract: docs/03 §4.4 | Database: docs/02 §4.4, §4.6 | Module: M06 §7
IO-24 (Page pagination), IO-31 (aware UTC), IO-44 (transaction boundaries).
"""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

from app.contracts.activity import ActivitySearchQuery, ActivitySummaryDTO
from app.contracts.common import Page
from app.contracts.enums import (
    ActivityFormat,
    ActivityTag,
    DRLBasis,
    OverallBasis,
)
from app.modules.catalog import service
from tests.unit.catalog import test_read_projection as fixtures

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
FIXED_NOW = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)


class SimulatedNotFound(Exception):
    message_vi = "Không tìm thấy hoạt động"
    code = "NOT_FOUND"


class SimulatedValidation(Exception):
    def __init__(self, message_vi: str, details: dict[str, str] | None = None) -> None:
        self.message_vi = message_vi
        self.details = details or {}
        super().__init__(message_vi)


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
            f"Search API attempted a non-SELECT statement: {type(stmt)}"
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
        raise AssertionError("Search API committed the caller transaction")

    def flush(self) -> None:
        raise AssertionError("Search API explicitly flushed the caller transaction")


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_mutation_io", None)
    return fixtures.orm_bundle.__wrapped__()


def bind_search(
    models: Any,
    *,
    view: bool = False,
    now_fn: Any = lambda: FIXED_NOW,
    validation_error_factory: Any = SimulatedValidation,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
    error_factory: Any = SimulatedNotFound,
) -> Any:
    return service._bind_catalog_reads(
        models,
        not_found_error_factory=error_factory,
        use_drl_filter_view=view,
        now_fn=now_fn,
        validation_error_factory=validation_error_factory,
        drl_filter_mode=drl_filter_mode,
    )


# --- 1. Public Signature and Exports ---------------------------------------------------------


def test_public_search_signature_and_exports() -> None:
    assert "search_activities" in service.__all__
    sig = inspect.signature(service.search_activities)
    assert list(sig.parameters) == ["db", "query"]
    assert sig.parameters["db"].default is inspect.Parameter.empty
    assert sig.parameters["query"].default is inspect.Parameter.empty
    assert sig.return_annotation in (Page[ActivitySummaryDTO], "Page[ActivitySummaryDTO]")


# --- 2. Unbound Runtime & Clock Preconditions ------------------------------------------------


def test_unbound_runtime_fails_closed(models: Any) -> None:
    db = ScriptedSession([])
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        service.search_activities(db, ActivitySearchQuery())
    assert db.calls == []


def test_unbound_clock_fails_closed(models: Any) -> None:
    service._bind_catalog_reads(
        models,
        not_found_error_factory=SimulatedNotFound,
        use_drl_filter_view=False,
        now_fn=None,
        validation_error_factory=SimulatedValidation,
    )
    db = ScriptedSession([])
    with pytest.raises(RuntimeError, match="clock.*not configured"):
        service.search_activities(db, ActivitySearchQuery())
    assert db.calls == []


def test_naive_or_non_utc_clock_rejected(models: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # Naive datetime
    bind_search(models, now_fn=lambda: datetime(2026, 11, 20, 10, 0, 0))
    db = ScriptedSession([])
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        service.search_activities(db, ActivitySearchQuery())

    # Non-UTC timezone (e.g. Asia/Ho_Chi_Minh offset +7)
    monkeypatch.setattr(service, "_read_runtime", None)
    bind_search(models, now_fn=lambda: datetime(2026, 11, 20, 17, 0, 0, tzinfo=VN_TZ))
    with pytest.raises(ValueError, match="UTC timezone"):
        service.search_activities(db, ActivitySearchQuery())
    assert db.calls == []


# --- 3. Query Input Validation Before SQL ----------------------------------------------------


def test_query_must_be_activity_search_query_instance(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])
    with pytest.raises(TypeError, match="ActivitySearchQuery instance"):
        service.search_activities(db, {"page": 1})  # type: ignore[arg-type]
    assert db.calls == []


@pytest.mark.parametrize("bad_page", [0, -1, -99])
def test_invalid_page_raises_validation_error_before_sql(models: Any, bad_page: int) -> None:
    bind_search(models)
    db = ScriptedSession([])
    query = ActivitySearchQuery(page=bad_page)
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query)
    assert "page" in exc_info.value.details
    assert db.calls == []


@pytest.mark.parametrize("bad_page_size", [0, -1, -20])
def test_invalid_page_size_raises_validation_error_before_sql(
    models: Any, bad_page_size: int
) -> None:
    bind_search(models)
    db = ScriptedSession([])
    query = ActivitySearchQuery(page_size=bad_page_size)
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query)
    assert "page_size" in exc_info.value.details
    assert db.calls == []


def test_page_offset_overflow_raises_validation_error_before_sql(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])

    class OverflowInt(int):
        def __mul__(self, other: Any) -> Any:
            raise OverflowError("offset overflow")

        def __rmul__(self, other: Any) -> Any:
            raise OverflowError("offset overflow")

    query = ActivitySearchQuery.model_construct(page=5, page_size=OverflowInt(10))
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query)
    assert "page" in exc_info.value.details
    assert db.calls == []


def test_datetime_passed_as_date_raises_validation_error_before_sql(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])
    # Passing datetime where date is expected
    bad_datetime = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    query_from = ActivitySearchQuery.model_construct(date_from=bad_datetime)
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query_from)
    assert "date_from" in exc_info.value.details

    query_to = ActivitySearchQuery.model_construct(date_to=bad_datetime)
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query_to)
    assert "date_to" in exc_info.value.details
    assert db.calls == []


def test_reversed_dates_raises_validation_error_before_sql(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])
    query = ActivitySearchQuery(date_from=date(2026, 11, 25), date_to=date(2026, 11, 20))
    with pytest.raises(SimulatedValidation) as exc_info:
        service.search_activities(db, query)
    assert "date_from" in exc_info.value.details
    assert "không được sau ngày kết thúc" in exc_info.value.message_vi
    assert db.calls == []


# --- 4. SQL Compilation: Status, Wildcards, Formats, Campus, Tags -----------------------------


def test_status_visibility_sql_ast(models: Any) -> None:
    bind_search(models)
    # include_cancelled=False (default)
    db1 = ScriptedSession([("scalars", [0])])
    service.search_activities(db1, ActivitySearchQuery(include_cancelled=False))
    sql1 = db1.calls[0][2]
    params1 = db1.calls[0][3]
    assert "activities.status = " in sql1 or "activities.status IN " in sql1
    assert "published" in params1.values()
    assert "cancelled" not in params1.values()

    # include_cancelled=True
    db2 = ScriptedSession([("scalars", [0])])
    service.search_activities(db2, ActivitySearchQuery(include_cancelled=True))
    sql2 = db2.calls[0][2]
    params2 = db2.calls[0][3]
    assert "activities.status IN " in sql2
    status_vals = (
        params2["status_1"] if isinstance(params2.get("status_1"), list) else list(params2.values())
    )
    assert "published" in status_vals
    assert "cancelled" in status_vals
    # Never includes pending_confirmation, draft, or rejected
    assert "pending_confirmation" not in status_vals
    assert "draft" not in status_vals
    assert "rejected" not in status_vals


def test_text_search_ilike_and_wildcard_escaping(models: Any) -> None:
    bind_search(models)

    # None text and blank whitespace text add no text predicates
    db_blank = ScriptedSession([("scalars", [0])])
    service.search_activities(db_blank, ActivitySearchQuery(text="   \t\n  "))
    assert "ILIKE" not in db_blank.calls[0][2]

    # Literal substring with wildcards %, _, \
    db_wild = ScriptedSession([("scalars", [0])])
    service.search_activities(db_wild, ActivitySearchQuery(text=r"100%_hoạt\động"))
    sql = db_wild.calls[0][2]
    params = db_wild.calls[0][3]
    assert "activities.title ILIKE" in sql
    assert "activities.summary ILIKE" in sql
    assert "activities.organizer ILIKE" in sql
    assert "ESCAPE '\\'" in sql
    # Pattern should be %100\%\_hoạt\\động% for all 3 fields
    matched_patterns = [val for val in params.values() if isinstance(val, str) and "hoạt" in val]
    assert len(matched_patterns) == 3
    assert all(val == r"%100\%\_hoạt\\động%" for val in matched_patterns)
    # The folded branch sees the same literal wildcards, maps đ, and strips accents.
    for field in ("title", "summary", "organizer"):
        assert f"translate(normalize(activities.{field}, NFD)" in sql
    assert sum(value == r"%100\%\_hoat\\dong%" for value in params.values()) == 3


def test_dimension_filters_sql_ast(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([("scalars", [0])])
    query = ActivitySearchQuery(
        formats=[ActivityFormat.ONLINE, ActivityFormat.OFFLINE],
        campus_codes=["CS1", "CS2"],
        tags=[ActivityTag.COMMUNITY_SERVICE, ActivityTag.ACADEMIC_SEMINAR],
    )
    service.search_activities(db, query)
    sql = db.calls[0][2]
    params = db.calls[0][3]
    assert "activities.format IN " in sql
    assert "activities.campus_code IN " in sql
    assert "activities.tags && " in sql
    format_vals = params.get("format_1", [])
    assert "online" in format_vals
    assert "offline" in format_vals
    campus_vals = params.get("campus_code_1", [])
    assert "CS1" in campus_vals
    assert "CS2" in campus_vals


# --- 5. Date Boundaries: Local VN -> UTC, Leap Year, date.max --------------------------------


def test_local_vn_date_boundaries_to_utc(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([("scalars", [0])])
    query = ActivitySearchQuery(date_from=date(2026, 11, 20), date_to=date(2026, 11, 20))
    service.search_activities(db, query)
    sql = db.calls[0][2]
    params = db.calls[0][3]
    assert "activities.start_at >= " in sql
    assert "activities.start_at < " in sql
    # VN 2026-11-20 00:00:00 is UTC 2026-11-19 17:00:00
    expected_lower = datetime(2026, 11, 19, 17, 0, 0, tzinfo=UTC)
    # VN 2026-11-21 00:00:00 (next day midnight) is UTC 2026-11-20 17:00:00
    expected_upper = datetime(2026, 11, 20, 17, 0, 0, tzinfo=UTC)
    assert expected_lower in params.values()
    assert expected_upper in params.values()


def test_leap_year_date_boundary(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([("scalars", [0])])
    query = ActivitySearchQuery(date_from=date(2024, 2, 29), date_to=date(2024, 2, 29))
    service.search_activities(db, query)
    params = db.calls[0][3]
    expected_lower = datetime(2024, 2, 28, 17, 0, 0, tzinfo=UTC)
    expected_upper = datetime(2024, 2, 29, 17, 0, 0, tzinfo=UTC)
    assert expected_lower in params.values()
    assert expected_upper in params.values()


def test_date_max_boundary_guard_avoids_overflow(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])
    query = ActivitySearchQuery(date_to=date.max)
    with pytest.raises(SimulatedValidation) as error:
        service.search_activities(db, query)
    assert "date_to" in error.value.details
    assert db.calls == []


def test_minimum_vn_start_date_rejects_utc_underflow_before_sql(models: Any) -> None:
    bind_search(models)
    db = ScriptedSession([])
    with pytest.raises(SimulatedValidation) as error:
        service.search_activities(db, ActivitySearchQuery(date_from=date.min))
    assert "date_from" in error.value.details
    assert db.calls == []


@pytest.mark.parametrize(
    "query",
    [ActivitySearchQuery(page=2**63 + 1, page_size=1), ActivitySearchQuery(page_size=2**63)],
)
def test_real_python_integers_cannot_overflow_postgres_pagination(
    models: Any, query: ActivitySearchQuery
) -> None:
    bind_search(models)
    db = ScriptedSession([])
    with pytest.raises(SimulatedValidation):
        service.search_activities(db, query)
    assert db.calls == []


@pytest.mark.parametrize("count", [None, -1, True, "1", 1.5])
def test_invalid_search_count_is_not_silently_an_empty_page(models: Any, count: Any) -> None:
    bind_search(models)
    db = ScriptedSession([("scalars", [] if count is None else [count])])
    with pytest.raises(ValueError, match="COUNT"):
        service.search_activities(db, ActivitySearchQuery())
    assert len(db.calls) == 1


def test_search_rejects_unloaded_id_before_attribute_access_or_view_query(models: Any) -> None:
    from sqlalchemy.orm import make_transient_to_detached

    bind_search(models, view=True)
    row = fixtures._make_valid_orm_activity(models, status="published")
    make_transient_to_detached(row)
    row.__dict__.pop("id")
    db = ScriptedSession([("scalars", [1]), ("scalars", [row])])
    with pytest.raises(ValueError, match="loaded attributes: id"):
        service.search_activities(db, ActivitySearchQuery())
    assert len(db.calls) == 2


# --- 6. Time Filters: Past Hiding and Registration Deadline ----------------------------------


def test_past_hiding_semantics(models: Any) -> None:
    bind_search(models, now_fn=lambda: FIXED_NOW)

    # include_past=False (default): known end <= now is excluded, unknown end is eligible
    db_hide = ScriptedSession([("scalars", [0])])
    service.search_activities(db_hide, ActivitySearchQuery(include_past=False))
    sql_hide = db_hide.calls[0][2]
    params_hide = db_hide.calls[0][3]
    assert "activities.end_at IS NULL OR activities.end_at > " in sql_hide
    assert FIXED_NOW in params_hide.values()

    # include_past=True: past predicate removed entirely
    db_show = ScriptedSession([("scalars", [0])])
    service.search_activities(db_show, ActivitySearchQuery(include_past=True))
    sql_show = db_show.calls[0][2]
    assert "activities.end_at" not in sql_show


def test_registration_open_only_semantics(models: Any) -> None:
    bind_search(models, now_fn=lambda: FIXED_NOW)

    # registration_open_only=True: requires known deadline >= now (unknown deadline excluded)
    db_reg = ScriptedSession([("scalars", [0])])
    service.search_activities(db_reg, ActivitySearchQuery(registration_open_only=True))
    sql_reg = db_reg.calls[0][2]
    params_reg = db_reg.calls[0][3]
    assert (
        "activities.registration_deadline IS NOT NULL AND activities.registration_deadline >= "
        in sql_reg
    )
    assert FIXED_NOW in params_reg.values()

    # registration_open_only=False (default): registration_deadline condition omitted
    db_noreg = ScriptedSession([("scalars", [0])])
    service.search_activities(db_noreg, ActivitySearchQuery(registration_open_only=False))
    assert "activities.registration_deadline" not in db_noreg.calls[0][2]


# --- 7. M5 View Availability & P07 Combined Filter Modes ------------------------------------


def test_m5_view_unavailable_raises_runtime_error_when_drl_filter_requested(models: Any) -> None:
    bind_search(models, view=False)
    db = ScriptedSession([])

    with pytest.raises(RuntimeError, match="M5 activity_drl_filter view is unavailable"):
        service.search_activities(db, ActivitySearchQuery(category_codes=["CTSV"]))

    with pytest.raises(RuntimeError, match="M5 activity_drl_filter view is unavailable"):
        service.search_activities(db, ActivitySearchQuery(bases=[DRLBasis.EXPLICIT]))

    assert db.calls == []


def test_m5_view_unavailable_succeeds_when_no_drl_filters_requested(models: Any) -> None:
    bind_search(models, view=False)
    db = ScriptedSession([("scalars", [0])])
    page = service.search_activities(db, ActivitySearchQuery())
    assert page.total == 0
    assert page.items == []
    assert len(db.calls) == 1
    assert "activity_drl_filter" not in db.calls[0][2]


def test_single_drl_filters_need_no_combined_choice(models: Any) -> None:
    bind_search(models, view=True, drl_filter_mode=None)

    # Category alone
    db_cat = ScriptedSession([("scalars", [0])])
    service.search_activities(db_cat, ActivitySearchQuery(category_codes=["CTSV"]))
    sql_cat = db_cat.calls[0][2]
    assert "EXISTS (SELECT 1" in sql_cat
    assert "activity_drl_filter.category_code IN " in sql_cat
    assert "activity_drl_filter.basis IN " not in sql_cat

    # Basis alone
    db_basis = ScriptedSession([("scalars", [0])])
    service.search_activities(db_basis, ActivitySearchQuery(bases=[DRLBasis.EXPLICIT]))
    sql_basis = db_basis.calls[0][2]
    assert "EXISTS (SELECT 1" in sql_basis
    assert "activity_drl_filter.basis IN " in sql_basis
    assert "activity_drl_filter.category_code IN " not in sql_basis


def test_p07_combined_category_and_basis_unconfigured_raises_runtime_error(models: Any) -> None:
    bind_search(models, view=True, drl_filter_mode=None)
    db = ScriptedSession([])
    query = ActivitySearchQuery(category_codes=["CTSV"], bases=[DRLBasis.EXPLICIT])
    with pytest.raises(
        RuntimeError, match="Combined category and basis search filter requires drl_filter_mode"
    ):
        service.search_activities(db, query)
    assert db.calls == []


def test_p07_combined_filter_same_option_vs_independent_options_ast(
    models: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. same_option mode: exactly 1 EXISTS clause combining both category_code and basis
    monkeypatch.setattr(service, "_read_runtime", None)
    bind_search(models, view=True, drl_filter_mode="same_option")
    db_same = ScriptedSession([("scalars", [0])])
    query = ActivitySearchQuery(category_codes=["CTSV"], bases=[DRLBasis.EXPLICIT])
    service.search_activities(db_same, query)
    sql_same = db_same.calls[0][2]
    # Exactly one EXISTS keyword in the query
    assert sql_same.count("EXISTS (SELECT 1") == 1
    # Both category_code and basis are in the same WHERE clause
    assert "activity_drl_filter.category_code IN " in sql_same
    assert "activity_drl_filter.basis IN " in sql_same

    # 2. independent_options mode: exactly 2 separate correlated EXISTS clauses
    monkeypatch.setattr(service, "_read_runtime", None)
    bind_search(models, view=True, drl_filter_mode="independent_options")
    db_indep = ScriptedSession([("scalars", [0])])
    service.search_activities(db_indep, query)
    sql_indep = db_indep.calls[0][2]
    # Two distinct correlated EXISTS expressions
    assert sql_indep.count("EXISTS (SELECT 1") == 2


def test_p07_category_a_explicit_category_b_estimated_witness(
    models: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Witness semantic AST difference between same_option and independent_options.

    When an activity provides:
    - Award option 1: Category A, basis 'unknown'
    - Award option 2: Category C, basis 'explicit'
    - Query searches: category_codes=['CAT_A'], bases=[DRLBasis.EXPLICIT].

    Under independent_options:
      Two correlated EXISTS:
      EXISTS(category_code IN ('CAT_A')) AND EXISTS(basis IN ('explicit'))
      Option 1 satisfies the first, Option 2 satisfies the second.

    Under same_option:
      Single correlated EXISTS:
      EXISTS(category_code IN ('CAT_A') AND basis IN ('explicit'))
      Neither option has BOTH.
    """
    query = ActivitySearchQuery(category_codes=["CAT_A"], bases=[DRLBasis.EXPLICIT])

    # same_option AST
    monkeypatch.setattr(service, "_read_runtime", None)
    bind_search(models, view=True, drl_filter_mode="same_option")
    db_same = ScriptedSession([("scalars", [0])])
    service.search_activities(db_same, query)
    sql_same = db_same.calls[0][2]

    # independent_options AST
    monkeypatch.setattr(service, "_read_runtime", None)
    bind_search(models, view=True, drl_filter_mode="independent_options")
    db_indep = ScriptedSession([("scalars", [0])])
    service.search_activities(db_indep, query)
    sql_indep = db_indep.calls[0][2]

    # In same_option, both criteria are within a single EXISTS
    assert sql_same.count("EXISTS (SELECT 1") == 1
    # In independent_options, each filter has its own EXISTS
    assert sql_indep.count("EXISTS (SELECT 1") == 2


# --- 8. Pagination, Execution & Badges Projection --------------------------------------------


def test_empty_results_and_beyond_total_execute_no_view_query(models: Any) -> None:
    bind_search(models, view=True)

    # Empty results (total = 0)
    db_zero = ScriptedSession([("scalars", [0])])
    page_zero = service.search_activities(db_zero, ActivitySearchQuery(page=1, page_size=20))
    assert page_zero.total == 0
    assert page_zero.items == []
    assert len(db_zero.calls) == 1  # Only count query, no items query, no badge query

    # Page beyond total (total = 3, requested page 2 with page_size 10 -> offset 10 >= total 3)
    db_beyond = ScriptedSession([("scalars", [3])])
    page_beyond = service.search_activities(db_beyond, ActivitySearchQuery(page=2, page_size=10))
    assert page_beyond.total == 3
    assert page_beyond.items == []
    assert len(db_beyond.calls) == 1  # Only count query, no items query, no badge query


def test_search_execution_deterministic_ordering_badges_and_projection(models: Any) -> None:
    bind_search(models, view=True)
    row1 = fixtures._make_valid_orm_activity(models, status="published", title="Hoạt động 1")
    row2 = fixtures._make_valid_orm_activity(models, status="published", title="Hoạt động 2")

    # Scripted steps:
    # 1. count query -> total 2
    # 2. items query -> [row1, row2]
    # 3. M5 view badges query -> [(row1.id, "explicit"), (row2.id, "estimated")]
    db = ScriptedSession(
        [
            ("scalars", [2]),
            ("scalars", [row1, row2]),
            (
                "execute",
                [(row1.id, OverallBasis.EXPLICIT.value), (row2.id, OverallBasis.ESTIMATED.value)],
            ),
        ]
    )

    page = service.search_activities(db, ActivitySearchQuery(page=1, page_size=20))
    assert page.total == 2
    assert page.page == 1
    assert page.page_size == 20
    assert len(page.items) == 2

    # Check projection detachment and badges
    item1, item2 = page.items
    assert item1.id == row1.id
    assert item1.title == "Hoạt động 1"
    assert item1.overall_basis == OverallBasis.EXPLICIT
    assert item2.id == row2.id
    assert item2.title == "Hoạt động 2"
    assert item2.overall_basis == OverallBasis.ESTIMATED

    # Verify statement calls: count, items, and exactly 1 bulk view query
    assert len(db.calls) == 3
    count_call = db.calls[0]
    items_call = db.calls[1]
    badge_call = db.calls[2]

    assert count_call[0] == "scalars"
    assert "count(" in count_call[2]
    assert items_call[0] == "scalars"
    assert "ORDER BY activities.start_at ASC NULLS LAST, activities.id ASC" in items_call[2]
    assert "LIMIT" in items_call[2]
    assert "OFFSET" in items_call[2]
    assert badge_call[0] == "execute"
    assert "activity_drl_filter" in badge_call[2]


def test_search_execution_without_view_returns_none_overall_basis(models: Any) -> None:
    bind_search(models, view=False)
    row = fixtures._make_valid_orm_activity(
        models, status="published", title="Hoạt động không có M5"
    )
    db = ScriptedSession(
        [
            ("scalars", [1]),
            ("scalars", [row]),
        ]
    )

    page = service.search_activities(db, ActivitySearchQuery())
    assert page.total == 1
    assert len(page.items) == 1
    assert page.items[0].overall_basis is None
    assert len(db.calls) == 2  # Only count and items query; 0 view queries


def test_stale_identity_map_private_status_raises_value_error(models: Any) -> None:
    bind_search(models)
    # Row returned has status 'pending_confirmation' in identity map
    dirty_row = fixtures._make_valid_orm_activity(models, status="pending_confirmation")
    db = ScriptedSession(
        [
            ("scalars", [1]),
            ("scalars", [dirty_row]),
        ]
    )

    with pytest.raises(ValueError, match="non-searchable status"):
        service.search_activities(db, ActivitySearchQuery())


def test_duplicate_rows_from_db_raises_value_error(models: Any) -> None:
    bind_search(models)
    row = fixtures._make_valid_orm_activity(models, status="published")
    db = ScriptedSession(
        [
            ("scalars", [2]),
            ("scalars", [row, row]),  # Same object twice
        ]
    )

    with pytest.raises(ValueError, match="Duplicate activity rows"):
        service.search_activities(db, ActivitySearchQuery())


def test_driver_errors_propagate_without_commit_or_fallback(models: Any) -> None:
    bind_search(models)
    driver_error = RuntimeError("PostgreSQL connection terminated")

    # Error at count query
    db1 = ScriptedSession([], fail_at=1, error=driver_error)
    with pytest.raises(RuntimeError, match="PostgreSQL connection terminated"):
        service.search_activities(db1, ActivitySearchQuery())

    # Error at items query
    db2 = ScriptedSession([("scalars", [5])], fail_at=2, error=driver_error)
    with pytest.raises(RuntimeError, match="PostgreSQL connection terminated"):
        service.search_activities(db2, ActivitySearchQuery())
