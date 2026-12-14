"""Moderation service: policy evaluation, admin queue, approve/reject, report escalation (Plan 4A).

Owner: M9, M6 | Layer: L4 | Status: implemented (Plan 4A; Plan 4B: page_id and source of pushed posts)
Public entry file: other modules may import ONLY this file of the package.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

import app.modules.catalog.service as _catalog_service
import app.modules.notifications.service as _notifications_service
from app.contracts.activity import ActivityDTO
from app.contracts.common import Page
from app.contracts.enums import (
    ActivityStatus,
    NotificationType,
    PipelineOutcomeKind,
    RejectReason,
)
from app.contracts.notifications import NotificationPayload
from app.core import accounts, timeutil
from app.core.errors import InvalidStateError, ValidationError
from app.models.ingestion import RawAnnouncement, RawMedia
from app.modules.moderation import policy as _policy_mod
from app.modules.moderation.policy import (
    ModerationActivityContext,
    ModerationMode,
    ModerationPolicy,
    SourceContribution,
)

__all__ = [
    "ModerationActivityContext",
    "ModerationMode",
    "ModerationPolicy",
    "ModerationQueueItem",
    "SourceContribution",
    "load_moderation_policy",
    "decide_status",
    "resolve_initial_status",
    "evaluate_submission_moderation",
    "evaluate_report_escalation",
    "get_moderation_media",
    "list_activity_media_ids",
    "list_pending_queue",
    "approve_activity",
    "reject_activity",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModerationQueueItem:
    """One pending-review activity enriched for the admin moderation queue."""

    activity: ActivityDTO
    source_kind: str
    raw_text: str | None
    raw_url: str | None
    source_count: int
    independent_source_count: int
    submitter_email: str | None
    submitted_at: datetime


def load_moderation_policy(path: Path | None = None) -> ModerationPolicy:
    """[pure] Load moderation policy from ``data/config/moderation.yaml``."""
    return _policy_mod.load_moderation_policy(path)


def decide_status(
    policy: ModerationPolicy,
    activity: ModerationActivityContext | ActivityDTO | ActivityStatus,
    independent_sources: int,
    reports: int,
    *,
    source_kind: str | None = None,
    trusted: bool | None = None,
) -> ActivityStatus:
    """[pure] Decide target ``ActivityStatus`` under ``policy``."""
    return _policy_mod.decide_status(
        policy,
        activity,
        independent_sources,
        reports,
        source_kind=source_kind,
        trusted=trusted,
    )


def _raw_source_kind(row: RawAnnouncement) -> str:
    """Prefer the crawler's stored source, with URL detection for older and manual submissions."""
    return row.source or _policy_mod.detect_source_kind(row.input_type, row.url)


def _load_source_contributions(
    db: Session,
    activity: ActivityDTO,
    raw_ids: list[UUID],
) -> tuple[list[RawAnnouncement], list[SourceContribution]]:
    raw_rows: list[RawAnnouncement] = []
    if raw_ids:
        raw_rows = list(
            db.scalars(
                select(RawAnnouncement)
                .where(RawAnnouncement.id.in_(raw_ids))
                .order_by(RawAnnouncement.created_at.asc(), RawAnnouncement.id.asc())
            ).all()
        )
    user_ids: list[UUID] = [row.submitted_by for row in raw_rows if row.submitted_by is not None]
    if activity.created_by is not None:
        user_ids.append(activity.created_by)
    user_info = accounts.get_users_moderation_info(db, user_ids)

    contributions: list[SourceContribution] = []
    for row in raw_rows:
        info = user_info.get(row.submitted_by) if row.submitted_by is not None else None
        contributions.append(
            SourceContribution(
                submitted_by=row.submitted_by,
                submitter_email=info.email if info is not None else None,
                submitter_created_at=info.created_at if info is not None else None,
                page_id=row.source_page_id,  # Plan 4B: one page counts once
                source_kind=_raw_source_kind(row),
                url=row.url,
            )
        )
    if not contributions and activity.created_by is not None:
        info = user_info.get(activity.created_by)
        contributions.append(
            SourceContribution(
                submitted_by=activity.created_by,
                submitter_email=info.email if info is not None else None,
                submitter_created_at=info.created_at if info is not None else None,
                page_id=None,
                source_kind=_policy_mod.detect_source_kind("text", activity.canonical_url),
                url=activity.canonical_url,
            )
        )
    return raw_rows, contributions


def _resolve_activity_source_kind(
    explicit_source_kind: str | None,
    contributions: list[SourceContribution],
    activity: ActivityDTO,
) -> str:
    if explicit_source_kind:
        return explicit_source_kind.strip().casefold()
    kinds = [c.source_kind for c in contributions if c.source_kind]
    if "facebook" in kinds:
        return "facebook"
    if kinds:
        return kinds[0]
    if activity.canonical_url or activity.source_urls:
        return _policy_mod.detect_source_kind(
            "url", activity.canonical_url or activity.source_urls[0]
        )
    return "text"


def _catalog_moderation_ready() -> bool:
    """True when catalog runtime is bound (or a moderation-capable test adapter is installed)."""
    ready_fn = getattr(_catalog_service, "_is_moderation_ready", None)
    if callable(ready_fn):
        return bool(ready_fn())
    return callable(getattr(_catalog_service, "get_activity_for_admin", None)) and callable(
        getattr(_catalog_service, "moderate_activity_status", None)
    )


def resolve_initial_status(
    db: Session,
    *,
    submitter_user_id: UUID | None,
    activity_id: UUID | None = None,
    raw_announcement_id: UUID | None = None,
    source_url: str | None = None,
    source_kind: str | None = None,
    policy: ModerationPolicy | None = None,
) -> ActivityStatus:
    """[service] Decide ``PUBLISHED`` vs ``PENDING_REVIEW`` inside Catalog BEFORE staging/publishing.

    Called by M6's Catalog runtime seam (bound in ``app/main.py``) for newly created,
    newly confirmed, or pending-review-merged activities so ``ActivityPublished`` is never
    emitted prematurely and existing ``PUBLISHED`` rows are never demoted.
    """
    active_policy = policy if policy is not None else load_moderation_policy()

    raw_ids: list[UUID] = []
    if activity_id is not None:
        raw_ids.extend(
            _catalog_service.list_activity_source_raw_ids(db, [activity_id]).get(activity_id, [])
        )
    if raw_announcement_id is not None and raw_announcement_id not in raw_ids:
        raw_ids.append(raw_announcement_id)

    raw_rows: list[RawAnnouncement] = []
    if raw_ids:
        raw_rows = list(
            db.scalars(
                select(RawAnnouncement)
                .where(RawAnnouncement.id.in_(raw_ids))
                .order_by(RawAnnouncement.created_at.asc(), RawAnnouncement.id.asc())
            ).all()
        )

    user_ids: list[UUID] = [row.submitted_by for row in raw_rows if row.submitted_by is not None]
    if submitter_user_id is not None and submitter_user_id not in user_ids:
        user_ids.append(submitter_user_id)
    user_info = accounts.get_users_moderation_info(db, user_ids) if user_ids else {}

    contributions: list[SourceContribution] = []
    for row in raw_rows:
        info = user_info.get(row.submitted_by) if row.submitted_by is not None else None
        contributions.append(
            SourceContribution(
                submitted_by=row.submitted_by,
                submitter_email=info.email if info is not None else None,
                submitter_created_at=info.created_at if info is not None else None,
                page_id=row.source_page_id,  # Plan 4B: one page counts once
                source_kind=_raw_source_kind(row),
                url=row.url,
            )
        )
    if submitter_user_id is not None and not any(
        c.submitted_by == submitter_user_id for c in contributions
    ):
        info = user_info.get(submitter_user_id)
        contributions.append(
            SourceContribution(
                submitted_by=submitter_user_id,
                submitter_email=info.email if info is not None else None,
                submitter_created_at=info.created_at if info is not None else None,
                page_id=None,
                source_kind=_policy_mod.detect_source_kind(source_kind or "text", source_url),
                url=source_url,
            )
        )

    resolved_kind: str
    if source_kind:
        resolved_kind = source_kind.strip().casefold()
    else:
        kinds = [c.source_kind for c in contributions if c.source_kind]
        if "facebook" in kinds:
            resolved_kind = "facebook"
        elif kinds:
            resolved_kind = kinds[0]
        else:
            resolved_kind = _policy_mod.detect_source_kind(
                "url" if source_url else "text", source_url
            )

    is_system_crawl = submitter_user_id is None and not any(
        c.submitted_by is not None for c in contributions
    )
    if is_system_crawl and resolved_kind not in active_policy.per_source_mode:
        return ActivityStatus.PUBLISHED

    now_dt = timeutil.now()
    independent = _policy_mod.count_independent_sources(
        contributions,
        min_account_age_hours=active_policy.min_account_age_hours,
        now=now_dt,
    )
    extra_ids = [source_url] if source_url else []
    trusted = _policy_mod.is_trusted_source(
        active_policy,
        contributions,
        extra_identifiers=extra_ids,
    )
    return decide_status(
        active_policy,
        ModerationActivityContext(status=ActivityStatus.PENDING_REVIEW, source_kind=resolved_kind),
        independent_sources=independent,
        reports=0,
        trusted=trusted,
    )


def evaluate_submission_moderation(
    db: Session,
    activity_id: UUID,
    *,
    source_kind: str | None = None,
    policy: ModerationPolicy | None = None,
    is_new_submission: bool = False,
) -> ActivityStatus:
    """[service] Evaluate moderation state after a submission links to an activity.

    Never commits; caller owns the transaction.
    - Existing ``PUBLISHED`` activities (``is_new_submission=False``) ALWAYS stay ``PUBLISHED``:
      duplicate re-submissions never demote an already-approved public activity.
    - Auto-publishes ``PENDING_REVIEW`` -> ``PUBLISHED`` in ``hybrid`` mode once independent
      sources reach ``auto_approve_min_independent_sources`` or a trusted source links to it.
    - When ``is_new_submission=True`` and a test fake created a brand-new row directly as
      ``PUBLISHED``, transitions it to ``PENDING_REVIEW`` if policy requires review.
    """
    if not _catalog_moderation_ready():
        return ActivityStatus.PUBLISHED
    active_policy = policy if policy is not None else load_moderation_policy()
    activity = _catalog_service.get_activity_for_admin(db, activity_id)
    if activity.status == ActivityStatus.PUBLISHED and not is_new_submission:
        return ActivityStatus.PUBLISHED
    if activity.status not in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW):
        return activity.status

    raw_id_map = _catalog_service.list_activity_source_raw_ids(db, [activity_id])
    _, contributions = _load_source_contributions(db, activity, raw_id_map.get(activity_id, []))
    resolved_kind = _resolve_activity_source_kind(source_kind, contributions, activity)
    is_system_crawl = activity.created_by is None and not any(
        c.submitted_by is not None for c in contributions
    )
    if is_system_crawl and resolved_kind not in active_policy.per_source_mode:
        target_status = ActivityStatus.PUBLISHED
    else:
        now_dt = timeutil.now()
        independent = _policy_mod.count_independent_sources(
            contributions,
            min_account_age_hours=active_policy.min_account_age_hours,
            now=now_dt,
        )
        trusted = _policy_mod.is_trusted_source(
            active_policy,
            contributions,
            extra_identifiers=[u for u in (activity.canonical_url, *activity.source_urls) if u],
        )

        decision_ctx = ModerationActivityContext(
            status=ActivityStatus.PENDING_REVIEW,
            source_kind=resolved_kind,
        )
        target_status = decide_status(
            active_policy,
            decision_ctx,
            independent_sources=independent,
            reports=0,
            trusted=trusted,
        )

    if (
        is_new_submission
        and activity.status == ActivityStatus.PUBLISHED
        and target_status == ActivityStatus.PENDING_REVIEW
    ):
        _catalog_service.moderate_activity_status(
            db,
            None,
            activity_id,
            ActivityStatus.PENDING_REVIEW,
            note_vi=None,
            emit_published_event=False,
        )
        return ActivityStatus.PENDING_REVIEW

    if (
        activity.status == ActivityStatus.PENDING_REVIEW
        and target_status == ActivityStatus.PUBLISHED
    ):
        _catalog_service.moderate_activity_status(
            db,
            None,
            activity_id,
            ActivityStatus.PUBLISHED,
            note_vi="Tự động duyệt do đạt ngưỡng nguồn độc lập hoặc nguồn tin cậy.",
            emit_published_event=True,
        )
        return ActivityStatus.PUBLISHED

    return activity.status


def evaluate_report_escalation(
    db: Session,
    activity_id: UUID,
    open_report_count: int,
    *,
    policy: ModerationPolicy | None = None,
) -> bool:
    """[service] Escalate a ``PUBLISHED`` activity back to ``PENDING_REVIEW`` after enough reports."""
    if not _catalog_moderation_ready():
        return False
    active_policy = policy if policy is not None else load_moderation_policy()
    activity = _catalog_service.get_activity_for_admin(db, activity_id)
    if activity.status != ActivityStatus.PUBLISHED:
        return False
    target = decide_status(
        active_policy,
        activity,
        independent_sources=0,
        reports=open_report_count,
    )
    if target == ActivityStatus.PENDING_REVIEW:
        _catalog_service.moderate_activity_status(
            db,
            None,
            activity_id,
            ActivityStatus.PENDING_REVIEW,
            note_vi=(
                f"Tự động ẩn và đưa về hàng đợi duyệt sau {open_report_count} báo cáo thông tin sai."
            ),
            emit_published_event=False,
        )
        return True
    return False


_QUEUE_SCAN_SIZE = 100


def _pending_activities(db: Session, title: str, page: int, page_size: int) -> Page[ActivityDTO]:
    return _catalog_service.admin_catalog.page(
        db,
        statuses=(ActivityStatus.PENDING_REVIEW,),
        title=title,
        page=page,
        page_size=page_size,
        nearest_event_first=True,
    )


def _source_kinds(db: Session, activities: list[ActivityDTO]) -> dict[UUID, str]:
    raw_by_activity = _catalog_service.list_activity_source_raw_ids(
        db, [activity.id for activity in activities]
    )
    raw_ids = {raw_id for ids in raw_by_activity.values() for raw_id in ids}
    raw_rows = (
        db.scalars(
            select(RawAnnouncement)
            .where(RawAnnouncement.id.in_(raw_ids))
            .options(
                load_only(
                    RawAnnouncement.id,
                    RawAnnouncement.created_at,
                    RawAnnouncement.input_type,
                    RawAnnouncement.url,
                    RawAnnouncement.source,
                )
            )
            .order_by(RawAnnouncement.created_at, RawAnnouncement.id)
        ).all()
        if raw_ids
        else []
    )
    metadata = {row.id: (position, _raw_source_kind(row)) for position, row in enumerate(raw_rows)}
    result = {}
    for activity in activities:
        ordered = sorted(
            metadata[raw_id]
            for raw_id in raw_by_activity.get(activity.id, [])
            if raw_id in metadata
        )
        contributions = [SourceContribution(source_kind=kind) for _, kind in ordered]
        if not contributions and activity.created_by is not None:
            contributions = [
                SourceContribution(
                    source_kind=_policy_mod.detect_source_kind("text", activity.canonical_url)
                )
            ]
        result[activity.id] = _resolve_activity_source_kind(None, contributions, activity)
    return result


def _matches_queue_filters(
    activity: ActivityDTO,
    *,
    source: str | None,
    actual_source: str | None,
    confidence: str | None,
    readiness: str | None,
) -> bool:
    if source and source != "all" and actual_source != source:
        return False
    if confidence and confidence != "all" and activity.confidence_level.value != confidence:
        return False
    if readiness == "ready":
        return not activity.uncertain_fields and not activity.missing_fields
    if readiness == "needs_review":
        return bool(activity.uncertain_fields or activity.missing_fields)
    return True


def _filtered_pending_page(
    db: Session,
    title: str,
    source: str | None,
    confidence: str | None,
    readiness: str | None,
    page: int,
    page_size: int,
) -> Page[ActivityDTO]:
    """Classify queue metadata before paginating, keeping only the requested or last page."""
    total = 0
    batch_number = 1
    start = (page - 1) * page_size
    selected: list[ActivityDTO] = []
    last_page: list[ActivityDTO] = []
    needs_source = bool(source and source != "all")
    while True:
        batch = _pending_activities(db, title, batch_number, _QUEUE_SCAN_SIZE)
        if batch.page != batch_number or not batch.items:
            break
        kinds = _source_kinds(db, batch.items) if needs_source else {}
        for activity in batch.items:
            if not _matches_queue_filters(
                activity,
                source=source,
                actual_source=kinds.get(activity.id),
                confidence=confidence,
                readiness=readiness,
            ):
                continue
            if total % page_size == 0:
                last_page.clear()
            last_page.append(activity)
            if start <= total < start + page_size:
                selected.append(activity)
            total += 1
        if batch_number * _QUEUE_SCAN_SIZE >= batch.total:
            break
        batch_number += 1
    return Page[ActivityDTO](
        items=selected or last_page,
        total=total,
        page=min(page, max(1, (total + page_size - 1) // page_size)),
        page_size=page_size,
    )


def _page_pending_queue(
    db: Session,
    *,
    source_filter: str | None = None,
    confidence_filter: str | None = None,
    readiness_filter: str | None = None,
    title: str = "",
    page: int = 1,
    page_size: int = 12,
    policy: ModerationPolicy | None = None,
) -> Page[ModerationQueueItem]:
    """Page the queue and load raw text only for the activities being displayed."""
    active_policy = policy if policy is not None else load_moderation_policy()
    has_filter = (
        (source_filter and source_filter != "all")
        or (confidence_filter and confidence_filter != "all")
        or (readiness_filter and readiness_filter != "all")
    )
    results = (
        _filtered_pending_page(
            db,
            title,
            source_filter,
            confidence_filter,
            readiness_filter,
            page,
            page_size,
        )
        if has_filter
        else _pending_activities(db, title, page, page_size)
    )
    return Page[ModerationQueueItem](
        items=_queue_items(db, results.items, active_policy, prefer_matching_source=True),
        total=results.total,
        page=results.page,
        page_size=results.page_size,
    )


def list_activity_media_ids(db: Session, activity_ids: list[UUID]) -> dict[UUID, list[UUID]]:
    """[service] Return ordered ``RawMedia`` IDs attached to each activity's raw announcements."""
    if not activity_ids:
        return {}
    raw_by_activity = _catalog_service.list_activity_source_raw_ids(db, activity_ids)
    raw_ids = {raw_id for ids in raw_by_activity.values() for raw_id in ids}
    if not raw_ids:
        return {}
    media_rows = db.scalars(
        select(RawMedia)
        .where(RawMedia.raw_announcement_id.in_(raw_ids))
        .options(load_only(RawMedia.id, RawMedia.raw_announcement_id))
        .order_by(RawMedia.position.asc(), RawMedia.created_at.asc())
    ).all()
    by_raw: dict[UUID, list[UUID]] = {}
    for media in media_rows:
        by_raw.setdefault(media.raw_announcement_id, []).append(media.id)
    return {
        aid: [mid for raw_id in raw_by_activity.get(aid, []) for mid in by_raw.get(raw_id, ())]
        for aid in activity_ids
        if any(by_raw.get(raw_id) for raw_id in raw_by_activity.get(aid, []))
    }


def get_moderation_media(db: Session, media_id: UUID) -> tuple[bytes, str] | None:
    """[service] Fetch ``(data, mime)`` of a ``RawMedia`` row for admin moderation preview."""
    row = db.scalar(select(RawMedia).where(RawMedia.id == media_id))
    if row is None:
        return None
    return (row.data, row.mime)


def list_pending_queue(
    db: Session,
    *,
    source_filter: str | None = None,
    limit: int = 50,
    policy: ModerationPolicy | None = None,
) -> list[ModerationQueueItem]:
    """Read pending reviews for bounded service callers."""
    activities = _catalog_service.list_pending_review_activities(db, limit=limit)
    if not activities:
        return []
    active_policy = policy if policy is not None else load_moderation_policy()
    source = (source_filter or "").strip().casefold()
    items = _queue_items(db, activities, active_policy, prefer_matching_source=False)
    return (
        [item for item in items if item.source_kind == source]
        if source not in ("", "all")
        else items
    )


def _queue_items(
    db: Session,
    activities: list[ActivityDTO],
    policy: ModerationPolicy,
    *,
    prefer_matching_source: bool,
) -> list[ModerationQueueItem]:
    raw_id_map = _catalog_service.list_activity_source_raw_ids(
        db, [activity.id for activity in activities]
    )
    now_dt = timeutil.now()
    items = []
    for activity in activities:
        raw_rows, contributions = _load_source_contributions(
            db, activity, raw_id_map.get(activity.id, [])
        )
        source_kind = _resolve_activity_source_kind(None, contributions, activity)
        source_raw = next(
            (
                row
                for row in raw_rows
                if not prefer_matching_source or _raw_source_kind(row) == source_kind
            ),
            None,
        )
        items.append(
            ModerationQueueItem(
                activity=activity,
                source_kind=source_kind,
                raw_text=source_raw.raw_text if source_raw is not None else None,
                raw_url=(
                    source_raw.url if source_raw and source_raw.url else activity.canonical_url
                ),
                source_count=max(len(raw_rows), 1),
                independent_source_count=_policy_mod.count_independent_sources(
                    contributions,
                    min_account_age_hours=policy.min_account_age_hours,
                    now=now_dt,
                ),
                submitter_email=next(
                    (c.submitter_email for c in contributions if c.submitter_email), None
                ),
                submitted_at=activity.created_at,
            )
        )
    return items


def _notify_submitter(
    db: Session,
    *,
    submitter_id: UUID | None,
    activity_id: UUID,
    revision_id: UUID | None,
    title_vi: str,
    message_vi: str,
    link: str | None,
) -> None:
    if submitter_id is None:
        return
    try:
        _notifications_service.notify(
            db,
            submitter_id,
            NotificationType.MODERATION_DECISION,
            activity_id,
            title_vi,
            message_vi,
            payload=NotificationPayload(
                link=link,
                revision_id=revision_id,
            ),
        )
    except Exception:
        logger.warning(
            "Failed to send moderation notification for activity_id=%s",
            activity_id,
            exc_info=True,
        )


def _load_linked_raw_rows(db: Session, activity_id: UUID) -> list[RawAnnouncement]:
    raw_ids = _catalog_service.list_activity_source_raw_ids(db, [activity_id]).get(activity_id, [])
    if not raw_ids:
        return []
    return list(
        db.scalars(
            select(RawAnnouncement)
            .where(RawAnnouncement.id.in_(raw_ids))
            .order_by(RawAnnouncement.created_at.asc(), RawAnnouncement.id.asc())
        ).all()
    )


def _collect_contributor_ids(
    activity: ActivityDTO,
    raw_rows: list[RawAnnouncement],
) -> list[UUID]:
    recipients: list[UUID] = []
    if activity.created_by is not None:
        recipients.append(activity.created_by)
    for row in raw_rows:
        if row.submitted_by is not None and row.submitted_by not in recipients:
            recipients.append(row.submitted_by)
    return recipients


def _sync_contributor_outcomes(
    raw_rows: list[RawAnnouncement],
    *,
    activity_id: UUID,
    approved: bool,
    reject_reason_vi: str | None = None,
) -> None:
    """Update hidden-link ``pending_review`` outcomes on duplicate contributors' raw submissions.

    While pending, duplicate contributors had ``activity_id=None`` so the first submitter's
    unreviewed activity was never leaked. Once approved (public), attach ``activity_id`` so each
    contributor sees a live clickable link on ``/submissions``; once rejected, record the reason
    without leaking an ID.
    """
    for row in raw_rows:
        if not row.outcome:
            continue
        changed = False
        updated: list[dict[str, object]] = []
        for entry in row.outcome:
            if (
                isinstance(entry, dict)
                and entry.get("kind") == PipelineOutcomeKind.PENDING_REVIEW.value
                and not entry.get("activity_id")
            ):
                changed = True
                if approved:
                    updated.append(
                        {
                            "kind": PipelineOutcomeKind.MERGED.value,
                            "activity_id": str(activity_id),
                            "message_vi": "Hoạt động bạn gửi đã được quản trị viên duyệt và công bố.",
                        }
                    )
                else:
                    updated.append(
                        {
                            "kind": PipelineOutcomeKind.REUSED_PREVIOUS.value,
                            "activity_id": None,
                            "message_vi": f"Quản trị viên đã từ chối hoạt động. Lý do: {reject_reason_vi}",
                        }
                    )
            else:
                updated.append(entry)
        if changed:
            row.outcome = updated


def approve_activity(
    db: Session,
    admin_user_id: UUID,
    activity_id: UUID,
    *,
    note_vi: str | None = None,
) -> ActivityDTO:
    """[service] Approve a ``PENDING_REVIEW`` activity -> ``PUBLISHED``, record revision, notify all contributors."""
    activity = _catalog_service.get_activity_for_admin(db, activity_id)
    if activity.status != ActivityStatus.PENDING_REVIEW:
        raise InvalidStateError("Hoạt động này không còn ở trạng thái chờ duyệt.")

    summary_note = (note_vi or "").strip() or "Quản trị viên đã duyệt hoạt động."
    revision = _catalog_service.moderate_activity_status(
        db,
        admin_user_id,
        activity_id,
        ActivityStatus.PUBLISHED,
        note_vi=summary_note,
        emit_published_event=True,
    )
    if revision is None:
        raise InvalidStateError("Hoạt động này không còn ở trạng thái chờ duyệt.")
    linked_rows = _load_linked_raw_rows(db, activity_id)
    _sync_contributor_outcomes(linked_rows, activity_id=activity_id, approved=True)
    for recipient_id in _collect_contributor_ids(activity, linked_rows):
        _notify_submitter(
            db,
            submitter_id=recipient_id,
            activity_id=activity_id,
            revision_id=revision.id,
            title_vi=f"Hoạt động đã được duyệt: {activity.title}",
            message_vi="Thông báo bạn gửi đã được quản trị viên duyệt và công bố lên danh mục.",
            link=f"/activities/{activity_id}",
        )
    return _catalog_service.get_activity_for_admin(db, activity_id)


def reject_activity(
    db: Session,
    admin_user_id: UUID,
    activity_id: UUID,
    *,
    reason_vi: str,
) -> None:
    """[service] Reject a ``PENDING_REVIEW`` activity -> ``REJECTED`` (``ADMIN_REJECTED``), record revision, notify all contributors."""
    cleaned_reason = (reason_vi or "").strip()
    if not cleaned_reason:
        raise ValidationError(
            "Vui lòng nhập lý do từ chối bài đăng.",
            details={"reason_vi": "Lý do từ chối là bắt buộc."},
        )
    if len(cleaned_reason) > 500:
        raise ValidationError(
            "Lý do từ chối không được vượt quá 500 ký tự.",
            details={"reason_vi": "Tối đa 500 ký tự."},
        )

    activity = _catalog_service.get_activity_for_admin(db, activity_id)
    if activity.status != ActivityStatus.PENDING_REVIEW:
        raise InvalidStateError("Hoạt động này không còn ở trạng thái chờ duyệt.")

    revision = _catalog_service.moderate_activity_status(
        db,
        admin_user_id,
        activity_id,
        ActivityStatus.REJECTED,
        reject_reason=RejectReason.ADMIN_REJECTED,
        note_vi=f"Quản trị viên từ chối: {cleaned_reason}",
        emit_published_event=False,
    )
    if revision is None:
        raise InvalidStateError("Hoạt động này không còn ở trạng thái chờ duyệt.")
    linked_rows = _load_linked_raw_rows(db, activity_id)
    _sync_contributor_outcomes(
        linked_rows,
        activity_id=activity_id,
        approved=False,
        reject_reason_vi=cleaned_reason,
    )
    for recipient_id in _collect_contributor_ids(activity, linked_rows):
        _notify_submitter(
            db,
            submitter_id=recipient_id,
            activity_id=activity_id,
            revision_id=revision.id,
            title_vi=f"Hoạt động chưa được duyệt: {activity.title}",
            message_vi=f"Lý do từ chối: {cleaned_reason}",
            link="/submissions",
        )
