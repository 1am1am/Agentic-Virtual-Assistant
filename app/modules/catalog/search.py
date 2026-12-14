"""Catalog read-query builders and visibility filters.

Owner: M6 | Layer: L3 | Status: implementation (M6-013)
Private to this module: other modules must not import it.
Contract: docs/03 §4.4 | Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import (
    BinaryExpression,
    ColumnElement,
    Select,
    and_,
    case,
    false,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.orm import Session

from app.contracts.activity import ActivitySearchQuery
from app.contracts.enums import ActivityStatus, RejectReason
from app.core.errors import NotFoundError
from app.models.catalog import ACTIVITY_DRL_FILTER as _DRL_FILTER_VIEW
from app.modules.catalog.config import DedupBlocking
from app.modules.catalog.embeddings import validate_storage_vector
from app.modules.catalog.storage import CATALOG_MODELS, _CatalogModelsBundle

_VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
# NFD decomposes Vietnamese marks, but đ/Đ require explicit transliteration.
_VN_FOLD_CHARS = "đĐ\u0300\u0301\u0303\u0309\u0323\u0302\u0306\u031b"
_VN_FOLD_MAP = str.maketrans(dict(zip(_VN_FOLD_CHARS, ["d", "D", *([None] * 8)], strict=True)))

# --- Read Visibility & Activity Queries ------------------------------------------------------


_PUBLIC_READ_STATUSES = (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED)
_OWNER_READ_STATUSES = (ActivityStatus.PENDING_CONFIRMATION, ActivityStatus.PENDING_REVIEW)
_DEDUP_SHARED_STATUSES = (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW)
_PENDING_CONFIRMATION_ONLY = (ActivityStatus.PENDING_CONFIRMATION,)


def _visible_with_owner(
    status: str,
    created_by: UUID | None,
    viewer: UUID | None,
    everyone: tuple[ActivityStatus, ...],
    owner_only: tuple[ActivityStatus, ...],
) -> bool:
    return status in everyone or (
        status in owner_only and viewer is not None and created_by == viewer
    )


def _can_read_activity(status: str, created_by: UUID | None, viewer: UUID | None) -> bool:
    """Ordinary Catalog reads allow public rows and the viewer's own pending rows."""
    return _visible_with_owner(
        status, created_by, viewer, _PUBLIC_READ_STATUSES, _OWNER_READ_STATUSES
    )


def _can_read_public_history(status: str) -> bool:
    """Revisions and batch reads share published/cancelled visibility."""
    return status in _PUBLIC_READ_STATUSES


def _can_read_mutation_target(status: str, created_by: UUID | None, viewer: UUID | None) -> bool:
    """Locked cancel, postpone and manual-merge targets have a narrower pending scope."""
    return _visible_with_owner(
        status, created_by, viewer, _PUBLIC_READ_STATUSES, _PENDING_CONFIRMATION_ONLY
    )


def _can_rank_dedup_candidate(status: str, created_by: UUID | None, submitter: UUID | None) -> bool:
    """Pending review can be ranked internally without granting public read access."""
    return _visible_with_owner(
        status, created_by, submitter, _DEDUP_SHARED_STATUSES, _PENDING_CONFIRMATION_ONLY
    )


def _search_statuses(
    *, include_cancelled: bool, cancelled_only: bool
) -> tuple[ActivityStatus, ...]:
    if cancelled_only:
        return (ActivityStatus.CANCELLED,)
    if include_cancelled:
        return _PUBLIC_READ_STATUSES
    return (ActivityStatus.PUBLISHED,)


def _can_offer_duplicate_hint(status: str, created_by: UUID | None, submitter: UUID | None) -> bool:
    """A pending review may count as an internal match without exposing it as a hint."""
    return status != ActivityStatus.PENDING_REVIEW or (
        submitter is not None and created_by == submitter
    )


def _visibility_clause(
    models: _CatalogModelsBundle,
    viewer_id: UUID | None,
    everyone: tuple[ActivityStatus, ...],
    owner_only: tuple[ActivityStatus, ...],
) -> ColumnElement[bool] | BinaryExpression:
    activity = models.Activity
    shared = activity.status.in_([status.value for status in everyone])
    if viewer_id is None:
        return shared
    viewer = viewer_id if isinstance(viewer_id, UUID) else UUID(str(viewer_id))
    owned = (
        activity.status == owner_only[0].value
        if len(owner_only) == 1
        else activity.status.in_([status.value for status in owner_only])
    )
    return or_(shared, and_(owned, activity.created_by == viewer))


def _activity_read_visibility_clause(
    models: _CatalogModelsBundle, viewer_id: UUID | None
) -> ColumnElement[bool] | BinaryExpression:
    return _visibility_clause(models, viewer_id, _PUBLIC_READ_STATUSES, _OWNER_READ_STATUSES)


def _select_activity_by_id(
    models: _CatalogModelsBundle,
    activity_id: UUID,
    *,
    viewer_id: UUID | None = None,
) -> Select[Any]:
    """Build SELECT statement for single activity by ID scoped by read visibility.

    Always scopes ID lookup by id == activity_id AND read_visibility_clause.
    """
    if activity_id is None:
        raise ValueError("activity_id is required and cannot be None")
    a_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))

    visibility = _activity_read_visibility_clause(models, viewer_id)
    return select(models.Activity).where(models.Activity.id == a_id, visibility)


@dataclass(frozen=True)
class SubmissionPost:
    """Minimal history projection. Never include a private title or a moderation note."""

    id: UUID
    created_at: datetime
    status: ActivityStatus
    title: str | None
    ever_published: bool = False
    initial_rejected: bool = False


def submission_posts(
    db: Session, viewer_id: UUID, *, linked_ids: set[UUID], unlinked_limit: int = 0
) -> list[SubmissionPost]:
    """Read referenced posts, or the viewer's own posts missing from their raw history.

    A rejected post is only a receipt for its creator, except that a formerly published
    post referenced by a submitter's raw history returns a redacted withdrawal receipt
    (title=None, ever_published=True) without exposing private content or admin notes.
    """
    if not isinstance(viewer_id, UUID):
        raise ValueError("viewer_id is required")
    model = CATALOG_MODELS.Activity
    rev = CATALOG_MODELS.ActivityRevision
    visible = _activity_read_visibility_clause(CATALOG_MODELS, viewer_id)
    ever_published = (
        select(1)
        .where(
            rev.activity_id == model.id,
            or_(
                rev.changes.contains([{"field": "status", "new": ActivityStatus.PUBLISHED.value}]),
                rev.changes.contains([{"field": "status", "old": ActivityStatus.PUBLISHED.value}]),
                rev.changes.contains([{"field": "status", "old": ActivityStatus.CANCELLED.value}]),
            ),
        )
        .exists()
    )
    initial_rejected = (
        select(1)
        .where(
            rev.activity_id == model.id,
            rev.changes.contains(
                [
                    {
                        "field": "status",
                        "old": ActivityStatus.PENDING_REVIEW.value,
                        "new": ActivityStatus.REJECTED.value,
                    }
                ]
            ),
        )
        .exists()
    )
    rejected = and_(
        model.created_by == viewer_id,
        model.status == ActivityStatus.REJECTED,
        model.reject_reason == RejectReason.ADMIN_REJECTED,
    )
    stmt = select(
        model.id,
        model.created_at,
        model.status,
        case((visible, model.title), else_=None),
        ever_published,
        initial_rejected,
    )
    if unlinked_limit:
        stmt = (
            stmt.where(
                or_(visible, rejected),
                model.created_by == viewer_id,
                model.id.not_in(linked_ids),
            )
            .order_by(model.created_at.desc(), model.id.desc())
            .limit(unlinked_limit)
        )
    elif linked_ids:
        withdrawn_published = and_(
            model.status == ActivityStatus.REJECTED,
            ever_published,
        )
        stmt = stmt.where(
            or_(visible, rejected, withdrawn_published),
            model.id.in_(linked_ids),
        )
    else:
        return []
    return [
        SubmissionPost(
            aid,
            created,
            ActivityStatus(status),
            title,
            bool(was_published),
            bool(was_initial_rejected) and not bool(was_published),
        )
        for aid, created, status, title, was_published, was_initial_rejected in db.execute(stmt)
    ]


def lock_public_schedule(db: Session, activity_id: UUID) -> None:
    """Hold a read lock on an activity's schedule while a student confirms a session."""
    activity = CATALOG_MODELS.Activity
    visible = _activity_read_visibility_clause(CATALOG_MODELS, None)
    stmt = select(activity.id).where(activity.id == activity_id, visible).with_for_update(read=True)
    if db.scalar(stmt) is None:
        raise NotFoundError("Không tìm thấy hoạt động.")


def _select_activities_by_ids(
    models: _CatalogModelsBundle,
    activity_ids: Sequence[UUID],
) -> Select[Any]:
    """Build SELECT statement for multiple activities by IDs (get_activities contract).

    Returns published and cancelled activities only. Does NOT return pending even for owner.
    Empty IDs compiles to false predicate without executing table scans.
    """
    if (
        activity_ids is None
        or isinstance(activity_ids, (str, bytes))
        or not isinstance(activity_ids, Sequence)
    ):
        raise TypeError(
            f"activity_ids must be a sequence of UUIDs, got {type(activity_ids).__name__}"
        )

    if not activity_ids:
        return select(models.Activity).where(false())

    validated_ids = [aid if isinstance(aid, UUID) else UUID(str(aid)) for aid in activity_ids]
    public_statuses = [status.value for status in _PUBLIC_READ_STATUSES]
    return select(models.Activity).where(
        models.Activity.id.in_(validated_ids),
        models.Activity.status.in_(public_statuses),
    )


def _select_activities_by_canonical_url(
    models: _CatalogModelsBundle,
    canonical_url: str,
    *,
    viewer_id: UUID | None = None,
) -> Select[Any]:
    """Build SELECT statement for canonical URL lookup limited to 2 candidate IDs.

    Matches either primary Activity.canonical_url or an owned ActivitySourceLink URL alias.
    EXISTS correlation ensures parent activities are returned at most once without joins.
    Visibility restricts results to published/cancelled or viewer's own pending activity.
    Results are ordered deterministically by id ASC and limited to 2 rows to detect ambiguity.
    """
    if not isinstance(canonical_url, str) or not canonical_url:
        raise ValueError("canonical_url must be a nonempty string")
    v_id = viewer_id if viewer_id is None or isinstance(viewer_id, UUID) else UUID(str(viewer_id))
    visibility = _activity_read_visibility_clause(models, v_id)
    source = models.ActivitySourceLink
    exists_source = (
        select(1)
        .where(
            source.activity_id == models.Activity.id,
            source.url == canonical_url,
        )
        .exists()
    )
    url_match = or_(models.Activity.canonical_url == canonical_url, exists_source)
    return (
        select(models.Activity.id)
        .where(url_match, visibility)
        .order_by(models.Activity.id.asc())
        .limit(2)
    )


# --- Activity Search Queries -----------------------------------------------------------------


def _escape_like_pattern(text: str) -> str:
    r"""Escape wildcard and escape characters for SQL LIKE / ILIKE.

    Escapes '\' -> '\\', '%' -> '\%', '_' -> '\_'.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_start_date_bounds(
    query: ActivitySearchQuery,
) -> tuple[datetime | None, datetime | None]:
    """Convert inclusive VN dates without silently clamping unrepresentable bounds."""
    lower = upper = None
    if query.date_from is not None:
        try:
            lower = datetime.combine(query.date_from, datetime.min.time(), _VN_TZ).astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("date_from exceeds representable UTC boundaries") from exc
    if query.date_to is not None:
        try:
            next_day = query.date_to + timedelta(days=1)
            upper = datetime.combine(next_day, datetime.min.time(), _VN_TZ).astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("date_to exceeds representable UTC boundaries") from exc
    return lower, upper


def _build_activity_search_predicates(
    models: _CatalogModelsBundle,
    *,
    query: ActivitySearchQuery,
    now: datetime,
    use_drl_filter_view: bool,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
    cancelled_only: bool = False,
    overlap_dates: bool = False,
) -> list[ColumnElement[bool] | BinaryExpression]:
    """Build SQLAlchemy predicates for catalog search (docs/03 §4.4, M06 §7).

    - Status: published only by default; published and cancelled if query.include_cancelled.
      Never matches pending_confirmation (even if submitter), draft, or rejected.
    - Text: literal substring across title, summary and organizer, with Vietnamese diacritic folding.
    - Dimensions: format, campus_code, and tags array overlap (&&).
    - Local dates: date_from and date_to are local VN dates (Asia/Ho_Chi_Minh).
      Converted to aware UTC lower bound [00:00:00 VN) and exclusive upper bound [00:00:00 VN next day).
      Guarded against date.max overflow.
    - Past activities: when include_past=False, requires end_at IS NULL OR end_at > now.
      Known ended (end_at <= now) is excluded; unknown end stays eligible.
    - Registration: when registration_open_only=True, requires registration_deadline IS NOT NULL
      AND registration_deadline >= now. Unknown deadline is excluded.
    - M5 View: correlated EXISTS on _DRL_FILTER_VIEW for category_codes and bases.
      Raises RuntimeError if view unavailable or if combined choice is unconfigured.
    """
    predicates: list[ColumnElement[bool] | BinaryExpression] = []

    statuses = _search_statuses(
        include_cancelled=query.include_cancelled, cancelled_only=cancelled_only
    )
    status_column = models.Activity.status
    if len(statuses) == 1:
        predicates.append(status_column == statuses[0].value)
    else:
        predicates.append(status_column.in_([status.value for status in statuses]))

    # 2. Text search
    if query.text is not None:
        cleaned_text = query.text.strip()
        if cleaned_text:
            columns = (models.Activity.title, models.Activity.summary, models.Activity.organizer)
            pattern = f"%{_escape_like_pattern(cleaned_text)}%"
            matches = [column.ilike(pattern, escape="\\") for column in columns]
            folded = unicodedata.normalize("NFD", cleaned_text).translate(_VN_FOLD_MAP).strip()
            if folded:
                folded_pattern = f"%{_escape_like_pattern(folded)}%"
                matches.extend(
                    func.translate(
                        func.normalize(column, literal_column("NFD")), _VN_FOLD_CHARS, "dD"
                    ).ilike(folded_pattern, escape="\\")
                    for column in columns
                )
            predicates.append(or_(*matches))

    # 3. Dimensions
    if query.formats:
        format_values = [f.value if hasattr(f, "value") else str(f) for f in query.formats]
        predicates.append(models.Activity.format.in_(format_values))

    if query.campus_codes:
        predicates.append(models.Activity.campus_code.in_(list(query.campus_codes)))

    if query.tags:
        tag_values = [t.value if hasattr(t, "value") else str(t) for t in query.tags]
        predicates.append(models.Activity.tags.overlap(tag_values))

    # 4. Local VN calendar dates -> UTC bounds
    lower_bound, upper_bound = _search_start_date_bounds(query)
    if lower_bound is not None:
        start_in_range = models.Activity.start_at >= lower_bound
        if overlap_dates:
            # Older starts match only if a known interval continues past the boundary.
            predicates.append(
                or_(
                    start_in_range,
                    and_(
                        models.Activity.start_at.is_not(None), models.Activity.end_at > lower_bound
                    ),
                )
            )
        else:
            predicates.append(start_in_range)

    if upper_bound is not None:
        predicates.append(models.Activity.start_at < upper_bound)

    # 5. Past activities
    if not query.include_past:
        past_clauses = [
            models.Activity.end_at.is_(None),
            models.Activity.end_at > now,
        ]
        if hasattr(models.Activity, "schedule_postponed"):
            past_clauses.insert(0, models.Activity.schedule_postponed.is_(True))
        predicates.append(or_(*past_clauses))

    # 6. Registration open only
    if query.registration_open_only:
        predicates.append(
            and_(
                models.Activity.registration_deadline.is_not(None),
                models.Activity.registration_deadline >= now,
            )
        )

    # 7. M5 View filters
    has_categories = bool(query.category_codes)
    has_bases = bool(query.bases)

    if has_categories or has_bases:
        if not use_drl_filter_view:
            raise RuntimeError("M5 activity_drl_filter view is unavailable in this runtime")

        cat_vals = (
            [c.value if hasattr(c, "value") else str(c) for c in query.category_codes]
            if has_categories
            else []
        )
        basis_vals = (
            [b.value if hasattr(b, "value") else str(b) for b in query.bases] if has_bases else []
        )

        if has_categories and has_bases:
            if drl_filter_mode is None:
                raise RuntimeError(
                    "Combined category and basis search filter requires drl_filter_mode configuration"
                )
            if drl_filter_mode == "same_option":
                predicates.append(
                    select(1)
                    .select_from(_DRL_FILTER_VIEW)
                    .where(
                        _DRL_FILTER_VIEW.c.activity_id == models.Activity.id,
                        _DRL_FILTER_VIEW.c.category_code.in_(cat_vals),
                        _DRL_FILTER_VIEW.c.basis.in_(basis_vals),
                    )
                    .exists()
                )
            elif drl_filter_mode == "independent_options":
                predicates.append(
                    select(1)
                    .select_from(_DRL_FILTER_VIEW)
                    .where(
                        _DRL_FILTER_VIEW.c.activity_id == models.Activity.id,
                        _DRL_FILTER_VIEW.c.category_code.in_(cat_vals),
                    )
                    .exists()
                )
                predicates.append(
                    select(1)
                    .select_from(_DRL_FILTER_VIEW)
                    .where(
                        _DRL_FILTER_VIEW.c.activity_id == models.Activity.id,
                        _DRL_FILTER_VIEW.c.basis.in_(basis_vals),
                    )
                    .exists()
                )
            else:
                raise ValueError(
                    f"Unknown drl_filter_mode: {drl_filter_mode!r}, must be 'same_option' or 'independent_options'"
                )
        elif has_categories:
            predicates.append(
                select(1)
                .select_from(_DRL_FILTER_VIEW)
                .where(
                    _DRL_FILTER_VIEW.c.activity_id == models.Activity.id,
                    _DRL_FILTER_VIEW.c.category_code.in_(cat_vals),
                )
                .exists()
            )
        elif has_bases:
            predicates.append(
                select(1)
                .select_from(_DRL_FILTER_VIEW)
                .where(
                    _DRL_FILTER_VIEW.c.activity_id == models.Activity.id,
                    _DRL_FILTER_VIEW.c.basis.in_(basis_vals),
                )
                .exists()
            )

    return predicates


def _select_search_activities_count(
    models: _CatalogModelsBundle,
    *,
    query: ActivitySearchQuery,
    now: datetime,
    use_drl_filter_view: bool,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
    cancelled_only: bool = False,
    overlap_dates: bool = False,
) -> Select[Any]:
    """Build SELECT COUNT statement using identical search predicates as items query."""
    predicates = _build_activity_search_predicates(
        models,
        query=query,
        now=now,
        use_drl_filter_view=use_drl_filter_view,
        drl_filter_mode=drl_filter_mode,
        cancelled_only=cancelled_only,
        overlap_dates=overlap_dates,
    )
    return select(func.count()).select_from(models.Activity).where(*predicates)


def _select_search_activities(
    models: _CatalogModelsBundle,
    *,
    query: ActivitySearchQuery,
    now: datetime,
    use_drl_filter_view: bool,
    drl_filter_mode: Literal["same_option", "independent_options"] | None = None,
    cancelled_only: bool = False,
    overlap_dates: bool = False,
    group_by_status: bool = False,
) -> Select[Any]:
    """Build paginated SELECT statement for search activities.

    Deterministic ordering: start_at ASC NULLS LAST, id ASC.
    Options caller should defer embedding to avoid loading 768-dim vector.
    """
    predicates = _build_activity_search_predicates(
        models,
        query=query,
        now=now,
        use_drl_filter_view=use_drl_filter_view,
        drl_filter_mode=drl_filter_mode,
        cancelled_only=cancelled_only,
        overlap_dates=overlap_dates,
    )
    offset = (query.page - 1) * query.page_size
    stmt = select(models.Activity).where(*predicates)
    if group_by_status:
        # Public results have two possible statuses. PostgreSQL sorts FALSE before TRUE.
        stmt = stmt.order_by((models.Activity.status == ActivityStatus.CANCELLED.value).asc())
    return (
        stmt.order_by(models.Activity.start_at.asc().nulls_last(), models.Activity.id.asc())
        .offset(offset)
        .limit(query.page_size)
    )


def _select_recommendable_activities(
    models: _CatalogModelsBundle,
    now: datetime,
) -> Select[Any]:
    """Build SELECT statement for published activities that have not ended or have unknown end_at.

    Predicate:
      Activity.status == ActivityStatus.PUBLISHED
      AND (Activity.end_at > now OR Activity.end_at IS NULL)
    Ordered by start_at ASC NULLS LAST, then id ASC for deterministic ties.
    Embedding column should be deferred by caller to avoid loading vectors.
    Does not join children/view/sources.
    """
    if not isinstance(models, _CatalogModelsBundle):
        raise TypeError(f"models must be a _CatalogModelsBundle, got {type(models).__name__}")
    if isinstance(now, bool) or not isinstance(now, datetime):
        raise TypeError(f"now must be a datetime, got {type(now).__name__}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware UTC")
    now_offset = now.utcoffset()
    if now_offset is None or now_offset != timedelta(0):
        raise ValueError(f"now must have UTC timezone (offset 0), got offset {now_offset}")

    act = models.Activity
    clause = and_(
        act.status == ActivityStatus.PUBLISHED.value,
        or_(act.end_at > now, act.end_at.is_(None)),
    )
    return select(act).where(clause).order_by(act.start_at.asc().nulls_last(), act.id.asc())


# --- Dedup Candidate Visibility & Canonical URL Queries --------------------------------------


def _dedup_candidate_visibility_clause(
    models: _CatalogModelsBundle, submitter_id: UUID | None
) -> ColumnElement[bool] | BinaryExpression:
    return _visibility_clause(
        models, submitter_id, _DEDUP_SHARED_STATUSES, _PENDING_CONFIRMATION_ONLY
    )


def _select_canonical_url_candidate_ids(
    models: _CatalogModelsBundle,
    canonical_url: str | None,
    *,
    submitter_id: UUID | None = None,
) -> Select[Any]:
    """Build SELECT statement for ALL candidate IDs matching exact canonical URL and candidate visibility.

    Returns uncapped matching candidate IDs ordered deterministically by ID. No LIMIT/first-row pick.
    None or empty canonical_url produces a false predicate (never matches NULL/empty or queries all).
    """
    if not canonical_url:
        return select(models.Activity.id).where(false())

    clause = _dedup_candidate_visibility_clause(models, submitter_id)
    return (
        select(models.Activity.id)
        .where(models.Activity.canonical_url == canonical_url, clause)
        .order_by(models.Activity.id.asc())
    )


def _count_canonical_url_candidates(
    models: _CatalogModelsBundle,
    canonical_url: str | None,
    *,
    submitter_id: UUID | None = None,
) -> Select[Any]:
    """Build COUNT SELECT statement using exact same predicates as candidate IDs query without LIMIT.

    Supports ambiguity and candidate count checking prior to candidate retrieval.
    """
    if not canonical_url:
        return select(func.count()).select_from(models.Activity).where(false())

    clause = _dedup_candidate_visibility_clause(models, submitter_id)
    return (
        select(func.count())
        .select_from(models.Activity)
        .where(models.Activity.canonical_url == canonical_url, clause)
    )


def _select_dedup_candidates(
    models: _CatalogModelsBundle,
    *,
    submitter_user_id: UUID | None,
    canonical_url: str | None,
    start_at: datetime | None,
    now: datetime,
    embedding: Sequence[float] | None,
    blocking: DedupBlocking,
) -> Select[Any]:
    """Build private candidate SELECT builder for dedup matching (docs/02 §9 and M06 §7).

    Visibility:
    - Matches published activities.
    - Matches pending_confirmation activities ONLY for the same known submitter (created_by == submitter_user_id).
    - EXCLUDES cancelled, rejected, draft, and anonymous pending (even created_by IS NULL).

    Blocking predicates (doc02 §9):
    - Exact Activity.canonical_url when canonical_url is a nonempty string.
    - Activity.start_at inclusive between [start_at - date_window_days, start_at + date_window_days]
      when incoming start_at is known.
    - Activity.start_at IS NULL AND Activity.created_at > now - unknown_date_created_within_days.
    - Incoming start_at None produces ONLY the recent unknown date branch (no broad date branch guessed).
    - blocking.organizer_fuzzy is preserved from configuration; doc02 defines no normative SQL
      predicate for organizer_fuzzy, so this builder preserves the config without inventing one.

    Ordering & Limiting:
    - When embedding is provided: 768 numeric finite non-bool components with nonzero norm,
      ordered by installed pgvector cosine_distance operator ASC NULLS LAST, then id ASC for tie-breaking.
    - When embedding is None: deterministic fallback ordered by created_at DESC, id ASC.
    - Limited to blocking.max_candidates in both branches.

    Validation:
    - All inputs validated before SQL build.
    - now and start_at must be finite and timezone-aware UTC.
    - blocking fields must be non-bool nonnegative integers (max_candidates > 0).
    - Timedelta/datetime overflows raise ordinary ValueError without silent clamping.
    - Does not recanonicalize URL or execute database transactions.
    """
    if not isinstance(models, _CatalogModelsBundle):
        raise TypeError(
            f"models must be an instance of _CatalogModelsBundle, got {type(models).__name__}"
        )

    # Submitter UUID validation
    sub_id: UUID | None
    if submitter_user_id is not None:
        if isinstance(submitter_user_id, UUID):
            sub_id = submitter_user_id
        elif isinstance(submitter_user_id, str):
            try:
                sub_id = UUID(submitter_user_id)
            except ValueError as exc:
                raise ValueError(
                    f"submitter_user_id must be a valid UUID, got {submitter_user_id!r}"
                ) from exc
        else:
            raise TypeError(
                f"submitter_user_id must be a UUID or None, got {type(submitter_user_id).__name__}"
            )
    else:
        sub_id = None

    # Canonical URL validation (already canonical, do not recanonicalize)
    if canonical_url is not None and not isinstance(canonical_url, str):
        raise TypeError(
            f"canonical_url must be a string or None, got {type(canonical_url).__name__}"
        )

    # now validation (finite awareUTC)
    if isinstance(now, bool) or not isinstance(now, datetime):
        raise TypeError(f"now must be a datetime, got {type(now).__name__}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware UTC")
    now_offset = now.utcoffset()
    if now_offset is None or now_offset != timedelta(0):
        raise ValueError(f"now must have UTC timezone (offset 0), got offset {now_offset}")

    # start_at validation (optional, finite awareUTC)
    if start_at is not None:
        if isinstance(start_at, bool) or not isinstance(start_at, datetime):
            raise TypeError(f"start_at must be a datetime or None, got {type(start_at).__name__}")
        if start_at.tzinfo is None:
            raise ValueError("start_at must be timezone-aware UTC")
        start_offset = start_at.utcoffset()
        if start_offset is None or start_offset != timedelta(0):
            raise ValueError(
                f"start_at must have UTC timezone (offset 0), got offset {start_offset}"
            )

    # blocking configuration validation
    if not isinstance(blocking, DedupBlocking):
        raise TypeError(f"blocking must be a DedupBlocking instance, got {type(blocking).__name__}")

    for field_name in ("date_window_days", "unknown_date_created_within_days", "organizer_fuzzy"):
        val = getattr(blocking, field_name)
        if isinstance(val, bool) or not isinstance(val, int):
            raise TypeError(f"blocking.{field_name} must be an integer, got {type(val).__name__}")
        if val < 0:
            raise ValueError(f"blocking.{field_name} must be nonnegative, got {val}")

    if isinstance(blocking.max_candidates, bool) or not isinstance(blocking.max_candidates, int):
        raise TypeError(
            f"blocking.max_candidates must be an integer, got {type(blocking.max_candidates).__name__}"
        )
    if blocking.max_candidates <= 0:
        raise ValueError(
            f"blocking.max_candidates must be positive (> 0), got {blocking.max_candidates}"
        )
    if blocking.organizer_fuzzy > 100:
        raise ValueError("blocking.organizer_fuzzy must be between 0 and 100")

    # Timedelta and range overflow checks (raise ordinary ValueError, never silently clamp)
    start_min: datetime | None = None
    start_max: datetime | None = None
    try:
        window_delta = timedelta(days=blocking.date_window_days)
        if start_at is not None:
            start_min = start_at - window_delta
            start_max = start_at + window_delta
    except OverflowError as exc:
        raise ValueError(f"date_window_days causes timedelta/datetime overflow: {exc}") from exc

    try:
        lookback_delta = timedelta(days=blocking.unknown_date_created_within_days)
        unknown_created_after = now - lookback_delta
    except OverflowError as exc:
        raise ValueError(
            f"unknown_date_created_within_days causes timedelta/datetime overflow: {exc}"
        ) from exc

    # Embedding validation & copying
    vec_copy: list[float] | None = None
    if embedding is not None:
        vec_copy = validate_storage_vector(embedding)

    # Visibility clause
    visibility = _dedup_candidate_visibility_clause(models, sub_id)

    # Blocking predicate branches
    blocking_branches: list[ColumnElement[bool] | BinaryExpression] = []

    # 1. Exact canonical URL branch if nonempty string
    if canonical_url is not None and canonical_url != "":
        blocking_branches.append(models.Activity.canonical_url == canonical_url)

    # 2. Start date inclusive window [start-window, start+window] if incoming start known
    if start_at is not None and start_min is not None and start_max is not None:
        blocking_branches.append(models.Activity.start_at.between(start_min, start_max))

    # 3. Stored start NULL and created_at > now - lookback
    blocking_branches.append(
        and_(
            models.Activity.start_at.is_(None),
            models.Activity.created_at > unknown_created_after,
        )
    )

    if len(blocking_branches) == 1:
        blocking_clause = blocking_branches[0]
    else:
        blocking_clause = or_(*blocking_branches)

    stmt = select(models.Activity).where(visibility, blocking_clause)

    if vec_copy is not None:
        stmt = stmt.order_by(
            models.Activity.embedding.cosine_distance(vec_copy).asc().nulls_last(),
            models.Activity.id.asc(),
        )
    else:
        stmt = stmt.order_by(
            models.Activity.created_at.desc(),
            models.Activity.id.asc(),
        )

    return stmt.limit(blocking.max_candidates)


# --- Owned Child Rows Queries ----------------------------------------------------------------


def _select_activity_sessions(
    models: _CatalogModelsBundle,
    activity_id: UUID,
) -> Select[Any]:
    """Build SELECT statement for child sessions of an activity.

    Ordered by position ASC, then id ASC for deterministic tie-breaking.
    PRECONDITION: Caller must first verify that activity_id is authorized and visible via
    _select_activity_by_id or equivalent. Passing an activity_id alone does not authorize access.
    """
    if activity_id is None:
        raise ValueError("activity_id is required and cannot be None")
    a_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))

    return (
        select(models.ActivitySession)
        .where(models.ActivitySession.activity_id == a_id)
        .order_by(models.ActivitySession.position.asc(), models.ActivitySession.id.asc())
    )


def _select_activity_source_urls(
    models: _CatalogModelsBundle,
    activity_id: UUID,
) -> Select[Any]:
    """Build SELECT statement for non-null source URLs of an activity.

    SELECTs url column only. Ordered by first_seen_at ASC, then id ASC for deterministic ties.
    PRECONDITION: Caller must first verify that activity_id is authorized and visible via
    _select_activity_by_id or equivalent. Passing an activity_id alone does not authorize access.
    """
    if activity_id is None:
        raise ValueError("activity_id is required and cannot be None")
    a_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))

    return (
        select(models.ActivitySourceLink.url)
        .where(
            models.ActivitySourceLink.activity_id == a_id,
            models.ActivitySourceLink.url.is_not(None),
        )
        .order_by(
            models.ActivitySourceLink.first_seen_at.asc(),
            models.ActivitySourceLink.id.asc(),
        )
    )


def _select_activity_revisions(
    models: _CatalogModelsBundle,
    activity_id: UUID,
) -> Select[Any]:
    """Build SELECT statement for child revisions of an activity.

    Ordered by created_at DESC, then id DESC for deterministic tie-breaking.
    PRECONDITION: Caller must first verify that activity_id is authorized and visible
    (e.g. published or cancelled via _select_activity_by_id with viewer_id=None).
    Passing an activity_id alone does not authorize access.
    """
    if activity_id is None:
        raise ValueError("activity_id is required and cannot be None")
    a_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))

    return (
        select(models.ActivityRevision)
        .where(models.ActivityRevision.activity_id == a_id)
        .order_by(
            models.ActivityRevision.created_at.desc(),
            models.ActivityRevision.id.desc(),
        )
    )


def _select_sessions_for_activities(
    models: _CatalogModelsBundle, activity_ids: Sequence[UUID]
) -> Select[Any]:
    """Load sessions for already-visible parent IDs in one ordered query."""
    return (
        select(models.ActivitySession)
        .where(models.ActivitySession.activity_id.in_(activity_ids))
        .order_by(
            models.ActivitySession.activity_id,
            models.ActivitySession.position,
            models.ActivitySession.id,
        )
    )


def _select_source_urls_for_activities(
    models: _CatalogModelsBundle, activity_ids: Sequence[UUID]
) -> Select[Any]:
    """Load scoped URL pairs without raw-announcement IDs or external table reads."""
    source = models.ActivitySourceLink
    return (
        select(source.activity_id, source.url)
        .where(source.activity_id.in_(activity_ids), source.url.is_not(None))
        .order_by(source.activity_id, source.first_seen_at, source.id)
    )


def _select_overall_bases(activity_ids: Sequence[UUID]) -> Select[Any]:
    """Read the permitted M5 view without joining/multiplying catalog rows."""
    view = _DRL_FILTER_VIEW
    return (
        select(view.c.activity_id, view.c.overall_basis)
        .where(view.c.activity_id.in_(activity_ids))
        .distinct()
    )
