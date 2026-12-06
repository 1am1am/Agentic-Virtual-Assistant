"""Unit tests for public canonical-URL lookup (M6-017).

Tests public find_by_canonical_url and private _select_activities_by_canonical_url:
- Exact public signature and export invariants: (db, url, *, viewer_user_id) -> UUID | None.
- Real PostgreSQL compilation: FROM activities only, EXISTS correlation on activity_source_links,
  projection of activities.id only, bound parameters, deterministic ORDER BY id ASC, LIMIT 2 (no LIMIT 1).
- AST 3-valued truth-table evaluation for read visibility: published/cancelled public;
  pending_confirmation only when viewer is known creator; anonymous never matches NULL creator pending;
  draft/rejected never readable.
- ScriptedSession orchestration: 0 rows -> None, 1 row -> sole UUID, 2 rows (ambiguity) -> None.
- Canonicalization: called exactly once, rejects non-string/empty return, propagates caller/callback errors.
- Type validations: rejects non-string input url, normalizes valid string viewer_user_id, rejects invalid UUID string.
- Platform binding fail-closed: requires both _read_runtime and _source_io.
- Pure query invariant: no clock calls (now_fn never invoked), no commit, no flush, no events.
- Driver error propagation without swallowing or committing.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase

from app.contracts.enums import ActivityStatus
from app.modules.catalog import service
from app.modules.catalog.search import (
    _activity_read_visibility_clause,
    _select_activities_by_canonical_url,
)
from tests.unit.catalog import test_read_projection as fixtures
from tests.unit.catalog.legacy_models import _catalog_models_for, _CatalogModelsBundle
from tests.unit.catalog.test_read_queries import _eval_sql_ast

PG_DIALECT = postgresql.dialect()
FIXED_CLOCK_TIME = datetime(2026, 11, 17, 4, tzinfo=UTC)


class SimulatedNotFound(Exception):
    pass


class ScriptedRows:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = list(rows)

    def all(self) -> list[Any]:
        return list(self.rows)

    def one_or_none(self) -> Any | None:
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None


class ScriptedSession:
    """Record statement compilation; return scripted rows; prohibit mutations."""

    def __init__(
        self, steps: list[tuple[str, list[Any]]], *, fail: Exception | None = None
    ) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[str, Any, str, dict[str, Any]]] = []
        self.fail = fail

    def scalars(self, stmt: Any) -> ScriptedRows:
        assert isinstance(stmt, Select), f"Expected Select statement, got {type(stmt)}"
        compiled = stmt.compile(dialect=PG_DIALECT)
        self.calls.append(("scalars", stmt, str(compiled), compiled.params))
        if self.fail is not None:
            raise self.fail
        expected_method, rows = self.steps.pop(0)
        assert expected_method == "scalars"
        return ScriptedRows(rows)

    def execute(self, stmt: Any) -> ScriptedRows:
        raise AssertionError("find_by_canonical_url must not call execute")

    def commit(self) -> None:
        raise AssertionError("find_by_canonical_url must never commit")

    def flush(self) -> None:
        raise AssertionError("find_by_canonical_url must never flush")

    def rollback(self) -> None:
        raise AssertionError("find_by_canonical_url must never rollback")


@pytest.fixture
def orm_bundle() -> _CatalogModelsBundle:
    """Provide an isolated catalog models bundle."""

    class TestBase(DeclarativeBase):
        pass

    clock = Mock()
    return _catalog_models_for(TestBase, now_fn=clock)


@pytest.fixture
def bound_env(monkeypatch) -> tuple[_CatalogModelsBundle, Mock, Mock]:
    """Configure read_runtime and source_io with tracking mocks."""
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_source_io", None)
    models = fixtures.orm_bundle.__wrapped__()
    service._bind_catalog_reads(
        models,
        not_found_error_factory=SimulatedNotFound,
        use_drl_filter_view=False,
    )
    canonicalizer = Mock(
        side_effect=lambda url: f"https://canonical.example.vn/{url.split('/')[-1]}"
    )
    clock = Mock(return_value=FIXED_CLOCK_TIME)
    service._bind_catalog_source_io(canonicalize_url=canonicalizer, now_fn=clock)
    return models, canonicalizer, clock


# -------------------------------------------------------------------------------------------------
# 1. Public Signature and Export Invariants
# -------------------------------------------------------------------------------------------------


def test_public_signature_and_export_invariants() -> None:
    assert "find_by_canonical_url" in service.__all__
    assert not any(name.startswith("_") for name in service.__all__)

    sig = inspect.signature(service.find_by_canonical_url)
    params = list(sig.parameters.values())

    assert len(params) == 3
    assert params[0].name == "db"
    assert params[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD

    assert params[1].name == "url"
    assert params[1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD

    assert params[2].name == "viewer_user_id"
    assert params[2].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[2].default is inspect.Parameter.empty

    assert sig.return_annotation == "UUID | None"


# -------------------------------------------------------------------------------------------------
# 2. SQL AST Compilation, Constraints, and EXISTS Correlation
# -------------------------------------------------------------------------------------------------


def test_compiled_sql_structure_and_constraints(orm_bundle: _CatalogModelsBundle) -> None:
    canonical_url = "https://canonical.example.vn/act-01"
    viewer_id = uuid4()

    stmt = _select_activities_by_canonical_url(orm_bundle, canonical_url, viewer_id=viewer_id)
    compiled = stmt.compile(dialect=PG_DIALECT)
    sql_text = str(compiled)

    # 1. Outer query FROM activities only (no direct outer JOIN with raw or external tables)
    assert "FROM activities" in sql_text
    assert "FROM raw_announcements" not in sql_text
    assert "FROM users" not in sql_text

    # 2. EXISTS correlation on activity_source_links
    assert "EXISTS (SELECT 1" in sql_text
    assert "FROM activity_source_links" in sql_text
    assert "activity_source_links.activity_id = activities.id" in sql_text

    # 3. Parameters are bound for canonical URL matching
    params = compiled.params
    assert canonical_url in params.values()

    # 4. Column projection is ONLY activities.id
    select_columns = stmt.selected_columns
    assert len(select_columns) == 1
    assert select_columns[0].name == "id"
    assert select_columns[0].table.name == "activities"
    assert "embedding" not in sql_text

    # 5. Deterministic ordering by activities.id ASC
    assert "ORDER BY activities.id ASC" in sql_text

    # 6. LIMIT 2 for ambiguity detection; strictly NO LIMIT 1
    assert "LIMIT" in sql_text
    # Verify the bound limit parameter is 2
    limit_params = [v for k, v in params.items() if "param" in k and v == 2]
    assert len(limit_params) == 1, f"Expected LIMIT 2 bound parameter, got {params}"
    assert 1 not in [v for k, v in params.items() if "param" in k]


def test_anonymous_viewer_compilation(orm_bundle: _CatalogModelsBundle) -> None:
    stmt = _select_activities_by_canonical_url(
        orm_bundle, "https://canonical.example.vn/x", viewer_id=None
    )
    compiled = stmt.compile(dialect=PG_DIALECT)
    sql_text = str(compiled)

    assert "activities.status IN" in sql_text
    assert "pending_confirmation" not in sql_text
    assert "created_by" not in sql_text


def test_known_viewer_compilation(orm_bundle: _CatalogModelsBundle) -> None:
    viewer_id = uuid4()
    stmt = _select_activities_by_canonical_url(
        orm_bundle, "https://canonical.example.vn/x", viewer_id=viewer_id
    )
    compiled = stmt.compile(dialect=PG_DIALECT)
    sql_text = str(compiled)

    assert sql_text.count("activities.status IN") == 2
    assert "activities.created_by = %(created_by_1)s" in sql_text
    assert viewer_id in compiled.params.values()


# -------------------------------------------------------------------------------------------------
# 3. AST Truth-Table Evaluation for Read Visibility
# -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "creator_is_viewer", "creator_is_null", "viewer_is_none", "expected_match"),
    [
        # Published: always readable regardless of viewer or creator
        (ActivityStatus.PUBLISHED, False, False, False, True),
        (ActivityStatus.PUBLISHED, True, False, False, True),
        (ActivityStatus.PUBLISHED, False, True, False, True),
        (ActivityStatus.PUBLISHED, False, False, True, True),
        (ActivityStatus.PUBLISHED, False, True, True, True),
        # Cancelled: always readable regardless of viewer or creator (distinct from dedup visibility)
        (ActivityStatus.CANCELLED, False, False, False, True),
        (ActivityStatus.CANCELLED, True, False, False, True),
        (ActivityStatus.CANCELLED, False, True, False, True),
        (ActivityStatus.CANCELLED, False, False, True, True),
        (ActivityStatus.CANCELLED, False, True, True, True),
        # Pending confirmation: readable ONLY when viewer is known AND creator == viewer
        (ActivityStatus.PENDING_CONFIRMATION, True, False, False, True),
        (ActivityStatus.PENDING_CONFIRMATION, False, False, False, False),
        (
            ActivityStatus.PENDING_CONFIRMATION,
            False,
            True,
            False,
            False,
        ),  # NULL creator, known viewer
        (
            ActivityStatus.PENDING_CONFIRMATION,
            False,
            False,
            True,
            False,
        ),  # Anonymous viewer, known creator
        (
            ActivityStatus.PENDING_CONFIRMATION,
            False,
            True,
            True,
            False,
        ),  # Anonymous viewer, NULL creator
        # Pending review (Plan 4A): readable ONLY when viewer is known AND creator == viewer
        (ActivityStatus.PENDING_REVIEW, True, False, False, True),
        (ActivityStatus.PENDING_REVIEW, False, False, False, False),
        (ActivityStatus.PENDING_REVIEW, False, True, False, False),
        (ActivityStatus.PENDING_REVIEW, False, False, True, False),
        (ActivityStatus.PENDING_REVIEW, False, True, True, False),
        # Draft: never readable
        (ActivityStatus.DRAFT, True, False, False, False),
        (ActivityStatus.DRAFT, False, False, True, False),
        # Rejected: never readable
        (ActivityStatus.REJECTED, True, False, False, False),
        (ActivityStatus.REJECTED, False, False, True, False),
    ],
)
def test_visibility_ast_truth_matrix(
    orm_bundle: _CatalogModelsBundle,
    status: ActivityStatus,
    creator_is_viewer: bool,
    creator_is_null: bool,
    viewer_is_none: bool,
    expected_match: bool,
) -> None:
    viewer_id = None if viewer_is_none else uuid4()
    if creator_is_null:
        created_by = None
    elif creator_is_viewer and viewer_id is not None:
        created_by = viewer_id
    else:
        created_by = uuid4()

    clause = _activity_read_visibility_clause(orm_bundle, viewer_id=viewer_id)
    row = {"status": status.value, "created_by": created_by}
    actual_match = _eval_sql_ast(clause, row) is True

    assert actual_match == expected_match, (
        f"Failed for status={status.value}, creator_is_viewer={creator_is_viewer}, "
        f"creator_is_null={creator_is_null}, viewer_is_none={viewer_is_none}: "
        f"expected {expected_match}, got {actual_match}"
    )


# -------------------------------------------------------------------------------------------------
# 4. ScriptedSession Outcomes: 0, 1, 2 (Ambiguity) Results
# -------------------------------------------------------------------------------------------------


def test_lookup_zero_results_returns_none(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    _, canonicalizer, clock = bound_env
    db = ScriptedSession([("scalars", [])])

    result = service.find_by_canonical_url(db, "https://example.com/act-01", viewer_user_id=None)

    assert result is None
    assert len(db.calls) == 1
    assert canonicalizer.call_count == 1
    assert clock.call_count == 0


def test_lookup_single_result_returns_uuid(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    _, canonicalizer, clock = bound_env
    target_id = uuid4()
    db = ScriptedSession([("scalars", [target_id])])

    result = service.find_by_canonical_url(db, "https://example.com/act-01", viewer_user_id=None)

    assert result == target_id
    assert isinstance(result, UUID)
    assert len(db.calls) == 1
    assert canonicalizer.call_count == 1
    assert clock.call_count == 0


def test_lookup_two_results_detects_ambiguity_returns_none(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    """When a URL matches multiple distinct parent activities, return None for M9 fallback."""
    _, canonicalizer, clock = bound_env
    id1, id2 = uuid4(), uuid4()
    db = ScriptedSession([("scalars", [id1, id2])])

    result = service.find_by_canonical_url(
        db, "https://example.com/ambiguous-act", viewer_user_id=None
    )

    assert result is None
    assert len(db.calls) == 1
    assert canonicalizer.call_count == 1
    assert clock.call_count == 0


# -------------------------------------------------------------------------------------------------
# 5. Canonicalization Semantics & Validation
# -------------------------------------------------------------------------------------------------


def test_canonicalize_called_exactly_once(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    _, canonicalizer, _ = bound_env
    db = ScriptedSession([("scalars", [])])

    service.find_by_canonical_url(db, "https://portal.hcmus.edu.vn/post/123", viewer_user_id=None)

    assert canonicalizer.call_count == 1
    assert canonicalizer.call_args[0] == ("https://portal.hcmus.edu.vn/post/123",)


@pytest.mark.parametrize("bad_canonical_return", ["", None, 123, []])
def test_canonicalize_rejects_empty_or_non_string_result(
    monkeypatch,
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
    bad_canonical_return: Any,
) -> None:
    models, _, clock = bound_env
    monkeypatch.setattr(service, "_source_io", None)
    service._bind_catalog_source_io(
        canonicalize_url=lambda url: bad_canonical_return,
        now_fn=clock,
    )
    db = ScriptedSession([])

    with pytest.raises(TypeError, match="canonicalize_url must return a nonempty string"):
        service.find_by_canonical_url(db, "https://example.com/test", viewer_user_id=None)

    assert len(db.calls) == 0


def test_canonicalize_exception_propagates_unchanged(
    monkeypatch,
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    models, _, clock = bound_env
    monkeypatch.setattr(service, "_source_io", None)
    err = ValueError("Invalid URL scheme")
    service._bind_catalog_source_io(
        canonicalize_url=Mock(side_effect=err),
        now_fn=clock,
    )
    db = ScriptedSession([])

    with pytest.raises(ValueError, match="Invalid URL scheme") as exc_info:
        service.find_by_canonical_url(db, "ftp://bad-scheme", viewer_user_id=None)

    assert exc_info.value is err
    assert len(db.calls) == 0


@pytest.mark.parametrize("bad_url", [None, 12345, True, ["https://example.com"], {}])
def test_rejects_non_string_url_without_calling_canonicalizer(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
    bad_url: Any,
) -> None:
    _, canonicalizer, _ = bound_env
    db = ScriptedSession([])

    with pytest.raises(TypeError, match="url must be a string"):
        service.find_by_canonical_url(db, bad_url, viewer_user_id=None)

    assert canonicalizer.call_count == 0
    assert len(db.calls) == 0


# -------------------------------------------------------------------------------------------------
# 6. Viewer User ID Normalization & Validation
# -------------------------------------------------------------------------------------------------


def test_viewer_id_string_normalized_to_uuid(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    raw_uuid = uuid4()
    db = ScriptedSession([("scalars", [])])

    service.find_by_canonical_url(db, "https://example.com/act", viewer_user_id=str(raw_uuid))

    assert len(db.calls) == 1
    _, _, _, params = db.calls[0]
    assert raw_uuid in params.values()


def test_viewer_id_invalid_string_raises_value_error(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    _, canonicalizer, _ = bound_env
    db = ScriptedSession([])

    with pytest.raises(ValueError):
        service.find_by_canonical_url(
            db, "https://example.com/act", viewer_user_id="not-a-valid-uuid"
        )

    assert canonicalizer.call_count == 1
    assert len(db.calls) == 0


# -------------------------------------------------------------------------------------------------
# 7. Fail-Closed Platform & Source-IO Binding
# -------------------------------------------------------------------------------------------------


def test_unbound_read_runtime_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_source_io", None)
    db = ScriptedSession([])

    with pytest.raises(
        RuntimeError, match="Catalog read runtime is not configured; M1 platform binding is pending"
    ):
        service.find_by_canonical_url(db, "https://example.com/act", viewer_user_id=None)

    assert len(db.calls) == 0


def test_unbound_source_io_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(service, "_read_runtime", None)
    monkeypatch.setattr(service, "_source_io", None)
    models = fixtures.orm_bundle.__wrapped__()
    service._bind_catalog_reads(
        models, not_found_error_factory=SimulatedNotFound, use_drl_filter_view=False
    )
    db = ScriptedSession([])

    with pytest.raises(
        RuntimeError, match="Catalog source IO is not configured; M1 platform binding is pending"
    ):
        service.find_by_canonical_url(db, "https://example.com/act", viewer_user_id=None)

    assert len(db.calls) == 0


# -------------------------------------------------------------------------------------------------
# 8. Driver Error Propagation and No-Commit Invariant
# -------------------------------------------------------------------------------------------------


def test_db_driver_error_propagates_unchanged(
    bound_env: tuple[_CatalogModelsBundle, Mock, Mock],
) -> None:
    driver_error = RuntimeError("Simulated PostgreSQL connection failure")
    db = ScriptedSession([], fail=driver_error)

    with pytest.raises(RuntimeError, match="Simulated PostgreSQL connection failure") as exc_info:
        service.find_by_canonical_url(db, "https://example.com/act", viewer_user_id=None)

    assert exc_info.value is driver_error


# -------------------------------------------------------------------------------------------------
# 9. Private SQL Helper Direct Validation
# -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("empty_canonical_url", ["", None, 123])
def test_private_sql_helper_validates_canonical_url(
    orm_bundle: _CatalogModelsBundle,
    empty_canonical_url: Any,
) -> None:
    with pytest.raises(ValueError, match="canonical_url must be a nonempty string"):
        _select_activities_by_canonical_url(orm_bundle, empty_canonical_url)
