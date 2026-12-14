"""Catalog dedup/read/source-link API and private platform binding/projections.

Owner: M6 | Layer: L3 | Status: partial; platform/query/auth wiring pending.
Other modules import only this entry file's public API. The projection helpers
require explicit loaded data and do not execute queries or supply missing values.
Contract: docs/03 §4.4; module: docs/modules/M06_Activity_Catalog_and_Dedup.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from threading import Lock
from types import MappingProxyType
from typing import Any, Literal, NoReturn
from uuid import UUID, uuid4

from pydantic import ValidationError as DTOValidationError
from sqlalchemy import BigInteger, and_, bindparam, case, func, or_, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import InstanceState, Session, defer

from app.config import get_settings
from app.contracts.activity import (
    FIELD_COLUMNS,
    ActivityDTO,
    ActivityEdit,
    ActivitySearchQuery,
    ActivitySummaryDTO,
    DedupFeatures,
    FieldChange,
    FieldConflict,
    FieldWarning,
    RevisionDTO,
    SessionDTO,
    SimilarityBreakdown,
    UpsertOutcome,
)
from app.contracts.common import Page
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DuplicateDecision,
    NoticeKind,
    OverallBasis,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    ActivityPublished,
    DomainEvent,
)
from app.contracts.extraction import EligibilityConstraints, NormalizedActivity
from app.core import timeutil
from app.core.errors import InvalidStateError, NoticeTargetNotFoundError
from app.modules.catalog.config import DedupConfig
from app.modules.catalog.config import load_dedup_config as load_dedup_config
from app.modules.catalog.dedup import (
    _decide_scored_pair,
    _decide_with_thresholds,
    _DedupPolicyResult,
    _local_day,
    _similarity_with_config,
    decide,
    dedup_features,
    similarity,
)
from app.modules.catalog.embeddings import embed_activity
from app.modules.catalog.events import _build_activity_cancelled, _build_activity_changed
from app.modules.catalog.feed_audit import page_publication_ids as page_publication_ids
from app.modules.catalog.fields import classify_changes
from app.modules.catalog.merge import (
    _format_conflict_display,
    _session_content_tuple,
    _to_json_value,
    _validate_content,
    _validate_date_only_start,
    _validate_finite_recursive,
)
from app.modules.catalog.search import SubmissionPost as SubmissionPost
from app.modules.catalog.search import (
    _can_offer_duplicate_hint,
    _can_rank_dedup_candidate,
    _can_read_activity,
    _can_read_mutation_target,
    _can_read_public_history,
    _count_canonical_url_candidates,
    _search_start_date_bounds,
    _search_statuses,
    _select_activities_by_canonical_url,
    _select_activities_by_ids,
    _select_activity_by_id,
    _select_activity_revisions,
    _select_activity_sessions,
    _select_activity_source_urls,
    _select_dedup_candidates,
    _select_overall_bases,
    _select_recommendable_activities,
    _select_search_activities,
    _select_search_activities_count,
    _select_sessions_for_activities,
    _select_source_urls_for_activities,
)
from app.modules.catalog.search import lock_public_schedule as lock_public_schedule
from app.modules.catalog.search import submission_posts as submission_posts
from app.modules.catalog.storage import CATALOG_MODELS, _CatalogModelsBundle
from app.modules.catalog.summary import template_change_summary
from app.modules.catalog.upsert import (
    _CANDIDATE_COLUMNS,
    _CANDIDATE_SESSION_COLUMNS,
    _baseline_dates_disjoint,
    _candidate_features,
    _CandidateChronologyError,
    _creation_lock_key,
    _format_same_display,
    _new_extraction_row,
    _new_manual_row,
    _plan_scalar_same,
    _sessions_equivalent_after_format_normalization,
    _validate_candidate_dates,
    _validate_unavailable_errors,
    _validated_extraction,
    _validated_manual,
)

__all__ = [
    "decide",
    "dedup_features",
    "similarity",
    "get_activity",
    "get_activities",
    "search_activities",
    "list_recommendable_activities",
    "list_revisions",
    "link_source",
    "find_by_canonical_url",
    "apply_user_changes",
    "publish_activity",
    "set_cancelled",
    "reject_activity",
    "compare_for_merge",
    "merge_into",
    "upsert_from_extraction",
    "create_manual_activity",
    "get_activity_for_admin",
    "list_pending_review_activities",
    "list_activity_source_raw_ids",
    "moderate_activity_status",
    "admin_catalog",
]

_DECISION_PRIORITY: dict[DuplicateDecision, int] = {
    DuplicateDecision.SAME: 0,
    DuplicateDecision.POSSIBLE: 1,
    DuplicateDecision.DIFFERENT: 2,
}


@dataclass(frozen=True)
class _CatalogReadRuntime:
    models: _CatalogModelsBundle
    not_found_error_factory: Callable[[], Exception]
    use_drl_filter_view: bool
    now_fn: Callable[[], datetime] | None = None
    validation_error_factory: Callable[[str, dict[str, str]], Exception] | None = None
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None


_read_runtime: _CatalogReadRuntime | None = None
_read_runtime_lock = Lock()


@dataclass(frozen=True)
class _CatalogSourceIO:
    canonicalize_url: Callable[[str], str]
    now_fn: Callable[[], datetime]


_source_io: _CatalogSourceIO | None = None
_source_io_lock = Lock()


@dataclass(frozen=True)
class _CatalogMutationIO:
    now_fn: Callable[[], datetime]
    publish: Callable[[Session, DomainEvent], None]
    validation_error_factory: Callable[[str, dict[str, str]], Exception]
    field_labels: Mapping[ActivityField, str]
    change_summary_fn: Callable[[Sequence[FieldChange]], str | None] | None = None
    invalid_state_error_factory: Callable[[], Exception] | None = None


_mutation_io: _CatalogMutationIO | None = None
_mutation_io_lock = Lock()


@dataclass(frozen=True)
class _CatalogModerationIO:
    resolve_initial_status: Callable[..., ActivityStatus]


_moderation_io: _CatalogModerationIO | None = None
_moderation_io_lock = Lock()


def _bind_catalog_moderation(
    *,
    resolve_initial_status: Callable[..., ActivityStatus],
) -> _CatalogModerationIO:
    """Bind moderation policy hook once from M1 composition root (Plan 4A)."""
    if not callable(resolve_initial_status):
        raise TypeError("resolve_initial_status must be callable")
    global _moderation_io
    with _moderation_io_lock:
        if _moderation_io is not None:
            if _moderation_io.resolve_initial_status is not resolve_initial_status:
                raise RuntimeError("Catalog moderation IO is already bound differently")
            return _moderation_io
        _moderation_io = _CatalogModerationIO(resolve_initial_status=resolve_initial_status)
        return _moderation_io


def _resolve_target_status(
    db: Session,
    *,
    submitter_user_id: UUID | None,
    activity_id: UUID | None = None,
    raw_announcement_id: UUID | None = None,
    source_url: str | None = None,
) -> ActivityStatus:
    """Resolve target status via bound moderation policy (defaults to PUBLISHED when unbound)."""
    mod_io = _moderation_io
    if mod_io is None:
        return ActivityStatus.PUBLISHED
    status = ActivityStatus(
        mod_io.resolve_initial_status(
            db,
            submitter_user_id=submitter_user_id,
            activity_id=activity_id,
            raw_announcement_id=raw_announcement_id,
            source_url=source_url,
        )
    )
    if status not in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW):
        raise ValueError(f"Unsupported moderation target status: {status!r}")
    return status


def _bind_catalog_mutations(
    *,
    now_fn: Callable[[], datetime],
    publish: Callable[[Session, DomainEvent], None],
    validation_error_factory: Callable[[str, dict[str, str]], Exception],
    field_labels: Mapping[ActivityField, str],
    change_summary_fn: Callable[[Sequence[FieldChange]], str | None] | None = None,
    invalid_state_error_factory: Callable[[], Exception] | None = None,
) -> _CatalogMutationIO:
    """Bind real M1 clock/queue/error adapters and authoritative vocabulary.

    M1 owns occurred_at stamping and dispatch after commit. No production event
    bus, error class, clock or vocabulary substitute is created by M6.
    """
    if not all(callable(fn) for fn in (now_fn, publish, validation_error_factory)):
        raise TypeError("Mutation clock, publisher and error factory must be callable")
    if change_summary_fn is not None and not callable(change_summary_fn):
        raise TypeError("change_summary_fn must be callable or None")
    if invalid_state_error_factory is not None and not callable(invalid_state_error_factory):
        raise TypeError("invalid_state_error_factory must be callable or None")
    labels = {field: field_labels[field] for field in ActivityField}
    if any(not isinstance(label, str) or not label.strip() for label in labels.values()):
        raise ValueError("Every activity field requires an authoritative Vietnamese label")
    global _mutation_io
    with _mutation_io_lock:
        if _mutation_io is not None:
            if (
                _mutation_io.now_fn is not now_fn
                or _mutation_io.publish is not publish
                or _mutation_io.validation_error_factory is not validation_error_factory
                or _mutation_io.field_labels != labels
                or _mutation_io.change_summary_fn is not change_summary_fn
                or _mutation_io.invalid_state_error_factory is not invalid_state_error_factory
            ):
                raise RuntimeError("Catalog mutation IO is already bound differently")
            return _mutation_io
        _mutation_io = _CatalogMutationIO(
            now_fn,
            publish,
            validation_error_factory,
            MappingProxyType(labels),
            change_summary_fn=change_summary_fn,
            invalid_state_error_factory=invalid_state_error_factory,
        )
        return _mutation_io


def _bind_catalog_source_io(
    *, canonicalize_url: Callable[[str], str], now_fn: Callable[[], datetime]
) -> _CatalogSourceIO:
    """Bind actual M1 URL/clock functions, without calling them during setup.

    No alternate canonicalizer or clock is supplied. Actual M1 startup binding
    remains pending while those shared modules are skeletons.
    """
    if not callable(canonicalize_url) or not callable(now_fn):
        raise TypeError("canonicalize_url and now_fn must be callable")
    global _source_io
    with _source_io_lock:
        if _source_io is not None:
            if (
                _source_io.canonicalize_url is not canonicalize_url
                or _source_io.now_fn is not now_fn
            ):
                raise RuntimeError("Catalog source IO is already bound differently")
            return _source_io
        _source_io = _CatalogSourceIO(canonicalize_url, now_fn)
        return _source_io


def _bind_catalog_reads(
    models: _CatalogModelsBundle = CATALOG_MODELS,
    *,
    not_found_error_factory: Callable[[], Exception],
    use_drl_filter_view: bool,
    now_fn: Callable[[], datetime] | None = None,
    validation_error_factory: Callable[[str, dict[str, str]], Exception] | None = None,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
) -> _CatalogReadRuntime:
    """Bind real platform dependencies once; M1 startup integration is pending.

    The default storage uses the canonical T1.3 models. M1 still supplies its
    clock and error adapter at startup.
    False view availability is the documented M06 no-badge fallback when M5 is late.
    This private setup seam does not change any public business signature.
    """
    if not isinstance(models, _CatalogModelsBundle):
        raise TypeError("models must be an owned catalog model bundle")
    if not callable(not_found_error_factory):
        raise TypeError("not_found_error_factory must be callable")
    if not isinstance(use_drl_filter_view, bool):
        raise TypeError("use_drl_filter_view must be bool")
    if now_fn is not None and not callable(now_fn):
        raise TypeError("now_fn must be callable or None")
    if validation_error_factory is not None and not callable(validation_error_factory):
        raise TypeError("validation_error_factory must be callable or None")
    if drl_filter_mode is not None and drl_filter_mode not in (
        "same_option",
        "independent_options",
    ):
        raise ValueError(
            f"Unknown drl_filter_mode: {drl_filter_mode!r}, must be 'same_option' or 'independent_options'"
        )
    global _read_runtime
    with _read_runtime_lock:
        if _read_runtime is not None:
            if (
                _read_runtime.models is not models
                or _read_runtime.not_found_error_factory is not not_found_error_factory
                or _read_runtime.use_drl_filter_view != use_drl_filter_view
                or _read_runtime.now_fn is not now_fn
                or _read_runtime.validation_error_factory is not validation_error_factory
                or _read_runtime.drl_filter_mode != drl_filter_mode
            ):
                raise RuntimeError("Catalog read runtime is already bound differently")
            return _read_runtime
        _read_runtime = _CatalogReadRuntime(
            models,
            not_found_error_factory,
            use_drl_filter_view,
            now_fn=now_fn,
            validation_error_factory=validation_error_factory,
            drl_filter_mode=drl_filter_mode,
        )
        return _read_runtime


def _raise_search_validation_error(
    runtime: _CatalogReadRuntime,
    message_vi: str,
    details: dict[str, str] | None = None,
) -> NoReturn:
    factory = runtime.validation_error_factory or (
        _mutation_io.validation_error_factory if _mutation_io is not None else None
    )
    if factory is None:
        raise RuntimeError(
            "Catalog validation error factory is not configured; M1 platform binding is pending"
        )
    error = factory(message_vi, details or {})
    if not isinstance(error, Exception):
        raise TypeError("validation_error_factory must return an exception")
    raise error


def _require_read_runtime() -> _CatalogReadRuntime:
    if _read_runtime is None:
        raise RuntimeError("Catalog read runtime is not configured; M1 platform binding is pending")
    return _read_runtime


def _read_overall_bases(
    db: Session, runtime: _CatalogReadRuntime, ids: Sequence[UUID]
) -> dict[UUID, OverallBasis]:
    if not runtime.use_drl_filter_view or not ids:
        return {}
    allowed = set(ids)
    result: dict[UUID, OverallBasis] = {}
    for activity_id, raw_basis in db.execute(_select_overall_bases(ids)).all():
        if activity_id not in allowed:
            raise ValueError("Overall basis result is outside the visible activity scope")
        basis = OverallBasis(raw_basis)
        if activity_id in result and result[activity_id] != basis:
            raise ValueError("Conflicting overall basis values for one activity")
        result[activity_id] = basis
    return result


def _raise_activity_not_found(runtime: _CatalogReadRuntime) -> NoReturn:
    error = runtime.not_found_error_factory()
    if not isinstance(error, Exception):
        raise TypeError("not_found_error_factory must return an exception")
    raise error


def get_activity(db: Session, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    """Read public/cancelled or the viewer's own pending activity; never commit.

    Missing and non-visible IDs raise the same configured M1 NotFoundError.
    The platform must bind real read dependencies before this function is used.
    """
    runtime = _require_read_runtime()
    models = runtime.models
    requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    viewer_id = (
        viewer_user_id
        if viewer_user_id is None or isinstance(viewer_user_id, UUID)
        else UUID(str(viewer_user_id))
    )
    stmt = _select_activity_by_id(models, requested_id, viewer_id=viewer_id).options(
        defer(models.Activity.embedding)
    )
    row = db.scalars(stmt).one_or_none()
    if row is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(row, ("id", "status", "created_by"))
    # An identity-mapped object may contain unflushed state different from SQL.
    # Check that state too before fetching any private children.
    readable = _can_read_activity(identity["status"], identity["created_by"], viewer_id)
    if identity["id"] != requested_id or not readable:
        _raise_activity_not_found(runtime)
    sessions = db.scalars(_select_activity_sessions(models, row.id)).all()
    for session in sessions:
        if _snapshot_fields(session, ("activity_id",))["activity_id"] != row.id:
            raise ValueError("Session result is outside the visible activity scope")
    urls = db.scalars(_select_activity_source_urls(models, row.id)).all()
    bases = _read_overall_bases(db, runtime, [row.id])
    return _activity_dto_from_row(
        row, sessions=sessions, source_urls=urls, overall_basis=bases.get(row.id)
    )


def get_activities(db: Session, ids: list[UUID]) -> list[ActivityDTO]:
    """Read published/cancelled activities with batched children; skip missing IDs.

    Results follow first occurrence in the request, with duplicate IDs emitted once.
    Three read statements suffice without M5, four with its view, independently of
    the number of returned activities. These are statement counts, not PG latency.
    """
    if not isinstance(ids, list):
        raise TypeError("ids must be a list of UUIDs")
    if not ids:
        return []
    ordered_ids = list(
        dict.fromkeys(value if isinstance(value, UUID) else UUID(str(value)) for value in ids)
    )
    runtime = _require_read_runtime()
    models = runtime.models
    rows = db.scalars(
        _select_activities_by_ids(models, ordered_ids).options(defer(models.Activity.embedding))
    ).all()
    by_id = {row.id: row for row in rows}
    if len(by_id) != len(rows) or not set(by_id) <= set(ordered_ids):
        raise ValueError("Activity result is outside the requested unique scope")
    by_id = {
        value: row
        for value, row in by_id.items()
        if _can_read_public_history(_snapshot_fields(row, ("status",))["status"])
    }
    if not by_id:
        return []
    visible_ids = [value for value in ordered_ids if value in by_id]
    sessions: dict[UUID, list[Any]] = {value: [] for value in visible_ids}
    urls: dict[UUID, list[str]] = {value: [] for value in visible_ids}
    for row in db.scalars(_select_sessions_for_activities(models, visible_ids)).all():
        owner_id = _snapshot_fields(row, ("activity_id",))["activity_id"]
        if owner_id not in sessions:
            raise ValueError("Session result is outside the visible activity scope")
        sessions[owner_id].append(row)
    for owner_id, url in db.execute(_select_source_urls_for_activities(models, visible_ids)).all():
        if owner_id not in urls:
            raise ValueError("Source URL result is outside the visible activity scope")
        urls[owner_id].append(url)
    bases = _read_overall_bases(db, runtime, visible_ids)
    return [
        _activity_dto_from_row(
            by_id[value],
            sessions=sessions[value],
            source_urls=urls[value],
            overall_basis=bases.get(value),
        )
        for value in visible_ids
    ]


def search_activities(db: Session, query: ActivitySearchQuery) -> Page[ActivitySummaryDTO]:
    """Search published/cancelled activities with deterministic pagination (docs/03 §4.4).

    - Validates query pagination and date ranges before executing SQL.
    - Evaluates count and paginated query with a single aware UTC timestamp.
    - Applies status privacy (published only, or published + cancelled; never pending/draft/rejected).
    - Defers embedding; never loads actor/source/session rows for summaries.
    - Rechecks loaded identity-mapped rows to prevent stale private-state exposure.
    - Queries M5 view overall_basis badge in a single bulk query only for returned page items.
    - Returns Page[ActivitySummaryDTO].
    """
    return _search_activities(db, query)


def _search_activities(
    db: Session,
    query: ActivitySearchQuery,
    *,
    cancelled_only: bool = False,
    group_by_status: bool = False,
    overlap_dates: bool = False,
) -> Page[ActivitySummaryDTO]:
    """Run catalog search with optional page-specific status filtering and ordering."""
    runtime = _require_read_runtime()
    now_fn = runtime.now_fn or (_mutation_io.now_fn if _mutation_io is not None else None)
    if now_fn is None:
        raise RuntimeError(
            "Catalog search clock (now_fn) is not configured; M1 platform binding is pending"
        )
    now = now_fn()
    if isinstance(now, bool) or not isinstance(now, datetime):
        raise TypeError(f"now must be a datetime, got {type(now).__name__}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware UTC")
    now_offset = now.utcoffset()
    if now_offset is None or now_offset != timedelta(0):
        raise ValueError(f"now must have UTC timezone (offset 0), got offset {now_offset}")
    _validate_finite_recursive(now)

    if not isinstance(query, ActivitySearchQuery):
        raise TypeError(
            f"query must be an ActivitySearchQuery instance, got {type(query).__name__}"
        )

    # Validate pagination ranges
    if isinstance(query.page, bool) or not isinstance(query.page, int) or query.page < 1:
        _raise_search_validation_error(
            runtime,
            "Số trang phải là số nguyên dương (>= 1).",
            {"page": "Số trang phải >= 1"},
        )
    if (
        isinstance(query.page_size, bool)
        or not isinstance(query.page_size, int)
        or query.page_size <= 0
    ):
        _raise_search_validation_error(
            runtime,
            "Kích thước trang phải là số nguyên dương (> 0).",
            {"page_size": "Kích thước trang phải > 0"},
        )
    try:
        offset = (query.page - 1) * query.page_size
    except OverflowError as exc:
        _raise_search_validation_error(
            runtime,
            "Số trang hoặc kích thước trang vượt quá giới hạn.",
            {"page": str(exc)},
        )
    if offset > 2**63 - 1 or query.page_size > 2**63 - 1:
        _raise_search_validation_error(
            runtime,
            "Số trang hoặc kích thước trang vượt giới hạn PostgreSQL.",
            {"page": "OFFSET và LIMIT phải nằm trong phạm vi số nguyên 64 bit."},
        )

    # Validate date boundaries
    if query.date_from is not None and (
        isinstance(query.date_from, datetime) or not isinstance(query.date_from, date)
    ):
        _raise_search_validation_error(
            runtime,
            "date_from phải là ngày (date), không được là datetime.",
            {"date_from": "date_from must be a date, not datetime"},
        )
    if query.date_to is not None and (
        isinstance(query.date_to, datetime) or not isinstance(query.date_to, date)
    ):
        _raise_search_validation_error(
            runtime,
            "date_to phải là ngày (date), không được là datetime.",
            {"date_to": "date_to must be a date, not datetime"},
        )
    if (
        query.date_from is not None
        and query.date_to is not None
        and query.date_from > query.date_to
    ):
        _raise_search_validation_error(
            runtime,
            "Ngày bắt đầu tìm kiếm không được sau ngày kết thúc.",
            {"date_from": "date_from > date_to"},
        )

    try:
        _search_start_date_bounds(query)
    except ValueError as exc:
        field = "date_from" if str(exc).startswith("date_from") else "date_to"
        _raise_search_validation_error(
            runtime,
            "Ngày tìm kiếm nằm ngoài phạm vi thời gian UTC có thể biểu diễn.",
            {field: "Không thể đổi biên ngày tìm kiếm sang UTC."},
        )

    # M5 view availability and P07 combined filter gate checks before SQL
    has_categories = bool(query.category_codes)
    has_bases = bool(query.bases)
    if has_categories or has_bases:
        if not runtime.use_drl_filter_view:
            raise RuntimeError("M5 activity_drl_filter view is unavailable in this runtime")
        if has_categories and has_bases and runtime.drl_filter_mode is None:
            raise RuntimeError(
                "Combined category and basis search filter requires drl_filter_mode configuration"
            )

    count_stmt = _select_search_activities_count(
        runtime.models,
        query=query,
        now=now,
        use_drl_filter_view=runtime.use_drl_filter_view,
        drl_filter_mode=runtime.drl_filter_mode,
        cancelled_only=cancelled_only,
        overlap_dates=overlap_dates,
    )
    count_result = db.scalars(count_stmt).one_or_none()
    if isinstance(count_result, bool) or not isinstance(count_result, int) or count_result < 0:
        raise ValueError("Search COUNT must return one nonnegative integer")
    total = count_result

    if total == 0 or offset >= total:
        return Page[ActivitySummaryDTO](
            items=[],
            total=total,
            page=query.page,
            page_size=query.page_size,
        )

    items_stmt = _select_search_activities(
        runtime.models,
        query=query,
        now=now,
        use_drl_filter_view=runtime.use_drl_filter_view,
        drl_filter_mode=runtime.drl_filter_mode,
        cancelled_only=cancelled_only,
        overlap_dates=overlap_dates,
        group_by_status=group_by_status,
    ).options(defer(runtime.models.Activity.embedding))

    rows = list(db.scalars(items_stmt).all())
    if not rows:
        return Page[ActivitySummaryDTO](
            items=[],
            total=total,
            page=query.page,
            page_size=query.page_size,
        )

    # Validate returned scope & prevent duplicate rows
    identities = [_snapshot_fields(row, ("id", "status")) for row in rows]
    activity_ids = [identity["id"] for identity in identities]
    if any(not isinstance(activity_id, UUID) for activity_id in activity_ids):
        raise ValueError("Search returned an invalid activity ID")
    if len(set(activity_ids)) != len(rows):
        raise ValueError("Duplicate activity rows returned from search query")

    # Recheck loaded statuses against allowed statuses to prevent stale identity-map private-state exposure
    allowed_statuses = _search_statuses(
        include_cancelled=query.include_cancelled, cancelled_only=cancelled_only
    )
    for identity in identities:
        if identity["status"] not in allowed_statuses:
            raise ValueError("Activity in identity map has non-searchable status")

    bases = _read_overall_bases(db, runtime, activity_ids)
    items = [_activity_summary_from_row(row, overall_basis=bases.get(row.id)) for row in rows]

    return Page[ActivitySummaryDTO](
        items=items,
        total=total,
        page=query.page,
        page_size=query.page_size,
    )


def list_recommendable_activities(db: Session, now: datetime) -> list[ActivityDTO]:
    """Read published activities that have not ended for recommendation (docs/03 §4.4).

    - Input now must be finite timezone-aware UTC datetime validated before executing SQL.
    - Excludes cancelled, draft, rejected, and pending activities.
    - Excludes definitely ended activities (end_at <= now).
    - Defers embedding; loads full ActivityDTOs with batched sessions, source URLs, and M5 view.
    - Preserves unknown end times as None so consumers can apply their own schedule policy.
    - Filters stale identity-map rows with a changed status or a known end at or before now.
    - At most 3 SQL queries without M5 view, 4 with M5 view.
    - Empty results return [] immediately with zero children/view queries.
    """
    if isinstance(now, bool) or not isinstance(now, datetime):
        raise TypeError(f"now must be a datetime, got {type(now).__name__}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware UTC")
    now_offset = now.utcoffset()
    if now_offset is None or now_offset != timedelta(0):
        raise ValueError(f"now must have UTC timezone (offset 0), got offset {now_offset}")
    _validate_finite_recursive(now)

    runtime = _require_read_runtime()
    models = runtime.models

    stmt = _select_recommendable_activities(models, now).options(defer(models.Activity.embedding))
    rows = db.scalars(stmt).all()
    if not rows:
        return []

    # Validate loaded snapshots, UUID uniqueness, and filter stale identity-map state
    seen_ids: set[UUID] = set()
    surviving_rows: list[tuple[Any, UUID]] = []

    for row in rows:
        snapshot = _snapshot_fields(row, ("id", "status", "end_at"))
        row_id = snapshot["id"]
        if not isinstance(row_id, UUID):
            raise TypeError(f"Activity id must be a UUID, got {type(row_id).__name__}")
        if row_id in seen_ids:
            raise ValueError("Duplicate activity ID in result")
        seen_ids.add(row_id)

        # Stale identity-map check: the row may no longer be published.
        if snapshot["status"] != ActivityStatus.PUBLISHED:
            continue

        end_at = snapshot["end_at"]
        if end_at is not None:
            if isinstance(end_at, bool) or not isinstance(end_at, datetime):
                raise TypeError(
                    f"Activity end_at must be a datetime or None, got {type(end_at).__name__}"
                )
            if end_at.tzinfo is None:
                raise ValueError("Activity end_at must be timezone-aware UTC")
            end_offset = end_at.utcoffset()
            if end_offset is None or end_offset != timedelta(0):
                raise ValueError(
                    f"Activity end_at must have UTC timezone (offset 0), got offset {end_offset}"
                )
            if end_at <= now:
                # Stale identity-map check: definitely ended, filtered out
                continue

        surviving_rows.append((row, row_id))

    if not surviving_rows:
        return []

    visible_ids = [row_id for _, row_id in surviving_rows]
    sessions: dict[UUID, list[Any]] = {vid: [] for vid in visible_ids}
    urls: dict[UUID, list[str]] = {vid: [] for vid in visible_ids}

    for session_row in db.scalars(_select_sessions_for_activities(models, visible_ids)).all():
        owner_id = _snapshot_fields(session_row, ("activity_id",))["activity_id"]
        if owner_id not in sessions:
            raise ValueError("Session result is outside the visible activity scope")
        sessions[owner_id].append(session_row)

    for owner_id, url in db.execute(_select_source_urls_for_activities(models, visible_ids)).all():
        if owner_id not in urls:
            raise ValueError("Source URL result is outside the visible activity scope")
        urls[owner_id].append(url)

    bases = _read_overall_bases(db, runtime, visible_ids)

    return [
        _activity_dto_from_row(
            row,
            sessions=sessions[row_id],
            source_urls=urls[row_id],
            overall_basis=bases.get(row_id),
        )
        for row, row_id in surviving_rows
    ]


def list_revisions(db: Session, activity_id: UUID) -> list[RevisionDTO]:
    """Read revision history for published/cancelled activities; never commit.

    Missing, non-visible, pending, draft or rejected parent activities raise the
    same configured M1 NotFoundError before revision queries are executed.
    This public API has no viewer parameter and fails closed with viewer=None.
    Owner-pending revision history cannot be exposed via this API without a
    separately approved viewer context in the contract.
    """
    return _public_revisions(db, activity_id)


def recent_public_revisions(db: Session, activity_id: UUID) -> list[RevisionDTO]:
    """Read recent revisions of a public activity for asynchronous publication mirrors."""
    return _public_revisions(db, activity_id, limit=50)


def _public_revisions(
    db: Session, activity_id: UUID, *, limit: int | None = None
) -> list[RevisionDTO]:
    if activity_id is None:
        raise ValueError("activity_id is required and cannot be None")
    requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    runtime = _require_read_runtime()
    models = runtime.models

    # Fail closed to published/cancelled parent visibility with viewer_id=None.
    # Avoid loading sessions, source URLs, M5 view, or embedding.
    stmt_parent = _select_activity_by_id(models, requested_id, viewer_id=None).options(
        defer(models.Activity.embedding)
    )
    parent_row = db.scalars(stmt_parent).one_or_none()
    if parent_row is None:
        _raise_activity_not_found(runtime)

    # Recheck actual returned parent id/status for dirty identity map as get_activity does.
    identity = _snapshot_fields(parent_row, ("id", "status"))
    readable = _can_read_public_history(identity["status"])
    if identity["id"] != requested_id or not readable:
        _raise_activity_not_found(runtime)

    # Query revisions ONLY scoped to authorized activity id
    stmt_rev = _select_activity_revisions(models, requested_id)
    if limit is not None:
        stmt_rev = stmt_rev.limit(limit)
    revisions = db.scalars(stmt_rev).all()

    # Validate each returned revision activity_id ownership via existing loadedness snapshot guard before projection
    for rev in revisions:
        if _snapshot_fields(rev, ("activity_id",))["activity_id"] != requested_id:
            raise ValueError("Revision result is outside the visible activity scope")

    return [_revision_dto_from_row(rev) for rev in revisions]


def link_source(db: Session, activity_id: UUID, raw_announcement_id: UUID, url: str | None) -> None:
    """Link a source idempotently in the caller's transaction (docs/03 §4.4).

    M9 authorizes ingestion/reuse, including pending activities. This internal
    write therefore checks existence, rather than applying public-read visibility.
    A parent row lock orders source writes with other M6 mutations. PostgreSQL's
    unique-key upsert preserves original id, URL and first_seen_at on a repeat;
    only last_seen_at changes. No commit, event, content revision or raw-table read.
    """
    runtime = _require_read_runtime()
    source_io = _source_io
    if source_io is None:
        raise RuntimeError("Catalog source IO is not configured; M1 platform binding is pending")
    requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    raw_id = (
        raw_announcement_id
        if isinstance(raw_announcement_id, UUID)
        else UUID(str(raw_announcement_id))
    )
    if url is not None and not isinstance(url, str):
        raise TypeError("url must be a string or None")
    canonical_url = source_io.canonicalize_url(url) if url is not None else None
    if url is not None and (not isinstance(canonical_url, str) or not canonical_url):
        raise TypeError("canonicalize_url must return a nonempty string")
    timestamp = source_io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)

    activity = runtime.models.Activity
    parent_id = db.scalars(
        select(activity.id).where(activity.id == requested_id).with_for_update()
    ).one_or_none()
    if parent_id != requested_id:
        _raise_activity_not_found(runtime)

    source = runtime.models.ActivitySourceLink
    statement = pg_insert(source).values(
        id=uuid4(),
        activity_id=requested_id,
        raw_announcement_id=raw_id,
        url=canonical_url,
        **(
            {}
            if runtime.models.server_defaults
            else {"first_seen_at": timestamp, "last_seen_at": timestamp}
        ),
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[source.activity_id, source.raw_announcement_id],
            set_={"last_seen_at": timestamp},
        )
    )


def find_by_canonical_url(
    db: Session,
    url: str,
    *,
    viewer_user_id: UUID | None,
) -> UUID | None:
    """Find a visible activity by its canonical URL or source link alias (docs/03 §4.4).

    Returns the matching activity UUID if exactly one visible activity is found;
    returns None if no visible activity matches or if multiple activities match.
    Fails closed if the read runtime or source IO canonicalizer is not bound.
    Applies read visibility (published, cancelled, or the viewer's own pending activity).
    Does not commit, flush, emit events, or call the system clock.
    """
    runtime = _require_read_runtime()
    source_io = _source_io
    if source_io is None:
        raise RuntimeError("Catalog source IO is not configured; M1 platform binding is pending")

    if not isinstance(url, str):
        raise TypeError(f"url must be a string, got {type(url).__name__}")
    canonical_url = source_io.canonicalize_url(url)
    if not isinstance(canonical_url, str) or not canonical_url:
        raise TypeError("canonicalize_url must return a nonempty string")

    viewer_id = (
        viewer_user_id
        if viewer_user_id is None or isinstance(viewer_user_id, UUID)
        else UUID(str(viewer_user_id))
    )

    stmt = _select_activities_by_canonical_url(
        runtime.models,
        canonical_url,
        viewer_id=viewer_id,
    )
    rows = list(db.scalars(stmt).all())
    if len(rows) == 1:
        sole_id = rows[0]
        return sole_id if isinstance(sole_id, UUID) else UUID(str(sole_id))
    return None


def _edit_field_group(attribute: str) -> ActivityField | None:
    if attribute == "sessions":
        return ActivityField.SESSIONS
    return next((field for field, columns in FIELD_COLUMNS.items() if attribute in columns), None)


def _raise_edit_error(
    io: _CatalogMutationIO, message_vi: str, field: ActivityField | None = None
) -> NoReturn:
    error = io.validation_error_factory(message_vi, {field.value: message_vi} if field else {})
    if not isinstance(error, Exception):
        raise TypeError("validation_error_factory must return an exception")
    raise error


def _validated_user_edit(edit: ActivityEdit, io: _CatalogMutationIO) -> ActivityEdit:
    """Revalidate mutable inputs without losing omitted-vs-explicit-None."""
    if not isinstance(edit, ActivityEdit):
        _raise_edit_error(io, "Dữ liệu chỉnh sửa hoạt động chưa hợp lệ.")
    for name in ActivityEdit.model_fields:
        if name in edit.model_fields_set:
            try:
                _validate_finite_recursive(getattr(edit, name))
            except ValueError:
                _raise_edit_error(io, "Giá trị hoặc múi giờ chưa hợp lệ.", _edit_field_group(name))
    try:
        clean = ActivityEdit.model_validate(
            edit.model_dump(mode="python", exclude_unset=True, warnings=False)
        )
    except DTOValidationError as exc:
        location = exc.errors()[0]["loc"]
        field = _edit_field_group(str(location[0])) if location else None
        _raise_edit_error(io, "Dữ liệu chỉnh sửa hoạt động chưa hợp lệ.", field)
    if "start_has_time" in clean.model_fields_set and clean.start_has_time is None:
        # P05 remains a consumer-boundary gate; None is NOT coerced to False.
        _raise_edit_error(
            io,
            "Chưa thể xóa riêng thông tin có giờ. Hãy chọn rõ có giờ hoặc chỉ có ngày.",
            ActivityField.START,
        )
    if "title" in clean.model_fields_set and clean.title is None:
        _raise_edit_error(io, "Tên hoạt động không được để trống.", ActivityField.TITLE)
    return clean


def _field_payload(activity: ActivityDTO, field: ActivityField) -> dict[str, Any]:
    columns = ("sessions",) if field == ActivityField.SESSIONS else FIELD_COLUMNS[field]
    return {column: _to_json_value(getattr(activity, column)) for column in columns}


logger = logging.getLogger(__name__)


def _validate_projected_chronology(projected: ActivityDTO, io: _CatalogMutationIO) -> None:
    """Reject end_at < start_at on the combined parent or any session before writing."""
    for item in (projected, *projected.sessions):
        if item.start_at is not None and item.end_at is not None and item.end_at < item.start_at:
            _raise_edit_error(
                io,
                "Thời gian kết thúc không được trước thời gian bắt đầu.",
                ActivityField.END if item is projected else ActivityField.SESSIONS,
            )


def _project_user_edit(
    existing: ActivityDTO, edit: ActivityEdit, io: _CatalogMutationIO
) -> tuple[ActivityDTO, list[FieldChange]]:
    """Prepare all content/history before touching ORM objects; no fuzzy equality."""
    payload = existing.model_dump(mode="python")
    empty_values = {
        "roles_offered": [],
        "tags": [],
        "explicit_drl": [],
        "eligibility": EligibilityConstraints(),
        "attendance_requirement": AttendanceRequirement.UNKNOWN,
    }
    for name in ActivityEdit.model_fields:
        if name not in edit.model_fields_set or name == "sessions":
            continue
        value = getattr(edit, name)
        payload[name] = deepcopy(
            empty_values[name] if value is None and name in empty_values else value
        )
    if "sessions" in edit.model_fields_set:
        old_sessions = {session.id: session for session in existing.sessions}
        seen: set[UUID] = set()
        sessions = []
        for session in edit.sessions or []:
            if session.id is not None:
                if session.id not in old_sessions or session.id in seen:
                    _raise_edit_error(
                        io,
                        "Buổi học không thuộc hoạt động này hoặc bị lặp.",
                        ActivityField.SESSIONS,
                    )
                seen.add(session.id)
            sessions.append(
                dict(
                    session.model_dump(mode="python"),
                    id=session.id or uuid4(),
                    # SessionEdit cannot edit campus_code; retain it for addressed rows.
                    campus_code=old_sessions[session.id].campus_code if session.id else None,
                )
            )
        payload["sessions"] = sessions
    try:
        projected = ActivityDTO.model_validate(payload)
        _validate_finite_recursive(projected)
        _validate_content(projected)
    except DTOValidationError as exc:
        location = exc.errors()[0]["loc"]
        field = _edit_field_group(str(location[0])) if location else None
        _raise_edit_error(io, "Kết quả chỉnh sửa chưa hợp lệ.", field)
    except ValueError:
        field = (
            ActivityField.SESSIONS if "sessions" in edit.model_fields_set else ActivityField.START
        )
        _raise_edit_error(io, "Thời gian hoặc giá trị chỉnh sửa chưa hợp lệ.", field)
    _validate_projected_chronology(projected, io)
    return projected, _content_changes(existing, projected)


def _content_changes(existing: ActivityDTO, projected: ActivityDTO) -> list[FieldChange]:
    """Strict whole-field content history, shared by edits and explicit merges."""
    changes = []
    for field in FIELD_COLUMNS:
        if field == ActivityField.STATUS:
            continue
        old = _field_payload(existing, field)
        new = _field_payload(projected, field)
        if old != new:
            # Raw audit history keeps whole composite groups and session UUIDs.
            changes.append(
                FieldChange(
                    field=field,
                    old=next(iter(old.values())) if len(old) == 1 else old,
                    new=next(iter(new.values())) if len(new) == 1 else new,
                )
            )
    return changes


_SCHEDULE_FIELDS = frozenset({ActivityField.START, ActivityField.END, ActivityField.SESSIONS})


def _can_resume_schedule(
    existing: ActivityDTO,
    projected: ActivityDTO,
    *,
    accepted_fields: frozenset[ActivityField] = frozenset(),
    confirmed_schedule: bool = False,
) -> bool:
    """Resume a held schedule only after explicit confirmation or a trusted change in time."""
    if existing.status != ActivityStatus.PUBLISHED or not existing.schedule_postponed:
        return False
    slots = (projected, *projected.sessions)
    if not any(slot.start_at is not None for slot in slots) or any(
        slot.start_at is not None and slot.end_at is not None and slot.end_at < slot.start_at
        for slot in slots
    ):
        return False
    if confirmed_schedule:
        return True
    if projected.start_at is not None and (
        (ActivityField.START in accepted_fields and projected.start_at != existing.start_at)
        or (
            ActivityField.END in accepted_fields
            and projected.end_at is not None
            and projected.end_at != existing.end_at
        )
    ):
        return True
    if ActivityField.SESSIONS not in accepted_fields:
        return False
    old_starts = {session.start_at for session in existing.sessions}
    old_ranges = {(session.start_at, session.end_at) for session in existing.sessions}
    return any(
        session.start_at is not None
        and (
            session.start_at not in old_starts
            or (session.end_at is not None and (session.start_at, session.end_at) not in old_ranges)
        )
        for session in projected.sessions
    )


def apply_user_changes(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    edit: ActivityEdit,
    reason: RevisionReason,
) -> RevisionDTO | None:
    """Apply explicit user fields, one revision and a typed queued event; never commit."""
    return _apply_activity_changes(db, actor_user_id, activity_id, edit, reason)


_YEAR_INFERRED_CODE = "year_inferred"


def _reconcile_year_inferred(
    existing: ActivityDTO,
    projected: ActivityDTO,
    resolved_fields: frozenset[ActivityField],
) -> tuple[list[FieldWarning], bool]:
    """Clear per-field year_inferred warnings only for date fields explicitly edited or confirmed.

    Preserves warnings on untouched date fields. For legacy rows with `year_inferred=True`
    but no per-field `year_inferred` warning entries, only clears the flag conservatively when
    every present date field on the projected activity has been resolved.
    """
    existing_warnings = list(existing.warnings)
    if not existing.year_inferred and not any(
        w.code == _YEAR_INFERRED_CODE for w in existing_warnings
    ):
        return existing_warnings, False

    had_inferred_warnings = any(w.code == _YEAR_INFERRED_CODE for w in existing_warnings)
    remaining = [
        w
        for w in existing_warnings
        if not (w.code == _YEAR_INFERRED_CODE and w.field in resolved_fields)
    ]
    if had_inferred_warnings:
        return remaining, any(w.code == _YEAR_INFERRED_CODE for w in remaining)

    # Legacy fallback (year_inferred=True without per-field warnings): be conservative.
    present_date_fields: set[ActivityField] = set()
    if projected.start_at is not None:
        present_date_fields.add(ActivityField.START)
    if projected.end_at is not None:
        present_date_fields.add(ActivityField.END)
    if projected.sessions:
        present_date_fields.add(ActivityField.SESSIONS)
    if projected.registration_deadline is not None:
        present_date_fields.add(ActivityField.REGISTRATION_DEADLINE)
    if present_date_fields and present_date_fields <= resolved_fields:
        return remaining, False
    return remaining, existing.year_inferred


def _apply_activity_changes(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    edit: ActivityEdit,
    reason: RevisionReason,
    *,
    expected_updated_at: datetime | None = None,
    resume_postponed: bool = False,
) -> RevisionDTO | None:
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None:
        raise RuntimeError("Catalog mutation IO is not configured; M1 platform binding is pending")
    try:
        requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
        actor_id = (
            actor_user_id
            if actor_user_id is None or isinstance(actor_user_id, UUID)
            else UUID(str(actor_user_id))
        )
        revision_reason = RevisionReason(reason)
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin yêu cầu chỉnh sửa chưa hợp lệ.")
    is_admin_edit = (
        revision_reason == RevisionReason.ADMIN_MODERATION and expected_updated_at is not None
    )
    if (
        not is_admin_edit
        and revision_reason
        not in (
            RevisionReason.CONFLICT_RESOLUTION,
            RevisionReason.REPORT_CORRECTION,
            RevisionReason.SUBMITTER_EDIT,
        )
    ) or (actor_id is None and revision_reason != RevisionReason.REPORT_CORRECTION):
        _raise_edit_error(io, "Lý do hoặc người thực hiện chỉnh sửa chưa hợp lệ.")
    clean_edit = _validated_user_edit(edit, io)
    models = runtime.models
    parent = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == requested_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if parent is None or _snapshot_fields(parent, ("id",))["id"] != requested_id:
        _raise_activity_not_found(runtime)
    if is_admin_edit:
        _check_reviewed_version(parent.updated_at, expected_updated_at)
        if parent.status not in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW):
            raise InvalidStateError("Chỉ có thể sửa hoạt động đã công bố hoặc đang chờ duyệt.")
    elif (
        revision_reason == RevisionReason.SUBMITTER_EDIT
        and parent.status != ActivityStatus.PUBLISHED
    ):
        raise InvalidStateError("Chỉ có thể chỉnh sửa trực tiếp hoạt động đã công bố.")
    session_rows = db.scalars(
        _select_activity_sessions(models, requested_id).execution_options(populate_existing=True)
    ).all()
    for session in session_rows:
        if _snapshot_fields(session, ("activity_id",))["activity_id"] != requested_id:
            raise ValueError("Session result is outside the activity mutation scope")
    # URLs and M5 basis do not participate in editable content, so no reads for them.
    existing = _activity_dto_from_row(
        parent, sessions=session_rows, source_urls=[], overall_basis=None
    )
    projected, changes = _project_user_edit(existing, clean_edit, io)
    if resume_postponed:
        if existing.status != ActivityStatus.PUBLISHED or not existing.schedule_postponed:
            raise InvalidStateError("Chỉ có thể gỡ hoãn cho hoạt động đang tạm hoãn.")
        if not any(item.start_at is not None for item in (projected, *projected.sessions)):
            _raise_edit_error(io, "Hãy công bố lịch mới trước khi gỡ hoãn.", ActivityField.START)
        if any(
            item.start_at is not None and item.end_at is not None and item.end_at < item.start_at
            for item in (projected, *projected.sessions)
        ):
            _raise_edit_error(
                io, "Lịch đang lưu chưa hợp lệ. Hãy công bố lịch mới.", ActivityField.START
            )
    clears_postponed = _can_resume_schedule(
        existing,
        projected,
        accepted_fields=frozenset(change.field for change in changes)
        if actor_id is not None
        else frozenset(),
        confirmed_schedule=resume_postponed,
    )
    if not changes and not clears_postponed:
        return None
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    if resume_postponed:
        timestamp = max(timestamp, existing.updated_at + timedelta(microseconds=1))
    revision, result = _prepare_edit_revision(
        models,
        io,
        requested_id,
        existing,
        projected,
        changes,
        timestamp,
        actor_id,
        revision_reason,
        resumed=clears_postponed,
    )
    event = _build_activity_changed(requested_id, result, actor_id)
    # All input/content/history/event validation is complete before ORM mutations.
    if changes:
        _stage_content_edit(
            db,
            models,
            parent,
            session_rows,
            existing,
            projected,
            changes,
            timestamp,
        )
        if actor_id is not None:
            resolved = frozenset(change.field for change in changes)
            new_warnings, new_year_inferred = _reconcile_year_inferred(
                existing, projected, resolved
            )
            parent.warnings = [w.model_dump(mode="json") for w in new_warnings]
            parent.year_inferred = new_year_inferred
    else:
        parent.updated_at = timestamp
    if clears_postponed and hasattr(parent, "schedule_postponed"):
        parent.schedule_postponed = False
    return _record_schedule_revision(db, models, io, revision, result, event)


def publish_activity(
    db: Session,
    actor_user_id: UUID,
    activity_id: UUID,
    edit: ActivityEdit | None,
    confirmed_fields: list[ActivityField],
) -> ActivityDTO:
    """Publish only the actor's pending activity (docs/03 §4.4, IO §9).

    Edited content gets a user_confirmation revision/ActivityChanged. Publishing
    and confirmation metadata alone do not fabricate a content revision; they
    always produce ActivityPublished, as described by M06's confirmation flow.
    M1 queues/stamps events and dispatches after the caller commits.
    """
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog publish IO is not configured; M1 platform binding is pending")
    try:
        actor_id = actor_user_id if isinstance(actor_user_id, UUID) else UUID(str(actor_user_id))
        requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
        if not isinstance(confirmed_fields, list):
            raise TypeError("confirmed_fields must be a list")
        confirmed = list(dict.fromkeys(ActivityField(field) for field in confirmed_fields))
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin xác nhận hoạt động chưa hợp lệ.")
    clean_edit = _validated_user_edit(edit if edit is not None else ActivityEdit(), io)
    models = runtime.models
    parent = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == requested_id, models.Activity.created_by == actor_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if parent is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(parent, ("id", "created_by", "status"))
    if identity["id"] != requested_id or identity["created_by"] != actor_id:
        _raise_activity_not_found(runtime)
    if identity["status"] != ActivityStatus.PENDING_CONFIRMATION:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error
    session_rows = db.scalars(
        _select_activity_sessions(models, requested_id).execution_options(populate_existing=True)
    ).all()
    for session in session_rows:
        if _snapshot_fields(session, ("activity_id",))["activity_id"] != requested_id:
            raise ValueError("Session result is outside the activity mutation scope")
    urls = db.scalars(_select_activity_source_urls(models, requested_id)).all()
    bases = _read_overall_bases(db, runtime, [requested_id])
    existing = _activity_dto_from_row(
        parent, sessions=session_rows, source_urls=urls, overall_basis=bases.get(requested_id)
    )
    projected, changes = _project_user_edit(existing, clean_edit, io)
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    revision = revision_result = None
    changed_event = None
    if changes:
        revision, revision_result = _prepare_edit_revision(
            models,
            io,
            requested_id,
            existing,
            projected,
            changes,
            timestamp,
            actor_id,
            RevisionReason.USER_CONFIRMATION,
        )
        changed_event = _build_activity_changed(requested_id, revision_result, actor_id)
    sources = dict(projected.field_sources)
    sources.update((field, ValueSource.USER) for field in confirmed)
    sources.update((change.field, ValueSource.USER) for change in changes)
    sources[ActivityField.STATUS] = ValueSource.USER
    target_status = _resolve_target_status(
        db,
        submitter_user_id=actor_id,
        activity_id=requested_id,
        source_url=existing.canonical_url,
    )
    resolved_fields = frozenset(confirmed) | frozenset(change.field for change in changes)
    new_warnings, new_year_inferred = _reconcile_year_inferred(existing, projected, resolved_fields)
    payload = projected.model_dump(mode="python")
    payload.update(
        status=target_status,
        confirmed_by=actor_id,
        confirmed_at=timestamp,
        updated_at=timestamp,
        uncertain_fields=[],
        warnings=new_warnings,
        year_inferred=new_year_inferred,
        field_sources=sources,
    )
    result = ActivityDTO.model_validate(payload)
    _validate_finite_recursive(result)
    _validate_content(result)
    published_event = (
        ActivityPublished(activity_id=requested_id, actor_user_id=actor_id)
        if target_status == ActivityStatus.PUBLISHED
        else None
    )
    # The result, history and both events are valid before any staged mutations.
    if changes:
        _stage_content_edit(
            db, models, parent, session_rows, existing, projected, changes, timestamp
        )
    parent.status = target_status.value
    parent.confirmed_by = actor_id
    parent.confirmed_at = timestamp
    parent.updated_at = timestamp
    parent.uncertain_fields = []
    parent.warnings = [w.model_dump(mode="json") for w in new_warnings]
    parent.year_inferred = new_year_inferred
    parent.field_sources = {field.value: source.value for field, source in sources.items()}
    if revision is not None:
        _stage_revision(db, models, revision)
    if published_event is not None:
        io.publish(db, published_event)
    if changed_event is not None:
        io.publish(db, changed_event)
    return result


def _locked_schedule_target(
    db: Session,
    runtime: _CatalogReadRuntime,
    io: _CatalogMutationIO,
    requested_id: UUID,
    actor_id: UUID | None,
) -> Any:
    """Lock a visible activity and require a published schedule before any write."""
    assert io.invalid_state_error_factory is not None
    models = runtime.models
    stmt = (
        _select_activity_by_id(models, requested_id, viewer_id=actor_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    parent = db.scalars(stmt).one_or_none()
    if parent is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(parent, ("id", "created_by", "status"))
    if identity["id"] != requested_id:
        _raise_activity_not_found(runtime)
    readable = _can_read_mutation_target(identity["status"], identity["created_by"], actor_id)
    if not readable:
        _raise_activity_not_found(runtime)
    if identity["status"] != ActivityStatus.PUBLISHED:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error
    return parent


def set_cancelled(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    source_raw_announcement_id: UUID | None,
) -> RevisionDTO:
    """Transition a published activity to cancelled with revision and event (docs/03 §4.4).

    Only PUBLISHED -> CANCELLED is supported. Missing or non-visible activities
    raise generic NotFoundError. Already cancelled or own pending activities
    raise InvalidStateError before clock, history or event creation.
    Emits ActivityCancelled (never ActivityChanged) to the M1 queue.
    """
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog mutation IO is not configured; M1 platform binding is pending")
    try:
        requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
        actor_id = (
            actor_user_id
            if actor_user_id is None or isinstance(actor_user_id, UUID)
            else UUID(str(actor_user_id))
        )
        raw_id = (
            source_raw_announcement_id
            if source_raw_announcement_id is None or isinstance(source_raw_announcement_id, UUID)
            else UUID(str(source_raw_announcement_id))
        )
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin hủy hoạt động chưa hợp lệ.")

    models = runtime.models
    parent = _locked_schedule_target(db, runtime, io, requested_id, actor_id)

    raw_sources = _snapshot_fields(parent, ("field_sources",))["field_sources"]
    if not isinstance(raw_sources, Mapping):
        raise TypeError("Persisted field_sources must be a mapping")
    # Validate all metadata before staging the status update, not after it.
    sources = {
        ActivityField(field).value: ValueSource(source).value
        for field, source in raw_sources.items()
    }
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)

    change = FieldChange(
        field=ActivityField.STATUS,
        old=ActivityStatus.PUBLISHED.value,
        new=ActivityStatus.CANCELLED.value,
    )
    display_changes = [
        FieldChange(
            field=ActivityField.STATUS,
            old="Đã công bố",
            new="Đã hủy",
        )
    ]
    val_source = ValueSource.USER if actor_id is not None else ValueSource.AI
    revision, result = _build_revision(
        models,
        io,
        requested_id,
        [change],
        display_changes,
        timestamp,
        actor_id,
        RevisionReason.CANCELLATION,
        value_source=val_source,
        source_raw_announcement_id=raw_id,
    )
    cancelled_event = _build_activity_cancelled(requested_id, result.id, actor_id)

    parent.status = ActivityStatus.CANCELLED.value
    if hasattr(parent, "schedule_postponed"):
        parent.schedule_postponed = False
    parent.updated_at = timestamp
    sources[ActivityField.STATUS.value] = val_source.value
    parent.field_sources = sources
    return _record_schedule_revision(db, models, io, revision, result, cancelled_event)


def set_postponed(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    source_raw_announcement_id: UUID | None,
) -> RevisionDTO | None:
    """Mark a published activity as postponed awaiting a new schedule; never commit.

    Preserves existing start_at/end_at/sessions for reference while setting
    ``schedule_postponed=True`` so web, Discord and tracker reminders clearly
    distinguish a postponed activity from an ordinary unknown-time activity.
    Idempotent: calling again on an already-postponed published activity returns
    ``None`` without creating duplicate revisions or events.
    Emits ``ActivityChanged`` (changed_fields=[START], significant=True) via M1's
    after-commit event queue.
    """
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog mutation IO is not configured; M1 platform binding is pending")
    try:
        requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
        actor_id = (
            actor_user_id
            if actor_user_id is None or isinstance(actor_user_id, UUID)
            else UUID(str(actor_user_id))
        )
        raw_id = (
            source_raw_announcement_id
            if source_raw_announcement_id is None or isinstance(source_raw_announcement_id, UUID)
            else UUID(str(source_raw_announcement_id))
        )
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin tạm hoãn hoạt động chưa hợp lệ.")

    models = runtime.models
    parent = _locked_schedule_target(db, runtime, io, requested_id, actor_id)

    if _read_schedule_postponed(parent):
        return None

    snap = _snapshot_fields(parent, ("field_sources", "start_at", "start_has_time"))
    raw_sources = snap["field_sources"]
    if not isinstance(raw_sources, Mapping):
        raise TypeError("Persisted field_sources must be a mapping")
    for field, source in raw_sources.items():
        ActivityField(field)
        ValueSource(source)
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)

    old_start_json = _to_json_value(
        {"start_at": snap["start_at"], "start_has_time": snap["start_has_time"]}
    )
    change = FieldChange(
        field=ActivityField.START,
        old=old_start_json,
        new={"schedule_postponed": True},
    )
    display_changes = [
        FieldChange(
            field=ActivityField.START,
            old=_format_conflict_display(ActivityField.START, old_start_json, io.field_labels),
            new="Tạm hoãn · Chưa công bố thời gian mới",
        )
    ]
    val_source = ValueSource.USER if actor_id is not None else ValueSource.AI
    revision_reason = (
        RevisionReason.CONFLICT_RESOLUTION if actor_id is not None else RevisionReason.REFETCH
    )
    revision, result = _build_revision(
        models,
        io,
        requested_id,
        [change],
        display_changes,
        timestamp,
        actor_id,
        revision_reason,
        value_source=val_source,
        source_raw_announcement_id=raw_id,
    )
    changed_event = _build_activity_changed(requested_id, result, actor_id)

    parent.schedule_postponed = True
    parent.updated_at = timestamp
    return _record_schedule_revision(db, models, io, revision, result, changed_event)


def reject_activity(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    reason: RejectReason,
) -> None:
    """Transition a pending activity to rejected with metadata only (docs/03 §4.4).

    Only PENDING_CONFIRMATION is supported. Known actors must own the row;
    wrong actor or missing rows raise generic NotFoundError. Non-pending rows
    raise InvalidStateError. Anonymous system caller (actor_user_id=None)
    may reject pending activities (e.g. expired). No revision or event is produced.
    """
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog mutation IO is not configured; M1 platform binding is pending")
    try:
        requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
        actor_id = (
            actor_user_id
            if actor_user_id is None or isinstance(actor_user_id, UUID)
            else UUID(str(actor_user_id))
        )
        reject_reason = RejectReason(reason)
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin từ chối hoạt động chưa hợp lệ.")

    models = runtime.models
    stmt = (
        select(models.Activity)
        .where(models.Activity.id == requested_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if actor_id is not None:
        stmt = stmt.where(models.Activity.created_by == actor_id)
    parent = db.scalars(stmt).one_or_none()
    if parent is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(parent, ("id", "created_by", "status"))
    if identity["id"] != requested_id:
        _raise_activity_not_found(runtime)
    if actor_id is not None and identity["created_by"] != actor_id:
        _raise_activity_not_found(runtime)
    if identity["status"] != ActivityStatus.PENDING_CONFIRMATION:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error

    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)

    parent.status = ActivityStatus.REJECTED.value
    parent.reject_reason = reject_reason.value
    parent.updated_at = timestamp


def _project_merge_choices(
    target: ActivityDTO,
    source: ActivityDTO,
    choices: Mapping[ActivityField, str],
) -> tuple[ActivityDTO, list[FieldChange], set[ActivityField]]:
    """Apply explicit source choices with extraction null-keep, not edit clears."""
    payload = target.model_dump(mode="python")
    confirmed: set[ActivityField] = set()
    for field, choice in choices.items():
        if choice != "new":
            continue
        if field == ActivityField.START and source.start_at is None:
            continue
        if field == ActivityField.SESSIONS:
            available = list(target.sessions)
            result = []
            for incoming in source.sessions:
                match = next(
                    (
                        old
                        for old in available
                        if _session_content_tuple(old) == _session_content_tuple(incoming)
                    ),
                    None,
                )
                if match is not None:
                    available.remove(match)
                result.append(
                    incoming.model_copy(
                        update={"id": match.id if match is not None else uuid4()}, deep=True
                    )
                )
            payload["sessions"] = result
            confirmed.add(field)
            continue
        supplied = False
        for column in FIELD_COLUMNS[field]:
            value = getattr(source, column)
            if value is not None:
                payload[column] = deepcopy(value)
                supplied = True
        if supplied:
            confirmed.add(field)
    projected = ActivityDTO.model_validate(payload)
    _validate_finite_recursive(projected)
    _validate_content(projected)
    return projected, _content_changes(target, projected), confirmed


def _plan_source_link_moves(
    rows: Sequence[Any], from_id: UUID, into_id: UUID, io: _CatalogMutationIO
) -> tuple[list[Any], list[tuple[Any, dict[str, Any]]], list[Any]]:
    """Reconcile owned unique pairs without silently discarding a source alias."""
    by_owner: dict[UUID, dict[UUID, tuple[Any, dict[str, Any]]]] = {from_id: {}, into_id: {}}
    seen_ids: set[UUID] = set()
    for row in rows:
        values = _snapshot_fields(
            row,
            ("id", "activity_id", "raw_announcement_id", "url", "first_seen_at", "last_seen_at"),
        )
        owner, raw_id = values["activity_id"], values["raw_announcement_id"]
        if owner not in by_owner:
            raise ValueError("Source link is outside the merge scope")
        if not all(
            isinstance(values[key], UUID) for key in ("id", "activity_id", "raw_announcement_id")
        ):
            raise TypeError("Source link identities must be UUIDs")
        if values["id"] in seen_ids or raw_id in by_owner[owner]:
            raise ValueError("Duplicate source identity or unique pair in merge result")
        if not all(isinstance(values[key], datetime) for key in ("first_seen_at", "last_seen_at")):
            raise TypeError("Source link timestamps must be timezone-aware UTC datetimes")
        if values["url"] is not None and not isinstance(values["url"], str):
            raise TypeError("Persisted source URL must be a string or None")
        seen_ids.add(values["id"])
        by_owner[owner][raw_id] = (row, values)
    moves, updates, deletes = [], [], []
    for raw_id, (row, values) in by_owner[from_id].items():
        match = by_owner[into_id].get(raw_id)
        if match is None:
            moves.append(row)
            continue
        old, target = match
        if (
            target["url"] is not None
            and values["url"] is not None
            and target["url"] != values["url"]
        ):
            _raise_edit_error(io, "Cùng một nguồn có hai liên kết khác nhau; chưa thể gộp an toàn.")
        updates.append(
            (
                old,
                {
                    "url": target["url"] if target["url"] is not None else values["url"],
                    "first_seen_at": min(target["first_seen_at"], values["first_seen_at"]),
                    "last_seen_at": max(target["last_seen_at"], values["last_seen_at"]),
                },
            )
        )
        deletes.append(row)
    return moves, updates, deletes


def _compare_activities_for_merge(
    existing: ActivityDTO,
    source: ActivityDTO,
    *,
    field_labels: Mapping[ActivityField, str],
) -> list[FieldConflict]:
    """[pure] Compute differing fields between an existing target and a pending duplicate source.

    Returns an empty list when the pending source carries no differing non-null values
    (safe to merge source links directly). For any field where the pending source proposes
    a different value, returns a `FieldConflict` using M6's Vietnamese display formatting.
    """
    conflicts: list[FieldConflict] = []
    for field, columns in FIELD_COLUMNS.items():
        if field == ActivityField.STATUS:
            continue
        existing_source = existing.field_sources.get(field, ValueSource.AI)

        if field == ActivityField.SESSIONS:
            if not source.sessions:
                continue
            old_tuples = [_session_content_tuple(s) for s in existing.sessions]
            new_tuples = [_session_content_tuple(s) for s in source.sessions]
            if old_tuples == new_tuples:
                continue
            if _sessions_equivalent_after_format_normalization(existing.sessions, source.sessions):
                continue
            old_json = _to_json_value(existing.sessions)
            new_json = _to_json_value(source.sessions)
            conflicts.append(
                FieldConflict(
                    field=field,
                    existing=old_json,
                    new=new_json,
                    existing_source=existing_source,
                    existing_display_vi=_format_conflict_display(
                        field, {"sessions": old_json}, field_labels
                    ),
                    new_display_vi=_format_conflict_display(
                        field, {"sessions": new_json}, field_labels
                    ),
                )
            )
            continue

        if field == ActivityField.START:
            if source.start_at is None:
                continue
            if (
                source.start_at == existing.start_at
                and source.start_has_time == existing.start_has_time
            ):
                continue
            old_map = {"start_at": existing.start_at, "start_has_time": existing.start_has_time}
            new_map = {"start_at": source.start_at, "start_has_time": source.start_has_time}
            old_json = _to_json_value(old_map)
            new_json = _to_json_value(new_map)
            conflicts.append(
                FieldConflict(
                    field=field,
                    existing=old_json,
                    new=new_json,
                    existing_source=existing_source,
                    existing_display_vi=_format_conflict_display(field, old_json, field_labels),
                    new_display_vi=_format_conflict_display(field, new_json, field_labels),
                )
            )
            continue

        if field == ActivityField.LOCATION:
            old_map = {col: getattr(existing, col) for col in columns}
            new_map = {col: getattr(source, col) for col in columns}
            if not any(val is not None and val != old_map[col] for col, val in new_map.items()):
                continue
            effective_new = {
                col: new_map[col] if new_map[col] is not None else old_map[col] for col in columns
            }
            old_json = _to_json_value(old_map)
            new_json = _to_json_value(new_map)
            effective_json = _to_json_value(effective_new)
            conflicts.append(
                FieldConflict(
                    field=field,
                    existing=old_json,
                    new=new_json,
                    existing_source=existing_source,
                    existing_display_vi=_format_conflict_display(field, old_json, field_labels),
                    new_display_vi=_format_conflict_display(field, effective_json, field_labels),
                )
            )
            continue

        col = columns[0]
        old_val = getattr(existing, col)
        new_val = getattr(source, col)
        if new_val is None or new_val == old_val:
            continue
        if field == ActivityField.ELIGIBILITY and new_val == EligibilityConstraints():
            continue
        if field in (ActivityField.TAGS, ActivityField.ROLES) and (
            not new_val or set(new_val) == set(old_val)
        ):
            continue
        if field == ActivityField.EXPLICIT_DRL and not new_val:
            continue
        if (
            field == ActivityField.ATTENDANCE
            and new_val == AttendanceRequirement.UNKNOWN
            and old_val != AttendanceRequirement.UNKNOWN
        ):
            continue

        old_json = _to_json_value(old_val)
        new_json = _to_json_value(new_val)
        conflicts.append(
            FieldConflict(
                field=field,
                existing=old_json,
                new=new_json,
                existing_source=existing_source,
                existing_display_vi=_format_same_display(
                    field, {col: old_json}, field_labels, for_confirmation=True
                ),
                new_display_vi=_format_same_display(
                    field, {col: new_json}, field_labels, for_confirmation=True
                ),
            )
        )
    return conflicts


def compare_for_merge(
    db: Session,
    actor_user_id: UUID,
    from_activity_id: UUID,
    into_activity_id: UUID,
) -> list[FieldConflict]:
    """Compare the actor's pending duplicate against a visible target before merging; never commits."""
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog merge IO is not configured; M1 platform binding is pending")
    try:
        actor = actor_user_id if isinstance(actor_user_id, UUID) else UUID(str(actor_user_id))
        from_id = (
            from_activity_id if isinstance(from_activity_id, UUID) else UUID(str(from_activity_id))
        )
        into_id = (
            into_activity_id if isinstance(into_activity_id, UUID) else UUID(str(into_activity_id))
        )
        if from_id == into_id:
            raise ValueError("Distinct activities are required")
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin so sánh gộp hoạt động chưa hợp lệ.")
    source = get_activity(db, from_id, viewer_user_id=actor)
    if source.created_by != actor:
        _raise_activity_not_found(runtime)
    if source.status != ActivityStatus.PENDING_CONFIRMATION:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error
    existing = get_activity(db, into_id, viewer_user_id=actor)
    return _compare_activities_for_merge(existing, source, field_labels=io.field_labels)


def merge_into(
    db: Session,
    actor_user_id: UUID,
    from_activity_id: UUID,
    into_activity_id: UUID,
    field_choices: dict[ActivityField, Literal["existing", "new"]],
) -> RevisionDTO | None:
    """Merge the actor's pending record into a visible target, without committing.

    Two sorted parent locks precede content and source snapshots. Source choices
    retain null-keep semantics; they do not express ActivityEdit explicit clears.
    M8/M9/M7 reconcile their own state after the typed ActivityMerged event.
    """
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog merge IO is not configured; M1 platform binding is pending")
    try:
        actor = actor_user_id if isinstance(actor_user_id, UUID) else UUID(str(actor_user_id))
        from_id = (
            from_activity_id if isinstance(from_activity_id, UUID) else UUID(str(from_activity_id))
        )
        into_id = (
            into_activity_id if isinstance(into_activity_id, UUID) else UUID(str(into_activity_id))
        )
        if from_id == into_id or not isinstance(field_choices, dict):
            raise ValueError("Distinct activities and field choices are required")
        choices = {ActivityField(field): value for field, value in field_choices.items()}
        if ActivityField.STATUS in choices or any(
            value not in ("existing", "new") for value in choices.values()
        ):
            raise ValueError("Invalid activity field choice")
    except (ValueError, TypeError, AttributeError):
        _raise_edit_error(io, "Thông tin gộp hoạt động chưa hợp lệ.")
    models = runtime.models
    activity = models.Activity
    parents = db.scalars(
        select(activity)
        .where(
            or_(
                and_(activity.id == from_id, activity.created_by == actor),
                _select_activity_by_id(models, into_id, viewer_id=actor).whereclause,
            )
        )
        .options(defer(activity.embedding))
        .order_by(activity.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    by_id = {_snapshot_fields(row, ("id",))["id"]: row for row in parents}
    if len(by_id) != len(parents) or not set(by_id) <= {from_id, into_id}:
        raise ValueError("Parent results are outside the unique merge scope")
    source_row = by_id.get(from_id)
    if source_row is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(source_row, ("created_by", "status"))
    if identity["created_by"] != actor:
        _raise_activity_not_found(runtime)
    if identity["status"] != ActivityStatus.PENDING_CONFIRMATION:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error
    target_row = by_id.get(into_id)
    if target_row is None:
        _raise_activity_not_found(runtime)
    identity = _snapshot_fields(target_row, ("created_by", "status"))
    visible = _can_read_mutation_target(identity["status"], identity["created_by"], actor)
    if not visible:
        _raise_activity_not_found(runtime)
    ids = sorted([from_id, into_id])
    sessions: dict[UUID, list[Any]] = {key: [] for key in ids}
    seen_sessions: set[UUID] = set()
    for row in db.scalars(
        _select_sessions_for_activities(models, ids).execution_options(populate_existing=True)
    ).all():
        values = _snapshot_fields(row, ("id", "activity_id"))
        if values["activity_id"] not in sessions or values["id"] in seen_sessions:
            raise ValueError("Session result is outside the unique merge scope")
        seen_sessions.add(values["id"])
        sessions[values["activity_id"]].append(row)
    link = models.ActivitySourceLink
    links = db.scalars(
        select(link)
        .where(link.activity_id.in_(ids))
        .order_by(link.activity_id, link.first_seen_at, link.id)
        .execution_options(populate_existing=True)
    ).all()
    moves, link_updates, link_deletes = _plan_source_link_moves(links, from_id, into_id, io)
    urls = {
        key: [row.url for row in links if row.activity_id == key and row.url is not None]
        for key in ids
    }
    source = _activity_dto_from_row(
        source_row, sessions=sessions[from_id], source_urls=urls[from_id], overall_basis=None
    )
    existing = _activity_dto_from_row(
        target_row, sessions=sessions[into_id], source_urls=urls[into_id], overall_basis=None
    )
    projected, changes, confirmed = _project_merge_choices(existing, source, choices)
    clears_postponed = _can_resume_schedule(
        existing,
        projected,
        accepted_fields=frozenset(
            change.field for change in changes if choices.get(change.field) == "new"
        ),
    )
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    revision = result = changed = None
    if changes:
        revision, result = _prepare_edit_revision(
            models,
            io,
            into_id,
            existing,
            projected,
            changes,
            timestamp,
            actor,
            RevisionReason.MERGE,
            resumed=clears_postponed,
        )
        changed = _build_activity_changed(into_id, result, actor)
    merged = ActivityMerged(from_activity_id=from_id, into_activity_id=into_id, actor_user_id=actor)
    sources = dict(existing.field_sources)
    sources.update((field, ValueSource.USER) for field in confirmed)
    # All decisions, source metadata, history and events are valid before writes.
    if changes:
        _stage_content_edit(
            db, models, target_row, sessions[into_id], existing, projected, changes, timestamp
        )
    if clears_postponed:
        target_row.schedule_postponed = False
    if sources != existing.field_sources:
        target_row.field_sources = {field.value: value.value for field, value in sources.items()}
        target_row.updated_at = timestamp
    for row in moves:
        row.activity_id = into_id
    for row, values in link_updates:
        for column, value in values.items():
            setattr(row, column, value)
    for row in link_deletes:
        db.delete(row)
    source_row.status = ActivityStatus.REJECTED.value
    source_row.reject_reason = RejectReason.MERGED.value
    source_row.merged_into_id = into_id
    source_row.updated_at = timestamp
    if revision is not None:
        _stage_revision(db, models, revision)
        if models.server_defaults:
            db.flush()
            result = _revision_dto_from_row(revision)
    io.publish(db, merged)
    if changed is not None:
        io.publish(db, changed)
    return result


def _stage_revision(db: Session, models: _CatalogModelsBundle, revision: Any) -> None:
    if models.server_defaults:
        del revision.created_at
    db.add(revision)


def _stage_new_activity(db: Session, models: _CatalogModelsBundle, row: Any) -> None:
    if models.server_defaults:
        del row.created_at
        del row.updated_at
        for link in row.source_links:
            del link.first_seen_at
            del link.last_seen_at
    db.add(row)
    db.flush()


def _build_revision(
    models: _CatalogModelsBundle,
    io: _CatalogMutationIO,
    requested_id: UUID,
    changes: Sequence[FieldChange],
    display_changes: Sequence[FieldChange],
    timestamp: datetime,
    actor_id: UUID | None,
    revision_reason: RevisionReason,
    *,
    value_source: ValueSource = ValueSource.USER,
    source_raw_announcement_id: UUID | None = None,
) -> tuple[Any, RevisionDTO]:
    """Build validated history/summary before staging any ORM mutations."""
    classification = classify_changes(changes)
    summary_text: str | None = None
    if io.change_summary_fn is not None:
        # A callback cannot erase the original display data used by P0 fallback.
        raw_summary = io.change_summary_fn(deepcopy(list(display_changes)))
        if raw_summary is not None:
            if not isinstance(raw_summary, str):
                raise TypeError(
                    f"change_summary_fn must return str or None, got {type(raw_summary).__name__}"
                )
            summary_text = "".join(raw_summary)  # Strip any Markup/string-subclass safety flag.
    if summary_text is None:
        summary_text = template_change_summary(display_changes, field_labels=io.field_labels)
    revision = models.ActivityRevision(
        id=uuid4(),
        activity_id=requested_id,
        changes=_to_json_value(changes),
        value_source=value_source.value,
        is_significant=classification.is_significant,
        drl_relevant=classification.drl_relevant,
        change_summary=summary_text,
        source_raw_announcement_id=source_raw_announcement_id,
        changed_by=actor_id,
        reason=revision_reason.value,
        created_at=timestamp,
    )
    result = _revision_dto_from_row(revision)
    return revision, result


def _record_schedule_revision(
    db: Session,
    models: _CatalogModelsBundle,
    io: _CatalogMutationIO,
    revision: Any,
    result: RevisionDTO,
    event: ActivityChanged | ActivityCancelled,
) -> RevisionDTO:
    """Stage history and queue its event in the caller's transaction."""
    _stage_revision(db, models, revision)
    if models.server_defaults:
        db.flush()
        result = _revision_dto_from_row(revision)
    io.publish(db, event)
    return result


def _source_refresh_statement(
    models: _CatalogModelsBundle,
    activity_id: UUID,
    raw_id: UUID,
    url: str | None,
    timestamp: datetime,
) -> Insert:
    """Refresh one activity/source pair without duplicating that source link."""
    source = models.ActivitySourceLink
    return (
        pg_insert(source)
        .values(
            id=uuid4(),
            activity_id=activity_id,
            raw_announcement_id=raw_id,
            url=url,
            **(
                {}
                if models.server_defaults
                else {"first_seen_at": timestamp, "last_seen_at": timestamp}
            ),
        )
        .on_conflict_do_update(
            index_elements=[source.activity_id, source.raw_announcement_id],
            set_={"last_seen_at": timestamp},
        )
    )


def _resume_schedule_changes(
    existing: ActivityDTO,
    projected: ActivityDTO,
    changes: Sequence[FieldChange],
    displays: Sequence[FieldChange],
    field_labels: Mapping[ActivityField, str],
) -> tuple[list[FieldChange], list[FieldChange]]:
    """Audit the transition separately from content writes and field provenance."""
    start_payload = _field_payload(projected, ActivityField.START)
    start_display = (
        _format_conflict_display(ActivityField.START, start_payload, field_labels)
        if projected.start_at is not None
        else "Xem lịch từng buổi"
    )
    change = FieldChange(
        field=ActivityField.START,
        old={"schedule_postponed": True, **_field_payload(existing, ActivityField.START)},
        new=start_payload,
    )
    display = FieldChange(
        field=ActivityField.START,
        old="Tạm hoãn · Chưa công bố thời gian mới",
        new=f"Đã gỡ hoãn · {start_display}",
    )
    return (
        [change, *(item for item in changes if item.field != ActivityField.START)],
        [display, *(item for item in displays if item.field != ActivityField.START)],
    )


def _prepare_edit_revision(
    models: _CatalogModelsBundle,
    io: _CatalogMutationIO,
    requested_id: UUID,
    existing: ActivityDTO,
    projected: ActivityDTO,
    changes: Sequence[FieldChange],
    timestamp: datetime,
    actor_id: UUID | None,
    revision_reason: RevisionReason,
    *,
    resumed: bool = False,
) -> tuple[Any, RevisionDTO]:
    """Build validated history/summary before staging any ORM mutations."""
    display_changes = [
        FieldChange(
            field=change.field,
            old=_format_conflict_display(
                change.field, _field_payload(existing, change.field), io.field_labels
            ),
            new=_format_conflict_display(
                change.field, _field_payload(projected, change.field), io.field_labels
            ),
        )
        for change in changes
    ]
    if resumed:
        changes, display_changes = _resume_schedule_changes(
            existing, projected, changes, display_changes, io.field_labels
        )
    return _build_revision(
        models,
        io,
        requested_id,
        changes,
        display_changes,
        timestamp,
        actor_id,
        revision_reason,
        value_source=ValueSource.USER,
        source_raw_announcement_id=None,
    )


def _stage_content_edit(
    db: Session,
    models: _CatalogModelsBundle,
    parent: Any,
    session_rows: Sequence[Any],
    existing: ActivityDTO,
    projected: ActivityDTO,
    changes: Sequence[FieldChange],
    timestamp: datetime,
    *,
    value_source: ValueSource = ValueSource.USER,
) -> None:
    """Stage an already validated edit; the caller owns commit and event queuing."""
    sources = dict(existing.field_sources)
    old_sessions = {session.id: session for session in session_rows}
    for change in changes:
        sources[change.field] = value_source
        if change.field == ActivityField.SESSIONS:
            kept = {session.id for session in projected.sessions}
            for session_id, row in old_sessions.items():
                if session_id not in kept:
                    db.delete(row)
            for position, session in enumerate(projected.sessions):
                values = session.model_dump(mode="python")
                row = old_sessions.get(session.id)
                if row is None:
                    db.add(
                        models.ActivitySession(**values, activity_id=parent.id, position=position)
                    )
                else:
                    for column, value in values.items():
                        if column != "id":
                            setattr(row, column, value)
                    row.position = position
        else:
            for column in FIELD_COLUMNS[change.field]:
                value = getattr(projected, column)
                # TIMESTAMPTZ columns need datetime objects; JSON is for history/JSONB.
                setattr(
                    parent, column, value if isinstance(value, datetime) else _to_json_value(value)
                )
    parent.field_sources = {field.value: source.value for field, source in sources.items()}
    parent.updated_at = timestamp
    if any(change.field in (ActivityField.TITLE, ActivityField.SUMMARY) for change in changes):
        parent.embedding = None  # Never reuse a vector for an older title/summary.


def _normalize_db_utc(value: Any) -> Any:
    """Normalize aware datetimes read from PostgreSQL TIMESTAMPTZ columns to UTC.

    PostgreSQL stores TIMESTAMPTZ as a UTC instant and psycopg returns values in
    the connection's session TimeZone (for example Asia/Ho_Chi_Minh). Converting
    aware datetimes to UTC preserves the exact instant while rejecting naive ones.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"Datetime must be timezone-aware UTC: {value}")
        if value.utcoffset() != timedelta(0):
            return value.astimezone(UTC)
        return value
    if isinstance(value, dict):
        return {k: _normalize_db_utc(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_db_utc(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_normalize_db_utc(item) for item in value)
    return value


def _snapshot_fields(row: Any, names: Sequence[str]) -> dict[str, Any]:
    """Copy only declared fields, rejecting absent or unloaded ORM attributes.

    Nullable required fields must be present, even when their value is None.
    Inspecting ORM loadedness before getattr prevents deferred/expired columns
    from initiating SQL. Related collections are supplied separately by callers.
    """
    if row is None or isinstance(row, (str, bytes)):
        raise TypeError("Projection requires a loaded row or mapping")
    state = sa_inspect(row, raiseerr=False)
    if isinstance(state, InstanceState):
        missing = set(names) & state.unloaded
        if missing:
            raise ValueError("Projection requires loaded attributes: " + ", ".join(sorted(missing)))
    if isinstance(row, Mapping):
        missing = set(names) - row.keys()
        if missing:
            raise AttributeError("Missing required attributes: " + ", ".join(sorted(missing)))
        payload = {name: row[name] for name in names}
    else:
        payload = {name: getattr(row, name) for name in names}
    payload = _normalize_db_utc(payload)
    _validate_finite_recursive(payload)
    return deepcopy(payload)


def _session_dto_from_row(row: Any) -> SessionDTO:
    """Validate a complete session projection without inventing IDs or flags."""
    dto = SessionDTO.model_validate(_snapshot_fields(row, tuple(SessionDTO.model_fields)))
    _validate_finite_recursive(dto)
    if dto.start_at is not None and not dto.start_has_time:
        _validate_date_only_start(dto.start_at)
    return dto


def _read_schedule_postponed(row: Any) -> bool:
    """Read schedule_postponed strictly on persistent ORM rows while defaulting to False on transient/fake rows."""
    state = sa_inspect(row, raiseerr=False)
    if isinstance(state, InstanceState):
        if "schedule_postponed" in state.unloaded:
            if state.has_identity:
                raise ValueError("Projection requires loaded attributes: schedule_postponed")
            return False
        return bool(row.schedule_postponed)
    if isinstance(row, Mapping):
        return bool(row.get("schedule_postponed", False))
    return bool(getattr(row, "schedule_postponed", False))


def _activity_summary_from_row(
    row: Any,
    *,
    overall_basis: OverallBasis | None,
) -> ActivitySummaryDTO:
    """Build a detached summary from only its declared projection attributes."""
    names = tuple(
        name
        for name in ActivitySummaryDTO.model_fields
        if name not in {"overall_basis", "schedule_postponed"}
    )
    payload = _snapshot_fields(row, names)
    payload["schedule_postponed"] = _read_schedule_postponed(row)
    payload["overall_basis"] = overall_basis
    dto = ActivitySummaryDTO.model_validate(payload)
    _validate_finite_recursive(dto)
    if dto.start_at is not None and not dto.start_has_time:
        _validate_date_only_start(dto.start_at)
    return dto


def _activity_dto_from_row(
    row: Any,
    *,
    sessions: Sequence[Any],
    source_urls: Sequence[str],
    overall_basis: OverallBasis | None,
) -> ActivityDTO:
    """Build a detached activity with caller-loaded sessions/URLs and M5 basis.

    Preserve sequence order and duplicate URLs. None basis means no evaluation;
    visibility, queries, session ordering and platform binding remain caller work.
    """
    if isinstance(sessions, (str, bytes)) or not isinstance(sessions, Sequence):
        raise TypeError("sessions must be a sequence of loaded session objects")
    if isinstance(source_urls, (str, bytes)) or not isinstance(source_urls, Sequence):
        raise TypeError("source_urls must be a sequence of strings")
    names = tuple(
        name
        for name in ActivityDTO.model_fields
        if name not in {"sessions", "source_urls", "overall_basis", "schedule_postponed"}
    )
    payload = _snapshot_fields(row, names)
    payload.update(
        schedule_postponed=_read_schedule_postponed(row),
        sessions=[_session_dto_from_row(session) for session in sessions],
        source_urls=deepcopy(list(source_urls)),
        overall_basis=overall_basis,
    )
    dto = ActivityDTO.model_validate(payload)
    _validate_finite_recursive(dto)
    _validate_content(dto)
    return dto


def _revision_dto_from_row(row: Any) -> RevisionDTO:
    """Project exactly the public revision shape; never read actor/source metadata."""
    dto = RevisionDTO.model_validate(_snapshot_fields(row, tuple(RevisionDTO.model_fields)))
    _validate_finite_recursive(dto)
    return dto


@dataclass(frozen=True)
class _CatalogUpsertIO:
    embed_texts: Callable[..., list[list[float]]]
    unavailable_errors: tuple[type[Exception], ...]
    config: DedupConfig


_upsert_io: _CatalogUpsertIO | None = None
_upsert_io_lock = Lock()


def _bind_catalog_upsert(
    *,
    embed_texts: Callable[..., list[list[float]]],
    unavailable_errors: tuple[type[Exception], ...],
    config: DedupConfig,
) -> _CatalogUpsertIO:
    """Bind actual M1 embedding/unavailability types and accepted config explicitly."""
    if not callable(embed_texts):
        raise TypeError("embed_texts must be callable")
    _validate_unavailable_errors(unavailable_errors)
    if not isinstance(config, DedupConfig):
        raise TypeError("config must be accepted DedupConfig")
    global _upsert_io
    with _upsert_io_lock:
        if _upsert_io is not None:
            if (
                _upsert_io.embed_texts is not embed_texts
                or _upsert_io.unavailable_errors != unavailable_errors
                or _upsert_io.config != config
            ):
                raise RuntimeError("Catalog upsert IO is already bound differently")
            return _upsert_io
        _upsert_io = _CatalogUpsertIO(embed_texts, unavailable_errors, config)
        return _upsert_io


def _notice_schedule_matches(row: Any, activity: NormalizedActivity) -> bool:
    notice = activity.notice
    original = notice.original_start_at
    if original is None:
        return notice.original_end_at is None or row.end_at == notice.original_end_at
    if row.start_at is None:
        return False
    if notice.original_start_has_time and row.start_has_time:
        matches = row.start_at == original
    else:
        matches = _local_day(row.start_at) == _local_day(original)
    return matches and (notice.original_end_at is None or row.end_at == notice.original_end_at)


def _apply_notice(
    db: Session,
    runtime: _CatalogReadRuntime,
    io: _CatalogMutationIO,
    activity: NormalizedActivity,
    canonical_url: str | None,
    raw_id: UUID,
    timestamp: datetime,
    *,
    batch_activity_count: int | None,
) -> UpsertOutcome:
    """Match public activities and apply a notice directly only for a known single-item source."""
    model = runtime.models.Activity
    kind = activity.notice.kind
    statuses = [ActivityStatus.PUBLISHED]
    if kind == NoticeKind.CANCELLED:
        statuses.append(ActivityStatus.CANCELLED)
    title_match = func.lower(func.btrim(model.title)) == activity.title.strip().lower()
    match = or_(title_match, model.canonical_url == canonical_url) if canonical_url else title_match
    rows = db.scalars(
        select(model)
        .where(model.status.in_(statuses), match)
        .options(defer(model.embedding))
        .order_by(model.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    matches = [row for row in rows if _notice_schedule_matches(row, activity)]
    if not matches:
        raise NoticeTargetNotFoundError()
    matches.sort(
        key=lambda row: (not bool(canonical_url and row.canonical_url == canonical_url), row.id)
    )
    target = matches[0]
    status = ActivityStatus(target.status)
    action_fields = {ActivityField.TITLE, ActivityField.STATUS}
    if kind == NoticeKind.POSTPONED and activity.start_at is not None:
        action_fields.update((ActivityField.START, ActivityField.END))
    conflict = (
        len(matches) > 1
        or kind == NoticeKind.UNCLEAR
        or any(item.field in action_fields for item in activity.uncertain_fields)
        or (activity.notice.original_start_at is None and activity.notice.original_end_at is None)
        or batch_activity_count != 1
        or target.title.strip().lower() != activity.title.strip().lower()
        or not (canonical_url and target.canonical_url == canonical_url)
    )
    fields: list[ActivityField] = []
    if not conflict and kind == NoticeKind.CANCELLED and status != ActivityStatus.CANCELLED:
        set_cancelled(db, None, target.id, raw_id)
        status = ActivityStatus.CANCELLED
        fields = [ActivityField.STATUS]
    elif not conflict and kind == NoticeKind.POSTPONED:
        if activity.start_at is None:
            revision = set_postponed(db, None, target.id, raw_id)
            if revision is not None:
                fields = [change.field for change in revision.changes]
        elif activity.sessions or db.scalar(
            select(func.count())
            .select_from(runtime.models.ActivitySession)
            .where(runtime.models.ActivitySession.activity_id == target.id)
        ):
            # Multi-session replacement is gated until M6/M9 agree on the edit representation.
            conflict = True
        elif (
            activity.end_at is None
            and target.end_at is not None
            and activity.start_at >= target.end_at
        ):
            conflict = True
        else:
            fields = _stage_notice_schedule(
                db, runtime.models, io, target, activity, raw_id, timestamp
            )
    return UpsertOutcome(
        decision=DuplicateDecision.SAME,
        activity_id=target.id,
        created=False,
        status=status,
        candidate_activity_id=None,
        similarity=None,
        changed_fields=fields,
        conflicts=[],
        cancellation_conflict=conflict,
        needs_user_confirmation=conflict,
        notice_target_ids=[row.id for row in matches] if len(matches) > 1 else [],
    )


def _stage_notice_schedule(
    db: Session,
    models: _CatalogModelsBundle,
    io: _CatalogMutationIO,
    target: Any,
    activity: NormalizedActivity,
    raw_id: UUID,
    timestamp: datetime,
) -> list[ActivityField]:
    """Apply supplied schedule columns only, with the ordinary refetch revision/event."""
    proposed = {
        ActivityField.START: {
            "start_at": activity.start_at,
            "start_has_time": activity.start_has_time,
        },
    }
    if activity.end_at is not None:
        proposed[ActivityField.END] = {"end_at": activity.end_at}
    changes, display_changes = [], []
    for field, values in proposed.items():
        old = {name: _normalize_db_utc(getattr(target, name)) for name in values}
        if old == values:
            continue
        old_json, new_json = _to_json_value(old), _to_json_value(values)
        columns = tuple(values)
        changes.append(
            FieldChange(
                field=field,
                old=old_json if len(columns) > 1 else old_json[columns[0]],
                new=new_json if len(columns) > 1 else new_json[columns[0]],
            )
        )
        display_changes.append(
            FieldChange(
                field=field,
                old=_format_conflict_display(field, old_json, io.field_labels),
                new=_format_conflict_display(field, new_json, io.field_labels),
            )
        )
    content_changes = changes
    clears_postponed = False
    if _read_schedule_postponed(target):
        existing = _activity_dto_from_row(target, sessions=[], source_urls=[], overall_basis=None)
        projected = existing.model_copy(
            update={name: value for group in proposed.values() for name, value in group.items()}
        )
        clears_postponed = _can_resume_schedule(existing, projected, confirmed_schedule=True)
        if clears_postponed:
            changes, display_changes = _resume_schedule_changes(
                existing, projected, changes, display_changes, io.field_labels
            )
    if not changes:
        return []
    revision, result = _build_revision(
        models,
        io,
        target.id,
        changes,
        display_changes,
        timestamp,
        None,
        RevisionReason.REFETCH,
        value_source=ValueSource.AI,
        source_raw_announcement_id=raw_id,
    )
    event = _build_activity_changed(target.id, result, None)
    sources = dict(target.field_sources)
    for change in content_changes:
        for key, value in proposed[change.field].items():
            setattr(target, key, value)
        sources[change.field.value] = ValueSource.AI.value
    if clears_postponed:
        target.schedule_postponed = False
    target.field_sources = sources
    target.updated_at = timestamp
    _record_schedule_revision(db, models, io, revision, result, event)
    return [change.field for change in changes]


def upsert_from_extraction(
    db: Session,
    raw_announcement_id: UUID,
    activity: NormalizedActivity,
    submitter_user_id: UUID | None,
    source_url: str | None,
    *,
    batch_activity_count: int | None = None,
) -> UpsertOutcome:
    """[service] Rank visible candidates; create or merge published/owned-pending SAME.

    Representable conflicts are returned for confirmation. Same-URL re-fetches against
    owned pending targets update scalar fields/sessions while preserving pending status.
    Cross-source pending merges and other-source session changes remain gated.
    Missing embeddings use the fallback score. Only a known single-item batch
    with a unique, date-compatible source can use the URL shortcut.
    M9 owns SAVEPOINT/commit/rollback.
    """
    if batch_activity_count is not None:
        if isinstance(batch_activity_count, bool) or not isinstance(batch_activity_count, int):
            raise TypeError("batch_activity_count must be an int or None")
        if batch_activity_count <= 0:
            raise ValueError("batch_activity_count must be positive")
    runtime = _require_read_runtime()
    io, source_io, upsert_io = _mutation_io, _source_io, _upsert_io
    if io is None or source_io is None or upsert_io is None:
        raise RuntimeError("Catalog upsert IO is not configured; M1 platform binding is pending")
    if not isinstance(raw_announcement_id, UUID):
        raise TypeError("raw_announcement_id must be UUID")
    if submitter_user_id is not None and not isinstance(submitter_user_id, UUID):
        raise TypeError("submitter_user_id must be UUID or None")
    if source_url is not None and not isinstance(source_url, str):
        raise TypeError("source_url must be str or None")
    clean = _validated_extraction(activity, io.validation_error_factory)
    canonical_url = source_io.canonicalize_url(source_url) if source_url is not None else None
    if source_url is not None and (not isinstance(canonical_url, str) or not canonical_url):
        raise TypeError("canonicalize_url must return a nonempty string")
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    if clean.notice.kind != NoticeKind.NONE:
        return _apply_notice(
            db,
            runtime,
            io,
            clean,
            canonical_url,
            raw_announcement_id,
            timestamp,
            batch_activity_count=batch_activity_count,
        )
    embedding = (
        embed_activity(
            clean.title,
            clean.summary,
            embed_texts=upsert_io.embed_texts,
            unavailable_errors=upsert_io.unavailable_errors,
        )
        if get_settings().text_embeddings_provider == "gemini"
        else None
    )
    batch_raw_id = (
        raw_announcement_id
        if batch_activity_count is not None and batch_activity_count > 1
        else None
    )
    incoming, features, rows, scored, unique_url, siblings = _rank_upsert_candidates(
        db,
        runtime,
        upsert_io,
        clean,
        submitter_user_id,
        canonical_url,
        embedding,
        timestamp,
        fallback_on_missing_embedding=True,
        batch_activity_count=batch_activity_count,
        batch_raw_id=batch_raw_id,
    )
    best = (
        min(scored, key=lambda item: (_DECISION_PRIORITY[item[2]], -item[1].total, item[0]))
        if scored
        else None
    )
    downgrade_pending_same = False
    if best is not None and best[2] == DuplicateDecision.SAME:
        selected = next(feature for feature in features if feature.activity_id == best[0])
        selected_identity = next(
            _snapshot_fields(getattr(row, "_mapping", row), ("id", "status", "created_by"))
            for row in rows
            if _snapshot_fields(getattr(row, "_mapping", row), ("id",))["id"] == best[0]
        )
        if selected_identity["status"] == ActivityStatus.PENDING_REVIEW:
            return _upsert_pending_review_same(
                db,
                runtime,
                io,
                selected.activity_id,
                canonical_url,
                raw_announcement_id,
                timestamp,
                incoming=incoming,
                batch_raw_id=batch_raw_id,
                submitter_user_id=submitter_user_id,
                similarity=best[1],
            )
        if selected_identity["status"] not in (
            ActivityStatus.PUBLISHED,
            ActivityStatus.PENDING_CONFIRMATION,
        ):
            raise RuntimeError("SAME update target changed; retry integration is pending")
        if selected_identity["status"] == ActivityStatus.PENDING_CONFIRMATION:
            if submitter_user_id is None or selected_identity["created_by"] != submitter_user_id:
                raise RuntimeError("SAME update target changed; retry integration is pending")
            if selected.activity_id not in siblings and not (
                canonical_url and canonical_url == selected.canonical_url
            ):
                downgrade_pending_same = True
        if not downgrade_pending_same:
            return _upsert_published_scalar_same(
                db,
                runtime,
                io,
                upsert_io,
                clean,
                incoming,
                selected.activity_id,
                canonical_url,
                raw_announcement_id,
                timestamp,
                submitter_user_id=submitter_user_id,
                url_shortcut_eligible=unique_url,
                batch_raw_id=batch_raw_id,
            )
    if not downgrade_pending_same:
        non_foreign_pending_scored = _visible_duplicate_matches(
            rows, scored, submitter_user_id, possible_only=True
        )
        best = (
            min(
                non_foreign_pending_scored,
                key=lambda item: (_DECISION_PRIORITY[item[2]], -item[1].total, item[0]),
            )
            if non_foreign_pending_scored
            else None
        )
    decision = (
        DuplicateDecision.POSSIBLE
        if downgrade_pending_same
        else (best[2] if best else DuplicateDecision.DIFFERENT)
    )
    is_system_crawl = submitter_user_id is None
    if is_system_crawl and (
        decision == DuplicateDecision.POSSIBLE or clean.confidence_level == ConfidenceLevel.LOW
    ):
        pending = False
        initial_status = ActivityStatus.PENDING_REVIEW
    else:
        pending = clean.needs_user_confirmation or decision == DuplicateDecision.POSSIBLE
        initial_status = (
            None
            if pending
            else _resolve_target_status(
                db,
                submitter_user_id=submitter_user_id,
                raw_announcement_id=raw_announcement_id,
                source_url=canonical_url,
            )
        )
    staged = clean.model_copy(update={"needs_user_confirmation": pending})
    row = _new_extraction_row(
        runtime.models,
        staged,
        raw_id=raw_announcement_id,
        submitter_id=submitter_user_id,
        canonical_url=canonical_url,
        embedding=embedding,
        timestamp=timestamp,
        initial_status=initial_status,
    )
    outcome = UpsertOutcome(
        decision=decision,
        activity_id=row.id,
        created=True,
        status=ActivityStatus(row.status),
        candidate_activity_id=best[0] if decision == DuplicateDecision.POSSIBLE else None,
        similarity=best[1] if best else None,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=pending,
    )
    _stage_new_activity(db, runtime.models, row)
    if ActivityStatus(row.status) == ActivityStatus.PUBLISHED:
        io.publish(db, ActivityPublished(activity_id=row.id, actor_user_id=submitter_user_id))
    return outcome


def create_manual_activity(
    db: Session,
    submitter_user_id: UUID,
    raw_announcement_id: UUID | None,
    edit: ActivityEdit,
) -> UpsertOutcome:
    """[service] Create USER-sourced manual content after baseline duplicate checks.

    When duplicate candidates (SAME or POSSIBLE) are detected, creates an owned pending row
    with decision=POSSIBLE and candidate_activity_id for submitter verification in M9.
    DIFFERENT creates a published or pending_review row per moderation policy. M9 owns the transaction.
    No announcement URL is available in this API; registration_url is content only.
    """
    runtime = _require_read_runtime()
    io, upsert_io = _mutation_io, _upsert_io
    if io is None or _source_io is None or upsert_io is None:
        raise RuntimeError("Catalog upsert IO is not configured; M1 platform binding is pending")
    if not isinstance(submitter_user_id, UUID):
        raise TypeError("submitter_user_id must be UUID")
    if raw_announcement_id is not None and not isinstance(raw_announcement_id, UUID):
        raise TypeError("raw_announcement_id must be UUID or None")
    clean = _validated_manual(edit, io.validation_error_factory)
    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    use_embeddings = get_settings().text_embeddings_provider == "gemini"
    embedding = (
        embed_activity(
            clean.title,
            clean.summary,
            embed_texts=upsert_io.embed_texts,
            unavailable_errors=upsert_io.unavailable_errors,
        )
        if use_embeddings
        else None
    )
    _, _, rows, scored, _, _ = _rank_upsert_candidates(
        db,
        runtime,
        upsert_io,
        clean,
        submitter_user_id,
        None,
        embedding,
        timestamp,
        fallback_on_missing_embedding=not use_embeddings,
    )
    visible_scored = _visible_duplicate_matches(rows, scored, submitter_user_id)
    best = (
        min(
            visible_scored,
            key=lambda item: (_DECISION_PRIORITY[item[2]], -item[1].total, item[0]),
        )
        if visible_scored
        else None
    )
    pending = best is not None and best[2] in (DuplicateDecision.POSSIBLE, DuplicateDecision.SAME)
    decision = DuplicateDecision.POSSIBLE if pending else DuplicateDecision.DIFFERENT
    initial_status = (
        None
        if pending
        else _resolve_target_status(
            db,
            submitter_user_id=submitter_user_id,
            raw_announcement_id=raw_announcement_id,
        )
    )
    row = _new_manual_row(
        runtime.models,
        clean,
        raw_id=raw_announcement_id,
        submitter_id=submitter_user_id,
        pending=pending,
        embedding=embedding,
        timestamp=timestamp,
        initial_status=initial_status,
    )
    # Validate the complete owned projection and detached result before staging.
    _activity_dto_from_row(
        row,
        sessions=[_session_dto_from_row(child) for child in row.sessions],
        source_urls=[],
        overall_basis=None,
    )
    outcome = UpsertOutcome(
        decision=decision,
        activity_id=row.id,
        created=True,
        status=ActivityStatus(row.status),
        candidate_activity_id=best[0] if pending else None,
        similarity=best[1].model_copy(deep=True) if best else None,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=pending,
    )
    event = (
        ActivityPublished(activity_id=row.id, actor_user_id=submitter_user_id)
        if not pending and ActivityStatus(row.status) == ActivityStatus.PUBLISHED
        else None
    )
    _stage_new_activity(db, runtime.models, row)
    if event is not None:
        io.publish(db, event)
    return outcome


def _visible_duplicate_matches(
    rows: Sequence[Any],
    scored: Sequence[tuple[UUID, SimilarityBreakdown, DuplicateDecision]],
    submitter_user_id: UUID | None,
    *,
    possible_only: bool = False,
) -> list[tuple[UUID, SimilarityBreakdown, DuplicateDecision]]:
    hidden = set()
    for row in rows:
        identity = _snapshot_fields(getattr(row, "_mapping", row), ("id", "status", "created_by"))
        if not _can_offer_duplicate_hint(
            identity["status"], identity["created_by"], submitter_user_id
        ):
            hidden.add(identity["id"])
    return [
        item
        for item in scored
        if item[0] not in hidden or (possible_only and item[2] != DuplicateDecision.POSSIBLE)
    ]


def _only_batch_source_ids(
    db: Session, models: _CatalogModelsBundle, activity_ids: set[UUID], raw_id: UUID | None
) -> set[UUID]:
    """Find candidates whose only source link is to this multi-activity announcement."""
    if raw_id is None or not activity_ids:
        return set()
    link = models.ActivitySourceLink
    return set(
        db.scalars(
            select(link.activity_id)
            .where(link.activity_id.in_(activity_ids))
            .group_by(link.activity_id)
            .having(func.bool_and(link.raw_announcement_id == raw_id))
        )
    )


def _batch_match_decision(
    incoming: DedupFeatures, candidate: Any, decision: DuplicateDecision, *, same_batch: bool
) -> DuplicateDecision:
    """Only a classifier-confirmed, exact title and schedule can merge batch siblings."""
    if not same_batch or (
        decision == DuplicateDecision.SAME
        and incoming.title.strip().lower() == candidate.title.strip().lower()
        and incoming.start_at == candidate.start_at
        and incoming.end_at == candidate.end_at
    ):
        return decision
    return DuplicateDecision.DIFFERENT


def _score_extraction_match(
    upsert_io: _CatalogUpsertIO,
    incoming: DedupFeatures,
    candidate: DedupFeatures,
    *,
    url_shortcut_eligible: bool,
    same_batch: bool,
) -> _DedupPolicyResult:
    """Apply the same URL, embedding fallback and batch rules at ranking and under lock."""
    same_url = bool(incoming.canonical_url and incoming.canonical_url == candidate.canonical_url)
    match = _decide_scored_pair(
        _similarity_with_config(incoming, candidate, upsert_io.config),
        same_url=same_url and url_shortcut_eligible,
        dates_disjoint=_baseline_dates_disjoint(incoming, candidate),
        config=upsert_io.config,
    )
    decision = _batch_match_decision(incoming, candidate, match.decision, same_batch=same_batch)
    return replace(match, decision=decision) if decision != match.decision else match


def _recheck_batch_match(
    db: Session,
    models: _CatalogModelsBundle,
    parent: Any,
    incoming: DedupFeatures,
    batch_raw_id: UUID | None,
) -> bool:
    """Refresh provenance and exact identity after locking the target, before any write."""
    same_batch = parent.id in _only_batch_source_ids(db, models, {parent.id}, batch_raw_id)
    if (
        _batch_match_decision(incoming, parent, DuplicateDecision.SAME, same_batch=same_batch)
        != DuplicateDecision.SAME
    ):
        raise RuntimeError("SAME update target changed; retry integration is pending")
    return same_batch


def _rank_upsert_candidates(
    db: Session,
    runtime: _CatalogReadRuntime,
    upsert_io: _CatalogUpsertIO,
    clean: NormalizedActivity,
    submitter_user_id: UUID | None,
    canonical_url: str | None,
    embedding: list[float] | None,
    timestamp: datetime,
    *,
    fallback_on_missing_embedding: bool,
    batch_activity_count: int | None = None,
    batch_raw_id: UUID | None = None,
) -> tuple[
    DedupFeatures,
    list[DedupFeatures],
    list[Any],
    list[tuple[UUID, SimilarityBreakdown, DuplicateDecision]],
    bool,
    set[UUID],
]:
    """Rank visible candidates under the same-key transaction lock.

    Shared by extraction and manual creation; parent authorization and loadedness
    are checked before the single scoped session query. No mutation.
    """
    candidates = _select_dedup_candidates(
        runtime.models,
        submitter_user_id=submitter_user_id,
        canonical_url=canonical_url,
        start_at=clean.start_at,
        now=timestamp,
        embedding=embedding,
        blocking=upsert_io.config.blocking,
    )
    model = runtime.models.Activity
    candidates = candidates.with_only_columns(
        *(getattr(model, name) for name in _CANDIDATE_COLUMNS)
    )
    key = _creation_lock_key(canonical_url, clean.title, clean.start_at)
    db.execute(
        select(func.pg_advisory_xact_lock(bindparam("catalog_lock_key", key, type_=BigInteger)))
    )
    rows = db.execute(candidates).all()
    identities: set[UUID] = set()
    for candidate in rows:
        identity = _snapshot_fields(
            getattr(candidate, "_mapping", candidate), ("id", "status", "created_by")
        )
        if not isinstance(identity["id"], UUID) or (
            identity["created_by"] is not None and not isinstance(identity["created_by"], UUID)
        ):
            raise ValueError("Malformed candidate identity")
        if not isinstance(identity["status"], str):
            raise ValueError("Malformed candidate status")
        visible = _can_rank_dedup_candidate(
            identity["status"], identity["created_by"], submitter_user_id
        )
        if not visible:
            raise ValueError("Candidate visibility recheck failed")
        if identity["id"] in identities:
            raise ValueError("Duplicate candidate identity")
        identities.add(identity["id"])
    # Validate every parent before the one scoped child read. No deferred loads.
    # Isolate pre-existing records with inverted dates for unrelated articles so
    # one corrupt row cannot break dedup for other valid submissions (#64).
    valid_rows = []
    valid_identities: set[UUID] = set()
    features: list[DedupFeatures] = []
    for candidate in rows:
        snapshot = _snapshot_fields(getattr(candidate, "_mapping", candidate), _CANDIDATE_COLUMNS)
        try:
            feature = _candidate_features(snapshot, [])
        except _CandidateChronologyError:
            if canonical_url is not None and snapshot["canonical_url"] == canonical_url:
                raise
            logger.warning(
                "Skipping dedup candidate %s with inverted parent schedule", snapshot["id"]
            )
            continue
        valid_rows.append(candidate)
        valid_identities.add(snapshot["id"])
        features.append(feature)
    rows = valid_rows
    identities = valid_identities
    starts: dict[UUID, list[datetime]] = {identity: [] for identity in identities}
    if features:
        session_model = runtime.models.ActivitySession
        query = _select_sessions_for_activities(runtime.models, sorted(identities))
        query = query.with_only_columns(
            *(getattr(session_model, name) for name in _CANDIDATE_SESSION_COLUMNS)
        )
        children = db.execute(query).all()
        snapshots = []
        child_ids: set[UUID] = set()
        corrupt_session_aids: set[UUID] = set()
        feature_urls = {feature.activity_id: feature.canonical_url for feature in features}
        for child in children:
            snapshot = _snapshot_fields(
                getattr(child, "_mapping", child), _CANDIDATE_SESSION_COLUMNS
            )
            if (
                not isinstance(snapshot["id"], UUID)
                or not isinstance(snapshot["activity_id"], UUID)
                or snapshot["activity_id"] not in identities
                or snapshot["id"] in child_ids
                or type(snapshot["position"]) is not int
                or snapshot["position"] < 0
            ):
                raise ValueError("Malformed or misowned candidate session")
            try:
                _validate_candidate_dates(snapshot)
            except _CandidateChronologyError:
                aid = snapshot["activity_id"]
                if canonical_url is not None and feature_urls.get(aid) == canonical_url:
                    raise
                corrupt_session_aids.add(aid)
                child_ids.add(snapshot["id"])
                continue
            child_ids.add(snapshot["id"])
            snapshots.append(snapshot)
        if corrupt_session_aids:
            for aid in sorted(corrupt_session_aids):
                logger.warning("Skipping dedup candidate %s with inverted session schedule", aid)
            kept = [
                (row, feature)
                for row, feature in zip(rows, features, strict=True)
                if feature.activity_id not in corrupt_session_aids
            ]
            rows = [row for row, _ in kept]
            features = [feature for _, feature in kept]
            identities -= corrupt_session_aids
            for aid in corrupt_session_aids:
                starts.pop(aid, None)
        for snapshot in sorted(snapshots, key=lambda s: (s["activity_id"], s["position"], s["id"])):
            if snapshot["activity_id"] in identities and snapshot["start_at"] is not None:
                starts[snapshot["activity_id"]].append(snapshot["start_at"])
    incoming = dedup_features(clean, embedding, canonical_url)
    unique_url = bool(
        batch_activity_count == 1
        and canonical_url
        and any(feature.canonical_url == canonical_url for feature in features)
        and db.scalar(
            _count_canonical_url_candidates(
                runtime.models, canonical_url, submitter_id=submitter_user_id
            )
        )
        == 1
    )
    siblings = _only_batch_source_ids(db, runtime.models, identities, batch_raw_id)
    scored = []
    for feature in features:
        feature = feature.model_copy(update={"session_starts": starts[feature.activity_id]})
        if fallback_on_missing_embedding:
            match = _score_extraction_match(
                upsert_io,
                incoming,
                feature,
                url_shortcut_eligible=unique_url,
                same_batch=feature.activity_id in siblings,
            )
            breakdown, decision = match.similarity, match.decision
        else:
            pair = _similarity_with_config(incoming, feature, upsert_io.config)
            breakdown = pair.breakdown
            decision = _decide_with_thresholds(
                breakdown,
                same_url=bool(canonical_url and canonical_url == feature.canonical_url),
                dates_disjoint=_baseline_dates_disjoint(incoming, feature),
                thresholds=upsert_io.config.thresholds,
            )
        scored.append((feature.activity_id, breakdown, decision))
    return incoming, features, rows, scored, unique_url, siblings


def _upsert_published_scalar_same(
    db: Session,
    runtime: _CatalogReadRuntime,
    io: _CatalogMutationIO,
    upsert_io: _CatalogUpsertIO,
    clean: NormalizedActivity,
    incoming: DedupFeatures,
    target_id: UUID,
    canonical_url: str | None,
    raw_id: UUID,
    timestamp: datetime,
    submitter_user_id: UUID | None = None,
    *,
    url_shortcut_eligible: bool = False,
    batch_raw_id: UUID | None = None,
) -> UpsertOutcome:
    """Lock/re-score the selected target and stage a validated SAME AI plan.

    Candidate scoring uses session start times. Same-URL session changes and
    changes to representable field groups are staged under this parent lock.
    For owned pending targets, same-URL re-fetches preserve pending status
    without publishing; cross-source pending merges remain gated.
    The selected row is re-evaluated; stale ranking fails closed if it is no
    longer SAME. Caller owns rollback on staging/flush/queue failure. No global
    or cross-source concurrency guarantee follows from the advisory/row locks.
    """
    models = runtime.models
    parent = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == target_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if parent is None:
        raise RuntimeError("SAME update target changed; retry integration is pending")
    identity = _snapshot_fields(parent, ("id", "status", "created_by"))
    if (
        identity["id"] != target_id
        or not isinstance(identity["id"], UUID)
        or not _can_rank_dedup_candidate(
            identity["status"], identity["created_by"], submitter_user_id
        )
        or (identity["created_by"] is not None and not isinstance(identity["created_by"], UUID))
    ):
        raise RuntimeError("SAME update target changed; retry integration is pending")
    is_sibling = _recheck_batch_match(db, models, parent, incoming, batch_raw_id)
    if identity["status"] == ActivityStatus.PENDING_CONFIRMATION and not (
        is_sibling or (canonical_url and canonical_url == parent.canonical_url)
    ):
        raise RuntimeError("SAME update integration is pending: pending target lifecycle")
    if identity["status"] == ActivityStatus.PENDING_REVIEW:
        # Cross-source or repeat SAME match on a PENDING_REVIEW activity: record the new source link
        # for independent-source counting without leaking the pending row's fields as conflicts.
        db.execute(_source_refresh_statement(models, target_id, raw_id, canonical_url, timestamp))
        parent.last_retrieved_at = timestamp
        db.flush()
        return UpsertOutcome(
            decision=DuplicateDecision.SAME,
            activity_id=target_id,
            created=False,
            status=ActivityStatus.PENDING_REVIEW,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )
    # Validate every parent content/provenance attribute before any target child
    # read. Explicitly supplied empty sessions/URLs are projection placeholders,
    # not queries or mutations. They are replaced with scoped rows below.
    existing = _activity_dto_from_row(parent, sessions=[], source_urls=[], overall_basis=None)
    for field in FIELD_COLUMNS:
        if field not in existing.field_sources:
            raise ValueError(f"Missing field provenance: {field.value}")
    candidate = _snapshot_fields(parent, _CANDIDATE_COLUMNS)
    _candidate_features(candidate, [])
    children = db.scalars(
        _select_activity_sessions(models, target_id).execution_options(populate_existing=True)
    ).all()
    snapshots = []
    child_ids: set[UUID] = set()
    for child in children:
        snapshot = _snapshot_fields(child, (*SessionDTO.model_fields, "activity_id", "position"))
        if (
            snapshot["activity_id"] != target_id
            or not isinstance(snapshot["activity_id"], UUID)
            or not isinstance(snapshot["id"], UUID)
            or snapshot["id"] in child_ids
            or type(snapshot["position"]) is not int
            or snapshot["position"] < 0
        ):
            raise ValueError("Malformed or misowned SAME target session")
        _validate_candidate_dates(snapshot)
        child_ids.add(snapshot["id"])
        snapshots.append(snapshot)
    snapshots.sort(key=lambda item: (item["position"], item["id"]))
    existing = _activity_dto_from_row(
        parent, sessions=snapshots, source_urls=[], overall_basis=None
    )
    feature = _candidate_features(
        candidate, [item["start_at"] for item in snapshots if item["start_at"] is not None]
    )
    same_url = bool(canonical_url and canonical_url == feature.canonical_url)
    match = _score_extraction_match(
        upsert_io,
        incoming,
        feature,
        url_shortcut_eligible=url_shortcut_eligible,
        same_batch=is_sibling,
    )
    if match.decision != DuplicateDecision.SAME:
        raise RuntimeError("SAME update target changed; retry integration is pending")
    projected, changes, conflicts, displays = _plan_scalar_same(
        existing, clean, same_url=same_url, field_labels=io.field_labels
    )
    audit_changes = changes
    clears_postponed = (
        same_url
        and url_shortcut_eligible
        and not (clean.needs_user_confirmation or clean.is_cancellation_notice)
        and not any(
            item.field in _SCHEDULE_FIELDS for item in (*clean.uncertain_fields, *conflicts)
        )
        and _can_resume_schedule(
            existing, projected, accepted_fields=frozenset(change.field for change in changes)
        )
    )
    if clears_postponed:
        audit_changes, displays = _resume_schedule_changes(
            existing, projected, changes, displays, io.field_labels
        )
    revision, event = None, None
    if changes:
        revision, result = _build_revision(
            models,
            io,
            target_id,
            audit_changes,
            displays,
            timestamp,
            None,
            RevisionReason.REFETCH if same_url else RevisionReason.MERGE,
            value_source=ValueSource.AI,
            source_raw_announcement_id=raw_id,
        )
        event = _build_activity_changed(target_id, result, None)
    outcome = UpsertOutcome(
        decision=DuplicateDecision.SAME,
        activity_id=target_id,
        created=False,
        status=ActivityStatus(parent.status),
        candidate_activity_id=None,
        similarity=match.similarity,
        changed_fields=[change.field for change in audit_changes],
        conflicts=deepcopy(conflicts),
        cancellation_conflict=False,
        needs_user_confirmation=(
            True
            if parent.status == ActivityStatus.PENDING_CONFIRMATION
            else (bool(conflicts) or clean.is_cancellation_notice)
        ),
    )
    statement = _source_refresh_statement(models, target_id, raw_id, canonical_url, timestamp)
    # No content/source mutations until the full projection/history/outcome and
    # source statement are prepared. No public link_source clock/URL roundtrip.
    db.execute(statement)
    if changes:
        _stage_content_edit(
            db,
            models,
            parent,
            children,
            existing,
            projected,
            changes,
            timestamp,
            value_source=ValueSource.AI,
        )
        _stage_revision(db, models, revision)
    if clears_postponed:
        parent.schedule_postponed = False
    parent.last_retrieved_at = timestamp
    db.flush()
    if event is not None:
        io.publish(db, event)
    return outcome


# --- Plan 4A moderation catalog entrypoints -------------------------------------------------------


def _is_moderation_ready() -> bool:
    """Return True once the platform has bound catalog reads and mutations."""
    return _read_runtime is not None and _mutation_io is not None


_MODERATION_STATUS_LABELS_VI: dict[ActivityStatus, str] = {
    ActivityStatus.DRAFT: "Bản nháp",
    ActivityStatus.PENDING_CONFIRMATION: "Chờ xác nhận",
    ActivityStatus.PENDING_REVIEW: "Chờ duyệt",
    ActivityStatus.PUBLISHED: "Đã công bố",
    ActivityStatus.REJECTED: "Đã từ chối",
    ActivityStatus.CANCELLED: "Đã hủy",
}


def get_activity_for_admin(db: Session, activity_id: UUID) -> ActivityDTO:
    """[service] Read any activity by ID for moderation/admin workflows (no public visibility filter)."""
    runtime = _require_read_runtime()
    models = runtime.models
    requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    row = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == requested_id)
        .options(defer(models.Activity.embedding))
    ).one_or_none()
    if row is None:
        _raise_activity_not_found(runtime)
    sessions = db.scalars(_select_activity_sessions(models, row.id)).all()
    urls = db.scalars(_select_activity_source_urls(models, row.id)).all()
    bases = _read_overall_bases(db, runtime, [row.id])
    return _activity_dto_from_row(
        row, sessions=sessions, source_urls=urls, overall_basis=bases.get(row.id)
    )


@dataclass(frozen=True)
class AdminRevision:
    """Audit row for the protected workspace. Public revision DTOs stay unchanged."""

    revision: RevisionDTO
    actor_id: UUID | None


def _check_reviewed_version(current: datetime, expected: datetime | None) -> None:
    if current != expected:
        raise InvalidStateError("Hoạt động đã thay đổi. Hãy tải lại và kiểm tra trước khi lưu.")


class _AdminCatalog:
    """Catalog operations for the authenticated admin workspace and report coordination."""

    @staticmethod
    def page(
        db: Session,
        *,
        statuses: Sequence[ActivityStatus],
        title: str = "",
        activity_ids: Sequence[UUID] | None = None,
        page: int = 1,
        page_size: int = 20,
        oldest_first: bool = False,
        nearest_event_first: bool = False,
    ) -> Page[ActivityDTO]:
        """Filter and page the catalog without exposing pending rows to public callers."""
        runtime = _require_read_runtime()
        models = runtime.models
        model = models.Activity
        predicates = [model.status.in_([status.value for status in statuses])]
        if title:
            predicates.append(model.title.icontains(title, autoescape=True))
        if activity_ids is not None:
            predicates.append(model.id.in_(activity_ids))
        total = db.scalar(select(func.count()).select_from(model).where(*predicates)) or 0
        page = min(max(1, page), max(1, (total + page_size - 1) // page_size))
        ascending = (model.created_at.asc(), model.id.asc())
        descending = (model.created_at.desc(), model.id.desc())
        if nearest_event_first:
            now = timeutil.now()
            upcoming_first = case(
                (and_(model.start_at.is_not(None), model.start_at >= now), 0),
                (model.start_at.is_not(None), 1),
                else_=2,
            )
            upcoming_at = case(
                (and_(model.start_at.is_not(None), model.start_at >= now), model.start_at),
                else_=None,
            )
            past_at = case(
                (and_(model.start_at.is_not(None), model.start_at < now), model.start_at),
                else_=None,
            )
            order_by = (
                upcoming_first.asc(),
                upcoming_at.asc().nulls_last(),
                past_at.desc().nulls_last(),
                model.created_at.asc(),
                model.id.asc(),
            )
        else:
            order_by = ascending if oldest_first else descending
        rows = db.scalars(
            select(model)
            .where(*predicates)
            .options(defer(model.embedding))
            .order_by(*order_by)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return Page[ActivityDTO](
            items=_admin_activity_dtos(db, models, rows),
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def revisions(db: Session, activity_id: UUID, *, limit: int = 25) -> list[AdminRevision]:
        """Latest revisions and actor IDs for a verified administrator."""
        models = _require_read_runtime().models
        rows = db.scalars(_select_activity_revisions(models, activity_id).limit(limit)).all()
        return [AdminRevision(_revision_dto_from_row(row), row.changed_by) for row in rows]

    @staticmethod
    def lock_version(db: Session, activity_id: UUID, expected: datetime) -> None:
        """Lock the catalog row before applying an action that depends on its reviewed version."""
        runtime = _require_read_runtime()
        model = runtime.models.Activity
        current = db.scalar(
            select(model.updated_at).where(model.id == activity_id).with_for_update()
        )
        if current is None:
            _raise_activity_not_found(runtime)
        _check_reviewed_version(current, expected)

    @staticmethod
    def apply_changes(
        db: Session,
        actor_user_id: UUID,
        activity_id: UUID,
        edit: ActivityEdit,
        *,
        expected_updated_at: datetime,
    ) -> RevisionDTO | None:
        """Save an admin correction against the version the administrator reviewed."""
        return _apply_activity_changes(
            db,
            actor_user_id,
            activity_id,
            edit,
            RevisionReason.ADMIN_MODERATION,
            expected_updated_at=expected_updated_at,
        )

    @staticmethod
    def resume_schedule(
        db: Session,
        actor_user_id: UUID,
        activity_id: UUID,
        edit: ActivityEdit,
        *,
        expected_updated_at: datetime,
    ) -> RevisionDTO | None:
        """Publish a postponed activity's stored or corrected schedule in one revision."""
        return _apply_activity_changes(
            db,
            actor_user_id,
            activity_id,
            edit,
            RevisionReason.ADMIN_MODERATION,
            expected_updated_at=expected_updated_at,
            resume_postponed=True,
        )

    @staticmethod
    def remove_from_catalog(
        db: Session,
        actor_user_id: UUID,
        activity_id: UUID,
        *,
        expected_updated_at: datetime,
        reason: str,
    ) -> None:
        """Withdraw a posting without deleting its audit and participation records."""
        _AdminCatalog.lock_version(db, activity_id, expected_updated_at)
        _moderate_activity_status(
            db,
            actor_user_id,
            activity_id,
            ActivityStatus.REJECTED,
            note_vi=f"Quản trị viên xóa bài: {reason}",
            remove_from_catalog=True,
        )


admin_catalog = _AdminCatalog()


def list_pending_review_activities(db: Session, *, limit: int = 50) -> list[ActivityDTO]:
    """[service] List ``PENDING_REVIEW`` activities oldest-first for the admin moderation queue."""
    if limit <= 0:
        return []
    runtime = _require_read_runtime()
    models = runtime.models
    rows = list(
        db.scalars(
            select(models.Activity)
            .where(models.Activity.status == ActivityStatus.PENDING_REVIEW.value)
            .options(defer(models.Activity.embedding))
            .order_by(models.Activity.created_at.asc(), models.Activity.id.asc())
            .limit(limit)
        ).all()
    )
    return _admin_activity_dtos(db, models, rows)


def _admin_activity_dtos(
    db: Session, models: _CatalogModelsBundle, rows: Sequence[Any]
) -> list[ActivityDTO]:
    if not rows:
        return []
    ids = [row.id for row in rows]
    sessions: dict[UUID, list[Any]] = {aid: [] for aid in ids}
    urls: dict[UUID, list[str]] = {aid: [] for aid in ids}
    for srow in db.scalars(_select_sessions_for_activities(models, ids)).all():
        if srow.activity_id in sessions:
            sessions[srow.activity_id].append(srow)
    for aid, url in db.execute(_select_source_urls_for_activities(models, ids)).all():
        if aid in urls:
            urls[aid].append(url)
    return [
        _activity_dto_from_row(
            row, sessions=sessions[row.id], source_urls=urls[row.id], overall_basis=None
        )
        for row in rows
    ]


def list_activity_source_raw_ids(
    db: Session, activity_ids: Sequence[UUID]
) -> dict[UUID, list[UUID]]:
    """[service] Return ``{activity_id: [raw_announcement_id, ...]}`` from ``activity_source_links``."""
    unique_ids = list(
        dict.fromkeys(aid if isinstance(aid, UUID) else UUID(str(aid)) for aid in activity_ids)
    )
    if not unique_ids:
        return {}
    runtime = _require_read_runtime()
    source = runtime.models.ActivitySourceLink
    rows = db.execute(
        select(source.activity_id, source.raw_announcement_id)
        .where(source.activity_id.in_(unique_ids))
        .order_by(source.first_seen_at.asc(), source.id.asc())
    ).all()
    result: dict[UUID, list[UUID]] = {aid: [] for aid in unique_ids}
    for aid, raw_id in rows:
        if aid in result and raw_id not in result[aid]:
            result[aid].append(raw_id)
    return result


def moderate_activity_status(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    target_status: ActivityStatus,
    *,
    reject_reason: RejectReason | None = None,
    note_vi: str | None = None,
    emit_published_event: bool = True,
) -> RevisionDTO | None:
    """[service] Transition activity status for moderation (Plan 4A), optionally recording a revision.

    Supported transitions:
    - ``PUBLISHED -> PENDING_REVIEW`` (initial submission hold or report escalation)
    - ``PENDING_REVIEW -> PUBLISHED`` (admin approval or hybrid auto-approval)
    - ``PENDING_REVIEW -> REJECTED`` (admin rejection with ``ADMIN_REJECTED``)
    Never commits; caller owns the transaction.
    """
    return _moderate_activity_status(
        db,
        actor_user_id,
        activity_id,
        target_status,
        reject_reason=reject_reason,
        note_vi=note_vi,
        emit_published_event=emit_published_event,
    )


def _moderate_activity_status(
    db: Session,
    actor_user_id: UUID | None,
    activity_id: UUID,
    target_status: ActivityStatus,
    *,
    reject_reason: RejectReason | None = None,
    note_vi: str | None = None,
    emit_published_event: bool = True,
    remove_from_catalog: bool = False,
) -> RevisionDTO | None:
    runtime = _require_read_runtime()
    io = _mutation_io
    if io is None or io.invalid_state_error_factory is None:
        raise RuntimeError("Catalog mutation IO is not configured; M1 platform binding is pending")
    requested_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    actor_id = (
        actor_user_id
        if actor_user_id is None or isinstance(actor_user_id, UUID)
        else UUID(str(actor_user_id))
    )
    target = ActivityStatus(target_status)

    models = runtime.models
    parent = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == requested_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if parent is None:
        _raise_activity_not_found(runtime)

    old_status = ActivityStatus(parent.status)
    if old_status == target and not remove_from_catalog:
        return None

    allowed = (
        (old_status == ActivityStatus.PUBLISHED and target == ActivityStatus.PENDING_REVIEW)
        or (old_status == ActivityStatus.PENDING_REVIEW and target == ActivityStatus.PUBLISHED)
        or (old_status == ActivityStatus.PENDING_REVIEW and target == ActivityStatus.REJECTED)
        or (
            remove_from_catalog
            and old_status in (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED)
            and target == ActivityStatus.REJECTED
        )
    )
    if not allowed:
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error

    timestamp = io.now_fn()
    if not isinstance(timestamp, datetime):
        raise TypeError("now_fn must return a timezone-aware UTC datetime")
    _validate_finite_recursive(timestamp)
    if remove_from_catalog:
        timestamp = max(timestamp, parent.updated_at + timedelta(microseconds=1))

    if (
        old_status == ActivityStatus.PUBLISHED
        and target == ActivityStatus.PENDING_REVIEW
        and (note_vi is None or not note_vi.strip())
    ):
        error = io.invalid_state_error_factory()
        if not isinstance(error, Exception):
            raise TypeError("invalid_state_error_factory must return an exception")
        raise error

    raw_sources = _snapshot_fields(parent, ("field_sources",))["field_sources"]
    sources = (
        {ActivityField(f).value: ValueSource(s).value for f, s in raw_sources.items()}
        if isinstance(raw_sources, Mapping)
        else {}
    )
    val_source = ValueSource.USER if actor_id is not None else ValueSource.AI
    change = FieldChange(field=ActivityField.STATUS, old=old_status.value, new=target.value)
    display_changes = [
        FieldChange(
            field=ActivityField.STATUS,
            old=_MODERATION_STATUS_LABELS_VI.get(old_status, old_status.value),
            new=_MODERATION_STATUS_LABELS_VI.get(target, target.value),
        )
    ]
    revision, result = _build_revision(
        models,
        io,
        requested_id,
        [change],
        display_changes,
        timestamp,
        actor_id,
        RevisionReason.ADMIN_MODERATION,
        value_source=val_source,
        source_raw_announcement_id=None,
    )
    if note_vi is not None and note_vi.strip():
        revision.change_summary = note_vi.strip()
        result = _revision_dto_from_row(revision)

    parent.status = target.value
    parent.updated_at = timestamp
    sources[ActivityField.STATUS.value] = val_source.value
    parent.field_sources = sources
    if target == ActivityStatus.REJECTED:
        parent.reject_reason = (reject_reason or RejectReason.ADMIN_REJECTED).value
        if remove_from_catalog:
            parent.schedule_postponed = False
    elif target == ActivityStatus.PUBLISHED:
        parent.reject_reason = None
        if actor_id is not None:
            parent.confirmed_by = actor_id
            parent.confirmed_at = timestamp

    _stage_revision(db, models, revision)
    if models.server_defaults:
        db.flush()
        result = _revision_dto_from_row(revision)
    else:
        db.flush()

    if target == ActivityStatus.PUBLISHED and emit_published_event:
        io.publish(db, ActivityPublished(activity_id=requested_id, actor_user_id=actor_id))
    if remove_from_catalog:
        # The audit summary contains the moderator's private reason. Only a formerly
        # public title can go to subscribers. A held post may have unpublished edits.
        heading = "Một bài đăng trong kế hoạch của bạn đã được gỡ"
        if old_status in (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED):
            title = " ".join(parent.title.split())[:180]
            heading = f"Đã gỡ bài đăng: {title}"
        public_revision = result.model_copy(update={"change_summary": heading})
        io.publish(db, _build_activity_changed(requested_id, public_revision, actor_id))
    return result


def _upsert_pending_review_same(
    db: Session,
    runtime: _CatalogReadRuntime,
    io: _CatalogMutationIO,
    target_id: UUID,
    canonical_url: str | None,
    raw_id: UUID,
    timestamp: datetime,
    *,
    incoming: DedupFeatures,
    batch_raw_id: UUID | None,
    submitter_user_id: UUID | None,
    similarity: SimilarityBreakdown,
) -> UpsertOutcome:
    """Attach a source link to a `pending_review` row and auto-promote in `hybrid` mode if eligible."""
    models = runtime.models
    parent = db.scalars(
        select(models.Activity)
        .where(models.Activity.id == target_id)
        .options(defer(models.Activity.embedding))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if parent is None:
        _raise_activity_not_found(runtime)
    _recheck_batch_match(db, models, parent, incoming, batch_raw_id)
    if ActivityStatus(parent.status) != ActivityStatus.PENDING_REVIEW:
        return UpsertOutcome(
            decision=DuplicateDecision.SAME,
            activity_id=target_id,
            created=False,
            status=ActivityStatus(parent.status),
            candidate_activity_id=None,
            similarity=similarity,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )

    db.execute(_source_refresh_statement(models, target_id, raw_id, canonical_url, timestamp))
    parent.last_retrieved_at = timestamp
    db.flush()

    target_status = _resolve_target_status(
        db,
        submitter_user_id=submitter_user_id,
        activity_id=target_id,
        raw_announcement_id=raw_id,
        source_url=canonical_url,
    )
    changed_fields: list[ActivityField] = []
    if target_status == ActivityStatus.PUBLISHED:
        change = FieldChange(
            field=ActivityField.STATUS,
            old=ActivityStatus.PENDING_REVIEW.value,
            new=ActivityStatus.PUBLISHED.value,
        )
        display_changes = [
            FieldChange(
                field=ActivityField.STATUS,
                old=_MODERATION_STATUS_LABELS_VI.get(
                    ActivityStatus.PENDING_REVIEW, ActivityStatus.PENDING_REVIEW.value
                ),
                new=_MODERATION_STATUS_LABELS_VI.get(
                    ActivityStatus.PUBLISHED, ActivityStatus.PUBLISHED.value
                ),
            )
        ]
        revision, _ = _build_revision(
            models,
            io,
            target_id,
            [change],
            display_changes,
            timestamp,
            submitter_user_id,
            RevisionReason.ADMIN_MODERATION,
            value_source=ValueSource.USER if submitter_user_id is not None else ValueSource.AI,
            source_raw_announcement_id=raw_id,
        )
        revision.change_summary = "Tự động duyệt và công bố sau khi đạt đủ nguồn độc lập."
        parent.status = ActivityStatus.PUBLISHED.value
        parent.reject_reason = None
        parent.updated_at = timestamp
        _stage_revision(db, models, revision)
        db.flush()
        io.publish(db, ActivityPublished(activity_id=target_id, actor_user_id=submitter_user_id))
        changed_fields = [ActivityField.STATUS]

    return UpsertOutcome(
        decision=DuplicateDecision.SAME,
        activity_id=target_id,
        created=False,
        status=ActivityStatus(parent.status),
        candidate_activity_id=None,
        similarity=similarity,
        changed_fields=changed_fields,
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=False,
    )


def get_catalog_analytics(db: Session, *, days: int = 14) -> dict[str, object]:
    """Return activity counts (published vs filtered out), daily trend, and C1-C5 breakdown."""
    models = _require_read_runtime().models
    Activity = models.Activity
    today_vn = timeutil.to_local(timeutil.now()).date()
    start_day = today_vn - timedelta(days=days - 1)
    start_utc = datetime(
        start_day.year, start_day.month, start_day.day, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)

    rows = list(db.execute(select(Activity.status, Activity.created_at)).all())
    valid_statuses = {ActivityStatus.PUBLISHED.value, ActivityStatus.PENDING_REVIEW.value}
    daily_valid: dict = {}
    for status, created_at in rows:
        if status in valid_statuses and created_at >= start_utc:
            d = timeutil.to_local(created_at).date()
            daily_valid[d] = daily_valid.get(d, 0) + 1

    filter_rows = db.execute(
        text(
            "SELECT category_code, COUNT(DISTINCT activity_id) "
            "FROM activity_drl_filter "
            "WHERE category_code IS NOT NULL "
            "GROUP BY category_code"
        )
    ).all()
    category_counts = {str(code): int(cnt) for code, cnt in filter_rows}

    return {
        "total_activities": len(rows),
        "published_total": sum(1 for status, _ in rows if status == ActivityStatus.PUBLISHED.value),
        "pending_review_total": sum(
            1 for status, _ in rows if status == ActivityStatus.PENDING_REVIEW.value
        ),
        "rejected_total": sum(1 for status, _ in rows if status == ActivityStatus.REJECTED.value),
        "valid_total": sum(1 for status, _ in rows if status in valid_statuses),
        "daily_valid": daily_valid,
        "category_counts": category_counts,
        "start_day": start_day,
    }
