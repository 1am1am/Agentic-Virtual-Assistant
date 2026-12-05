"""Unit tests for private PostgreSQL dedup candidate blocking query (M6-024).

Tests PostgreSQL SELECT compilation, parameter binding, boolean grouping,
visibility scoping, URL/date blocking branches, vector cosine distance ordering,
and strict validation in `_select_dedup_candidates`:
- Submitter visibility: published OR caller's own pending confirmation only.
- Strict exclusion of cancelled, rejected, draft, and anonymous pending.
- Exact canonical URL matching (when nonempty).
- Inclusive start_at window [start_at - window, start_at + window] (when start_at known).
- Stored start_at IS NULL and created_at > now - lookback.
- Incoming start_at None + URL None produces ONLY recent unknown date branch.
- Leap day and UTC timezone preservation.
- Vector ordering via installed pgvector cosine_distance (<=>) ASC NULLS LAST, id ASC.
- Missing vector fallback: created_at DESC, id ASC (no <=> in SQL).
- Strict validation: aware UTC datetimes, positive max_candidates, finite 768-dim vector,
  overflow protection raising ValueError without silent clamping.
- Preservation of organizer_fuzzy in config without inventing non-normative SQL predicates.
- Preservation of uncapped canonical URL candidate queries and public service exports.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Column, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.sql import Select

import app.modules.catalog.search as catalog_search
import app.modules.catalog.service as catalog_service
from app.contracts.enums import ActivityStatus
from app.modules.catalog.config import DedupBlocking
from app.modules.catalog.search import (
    _count_canonical_url_candidates,
    _select_canonical_url_candidate_ids,
    _select_dedup_candidates,
)
from tests.unit.catalog.legacy_models import _catalog_models_for, _CatalogModelsBundle

PG_DIALECT = postgresql.dialect()


@pytest.fixture
def orm_bundle() -> _CatalogModelsBundle:
    """Create an isolated DeclarativeBase with external stand-in tables and M6 models bundle."""

    class TestBase(DeclarativeBase):
        pass

    Table("users", TestBase.metadata, Column("id", PG_UUID(as_uuid=True), primary_key=True))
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


def _sample_blocking(
    date_window_days: int = 7,
    unknown_date_created_within_days: int = 30,
    organizer_fuzzy: int = 80,
    max_candidates: int = 20,
) -> DedupBlocking:
    return DedupBlocking(
        date_window_days=date_window_days,
        unknown_date_created_within_days=unknown_date_created_within_days,
        organizer_fuzzy=organizer_fuzzy,
        max_candidates=max_candidates,
    )


def _sample_vec(val: float = 0.1) -> list[float]:
    return [val] * 768


# --- Public Service & Privacy Invariants ------------------------------------------------------


@pytest.mark.parametrize("value", [1e100, -1e100, 1e-100, -1e-100, 10**1000])
def test_candidate_vector_must_be_storable_nonzero_float32(
    orm_bundle: _CatalogModelsBundle, value: float | int
) -> None:
    with pytest.raises(ValueError, match="finite|nonzero norm"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=datetime(2026, 11, 17, tzinfo=UTC),
            embedding=[value] * 768,
            blocking=_sample_blocking(),
        )


def test_candidate_vector_float32_subnormal_and_config_upper_bound(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    arguments = dict(
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=datetime(2026, 11, 17, tzinfo=UTC),
        embedding=[1.401298464324817e-45] + [0.0] * 767,
    )
    sql, _ = _compile_sql(
        _select_dedup_candidates(orm_bundle, **arguments, blocking=_sample_blocking())
    )
    assert "<=>" in sql
    with pytest.raises(ValueError, match="between 0 and 100"):
        _select_dedup_candidates(
            orm_bundle, **arguments, blocking=_sample_blocking(organizer_fuzzy=101)
        )


def test_public_service_exports_unchanged_by_blocking_query() -> None:
    """Dedup candidate query builder is private and not exported on catalog service."""
    assert {"decide", "dedup_features", "similarity"} <= set(catalog_service.__all__)
    assert not any(name.startswith("_") for name in catalog_service.__all__)
    assert "_select_dedup_candidates" not in catalog_service.__all__


def test_dedup_candidate_builder_is_private() -> None:
    """_select_dedup_candidates is defined as a private function in search.py."""
    assert hasattr(catalog_search, "_select_dedup_candidates")
    assert catalog_search._select_dedup_candidates.__name__.startswith("_")


# --- Input Validation Tests -------------------------------------------------------------------


def test_select_dedup_candidates_validates_models() -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()
    with pytest.raises(TypeError, match="models must be an instance of _CatalogModelsBundle"):
        _select_dedup_candidates(
            "not-a-bundle",  # type: ignore[arg-type]
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=blocking,
        )


def test_select_dedup_candidates_validates_submitter_user_id(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()

    # Invalid string UUID raises ValueError
    with pytest.raises(ValueError, match="submitter_user_id must be a valid UUID"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id="invalid-uuid",  # type: ignore[arg-type]
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=blocking,
        )

    # Invalid type raises TypeError
    with pytest.raises(TypeError, match="submitter_user_id must be a UUID or None"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=12345,  # type: ignore[arg-type]
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=blocking,
        )


def test_select_dedup_candidates_validates_canonical_url(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()
    with pytest.raises(TypeError, match="canonical_url must be a string or None"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=123,  # type: ignore[arg-type]
            start_at=None,
            now=now,
            embedding=None,
            blocking=blocking,
        )


def test_select_dedup_candidates_validates_now_datetime(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    blocking = _sample_blocking()

    # Not a datetime
    with pytest.raises(TypeError, match="now must be a datetime"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now="2026-11-17T12:00:00Z",  # type: ignore[arg-type]
            embedding=None,
            blocking=blocking,
        )

    # Naive datetime
    naive_now = datetime(2026, 11, 17, 12, 0)
    with pytest.raises(ValueError, match="now must be timezone-aware UTC"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=naive_now,
            embedding=None,
            blocking=blocking,
        )

    # Non-UTC timezone (e.g. UTC+7)
    vn_tz = timezone(timedelta(hours=7))
    vn_now = datetime(2026, 11, 17, 19, 0, tzinfo=vn_tz)
    with pytest.raises(ValueError, match="now must have UTC timezone"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=vn_now,
            embedding=None,
            blocking=blocking,
        )


def test_select_dedup_candidates_validates_start_at_datetime(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()

    # Invalid type
    with pytest.raises(TypeError, match="start_at must be a datetime or None"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=12345,  # type: ignore[arg-type]
            now=now,
            embedding=None,
            blocking=blocking,
        )

    # Naive datetime
    naive_start = datetime(2026, 11, 20, 8, 0)
    with pytest.raises(ValueError, match="start_at must be timezone-aware UTC"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=naive_start,
            now=now,
            embedding=None,
            blocking=blocking,
        )

    # Non-UTC timezone
    vn_tz = timezone(timedelta(hours=7))
    vn_start = datetime(2026, 11, 20, 15, 0, tzinfo=vn_tz)
    with pytest.raises(ValueError, match="start_at must have UTC timezone"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=vn_start,
            now=now,
            embedding=None,
            blocking=blocking,
        )


def test_select_dedup_candidates_validates_blocking_config(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)

    # Not DedupBlocking
    with pytest.raises(TypeError, match="blocking must be a DedupBlocking instance"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking={"date_window_days": 7},  # type: ignore[arg-type]
        )

    # Negative date_window_days
    b_neg_window = _sample_blocking(date_window_days=-1)
    with pytest.raises(ValueError, match="blocking.date_window_days must be nonnegative"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=b_neg_window,
        )

    # Negative unknown_date_created_within_days
    b_neg_unknown = _sample_blocking(unknown_date_created_within_days=-5)
    with pytest.raises(
        ValueError, match="blocking.unknown_date_created_within_days must be nonnegative"
    ):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=b_neg_unknown,
        )

    # Zero or negative max_candidates
    b_zero_max = _sample_blocking(max_candidates=0)
    with pytest.raises(ValueError, match="blocking.max_candidates must be positive"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=b_zero_max,
        )

    b_neg_max = _sample_blocking(max_candidates=-10)
    with pytest.raises(ValueError, match="blocking.max_candidates must be positive"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=b_neg_max,
        )


def test_select_dedup_candidates_timedelta_overflow_raises_value_error(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    start = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)

    # Extreme date_window_days causing OverflowError in timedelta
    b_huge_window = DedupBlocking(
        date_window_days=10**12,
        unknown_date_created_within_days=30,
        organizer_fuzzy=80,
        max_candidates=20,
    )
    with pytest.raises(ValueError, match="date_window_days causes timedelta/datetime overflow"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=start,
            now=now,
            embedding=None,
            blocking=b_huge_window,
        )

    # Extreme unknown_date_created_within_days
    b_huge_unknown = DedupBlocking(
        date_window_days=7,
        unknown_date_created_within_days=10**12,
        organizer_fuzzy=80,
        max_candidates=20,
    )
    with pytest.raises(
        ValueError, match="unknown_date_created_within_days causes timedelta/datetime overflow"
    ):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=None,
            blocking=b_huge_unknown,
        )


def test_select_dedup_candidates_validates_embedding(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()

    # Wrong type (string, bytes, int)
    with pytest.raises(TypeError, match="embedding must be a sequence of floats or None"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding="not-a-vector",  # type: ignore[arg-type]
            blocking=blocking,
        )

    # Wrong dimension
    with pytest.raises(ValueError, match="embedding must have length 768"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=[0.1] * 767,
            blocking=blocking,
        )

    with pytest.raises(ValueError, match="embedding must have length 768"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=[0.1] * 769,
            blocking=blocking,
        )

    # Non-numeric component
    bad_type_vec: list[Any] = [0.1] * 767 + ["bad"]
    with pytest.raises(ValueError, match="must be a finite number"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=bad_type_vec,
            blocking=blocking,
        )

    # Boolean component rejected
    bool_vec: list[Any] = [0.1] * 767 + [True]
    with pytest.raises(ValueError, match="must be a finite number"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=bool_vec,
            blocking=blocking,
        )

    # Non-finite component (NaN or Inf)
    nan_vec = [0.1] * 767 + [math.nan]
    with pytest.raises(ValueError, match="must be finite"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=nan_vec,
            blocking=blocking,
        )

    inf_vec = [0.1] * 767 + [math.inf]
    with pytest.raises(ValueError, match="must be finite"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=inf_vec,
            blocking=blocking,
        )

    # Zero norm vector
    zero_vec = [0.0] * 768
    with pytest.raises(ValueError, match="embedding must have nonzero norm"):
        _select_dedup_candidates(
            orm_bundle,
            submitter_user_id=None,
            canonical_url=None,
            start_at=None,
            now=now,
            embedding=zero_vec,
            blocking=blocking,
        )


def test_select_dedup_candidates_copies_caller_embedding(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()
    original_vec = [0.5] * 768
    caller_list = list(original_vec)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=caller_list,
        blocking=blocking,
    )

    # Mutate original caller list after passing
    caller_list[0] = 999.0
    _, params = _compile_sql(stmt)
    bound_vec = params["embedding_1"]
    assert bound_vec[0] == 0.5
    assert bound_vec == original_vec


# --- PostgreSQL Compilation & WHERE AST / Grouping Tests ---------------------------------------


def test_select_dedup_candidates_visibility_scoping_known_submitter(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking(max_candidates=15)
    submitter_id = uuid4()
    canonical_url = "https://youth.hcmus.edu.vn/events/100"

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=submitter_id,
        canonical_url=canonical_url,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)

    # SQL structure:
    # WHERE (activities.status IN (:shared) OR activities.status = :pending AND activities.created_by = :submitter)
    #   AND (activities.canonical_url = :url OR activities.start_at IS NULL AND activities.created_at > :unknown_since)
    assert "WHERE" in sql
    assert "activities.status IN (" in sql
    assert "activities.status = %(status_2)s" in sql
    assert "activities.created_by = %(created_by_1)s" in sql
    assert params["status_1"] == [
        ActivityStatus.PUBLISHED.value,
        ActivityStatus.PENDING_REVIEW.value,
    ]
    assert params["status_2"] == ActivityStatus.PENDING_CONFIRMATION.value
    assert params["created_by_1"] == submitter_id
    assert params["canonical_url_1"] == canonical_url


def test_select_dedup_candidates_visibility_scoping_anonymous_submitter(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]

    # Anonymous submitter (None): published and pending_review activities are matched (for dedup merge)
    assert "activities.status IN (" in where_sql
    assert params["status_1"] == [
        ActivityStatus.PUBLISHED.value,
        ActivityStatus.PENDING_REVIEW.value,
    ]
    assert "pending_confirmation" not in params.values()
    assert "created_by" not in where_sql


def test_select_dedup_candidates_three_blocking_branches_full_input(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    start = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    blocking = _sample_blocking(date_window_days=7, unknown_date_created_within_days=30)
    url = "https://example.com/event"

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=url,
        start_at=start,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)

    # All three doc02 blocking branches present:
    # 1. canonical_url = :url
    # 2. start_at BETWEEN :start_min AND :start_max
    # 3. start_at IS NULL AND created_at > :unknown_since
    assert "activities.canonical_url = %(canonical_url_1)s" in sql
    assert "activities.start_at BETWEEN %(start_at_1)s" in sql
    assert "activities.start_at IS NULL AND activities.created_at > %(created_at_1)s" in sql

    assert params["canonical_url_1"] == url
    # Inclusive window: start - 7 days to start + 7 days
    assert params["start_at_1"] == datetime(2026, 11, 13, 8, 0, tzinfo=UTC)
    assert params["start_at_2"] == datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
    # Lookback: now - 30 days
    assert params["created_at_1"] == datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def test_select_dedup_candidates_url_none_produces_date_and_unknown_branches(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    start = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    blocking = _sample_blocking(date_window_days=5)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=start,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]

    assert "canonical_url" not in where_sql
    assert "activities.start_at BETWEEN %(start_at_1)s" in where_sql
    assert "activities.start_at IS NULL AND activities.created_at > %(created_at_1)s" in where_sql
    assert params["start_at_1"] == datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    assert params["start_at_2"] == datetime(2026, 11, 25, 8, 0, tzinfo=UTC)


def test_select_dedup_candidates_empty_url_produces_no_url_branch(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    start = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    blocking = _sample_blocking()

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url="",  # empty string
        start_at=start,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, _ = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]
    assert "canonical_url" not in where_sql


def test_select_dedup_candidates_start_none_produces_no_broad_date_branch(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking()
    url = "https://example.com/event"

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=url,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]

    # Has canonical_url branch and recent unknown stored start branch, but NO between branch
    assert "activities.canonical_url = %(canonical_url_1)s" in where_sql
    assert "BETWEEN" not in where_sql
    assert "activities.start_at IS NULL AND activities.created_at > %(created_at_1)s" in where_sql


def test_select_dedup_candidates_both_url_and_start_none_produces_only_unknown_branch(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking(unknown_date_created_within_days=14)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]

    # ONLY recent unknown date branch
    assert "canonical_url" not in where_sql
    assert "BETWEEN" not in where_sql
    assert "activities.start_at IS NULL AND activities.created_at > %(created_at_1)s" in where_sql
    assert params["created_at_1"] == datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


# --- Leap Day and Boundary Inclusion Tests ----------------------------------------------------


def test_select_dedup_candidates_leap_year_boundary(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    # 2028 is a leap year; start on Feb 29
    now = datetime(2028, 2, 29, 12, 0, tzinfo=UTC)
    start = datetime(2028, 2, 29, 8, 0, tzinfo=UTC)
    blocking = _sample_blocking(date_window_days=7)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=start,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    _, params = _compile_sql(stmt)

    # 2028-02-29 - 7 days = 2028-02-22
    # 2028-02-29 + 7 days = 2028-03-07
    assert params["start_at_1"] == datetime(2028, 2, 22, 8, 0, tzinfo=UTC)
    assert params["start_at_2"] == datetime(2028, 3, 7, 8, 0, tzinfo=UTC)


# --- Vector Ordering & Fallback Ordering Tests ------------------------------------------------


def test_select_dedup_candidates_vector_ordering_present(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking(max_candidates=25)
    vec = _sample_vec(0.25)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=vec,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)

    # Installed pgvector <=> cosine_distance operator present
    assert "activities.embedding <=> %(embedding_1)s" in sql
    assert "ASC NULLS LAST" in sql
    assert "activities.id ASC" in sql
    assert "LIMIT %(param_1)s" in sql
    assert params["param_1"] == 25
    assert len(params["embedding_1"]) == 768
    assert params["embedding_1"] == vec


def test_select_dedup_candidates_missing_vector_deterministic_fallback(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking(max_candidates=10)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, params = _compile_sql(stmt)

    # No <=> vector operator in SQL
    assert "<=>" not in sql
    # Deterministic fallback: created_at DESC, id ASC
    assert "ORDER BY activities.created_at DESC, activities.id ASC" in sql
    assert "LIMIT %(param_1)s" in sql
    assert params["param_1"] == 10


# --- Organizer Fuzzy Preservation Invariant ---------------------------------------------------


def test_select_dedup_candidates_preserves_organizer_fuzzy_in_config(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """organizer_fuzzy is preserved in config; doc02 defines no normative SQL predicate."""
    now = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    blocking = _sample_blocking(organizer_fuzzy=75)

    stmt = _select_dedup_candidates(
        orm_bundle,
        submitter_user_id=None,
        canonical_url=None,
        start_at=None,
        now=now,
        embedding=None,
        blocking=blocking,
    )
    sql, _ = _compile_sql(stmt)
    where_sql = sql[sql.index("WHERE") :]

    # No arbitrary/fabricated SQL predicate on organizer
    assert "organizer" not in where_sql


# --- Preserved Existing Functions Regression Tests --------------------------------------------


def test_preserved_canonical_url_candidate_ids_and_count(
    orm_bundle: _CatalogModelsBundle,
) -> None:
    """Existing uncapped canonical candidate query builders remain intact and functional."""
    url = "https://example.com/canonical"
    sub_id = uuid4()

    ids_stmt = _select_canonical_url_candidate_ids(orm_bundle, url, submitter_id=sub_id)
    ids_sql, ids_params = _compile_sql(ids_stmt)
    assert "LIMIT" not in ids_sql
    assert "activities.canonical_url = %(canonical_url_1)s" in ids_sql
    assert ids_params["canonical_url_1"] == url

    count_stmt = _count_canonical_url_candidates(orm_bundle, url, submitter_id=sub_id)
    count_sql, count_params = _compile_sql(count_stmt)
    assert "count(" in count_sql.lower()
    assert count_params["canonical_url_1"] == url
