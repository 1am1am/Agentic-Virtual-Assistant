"""Integration-style unit tests for Plan 4A moderation flows, visibility, hybrid N=2, reports, and /admin/moderation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.contracts.activity import (
    ActivityDTO,
    ActivitySearchQuery,
    FieldChange,
    RevisionDTO,
    UpsertOutcome,
)
from app.contracts.common import CurrentUser, Page
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DuplicateDecision,
    ExtractionStatus,
    FeedbackKind,
    FetchStatus,
    InputType,
    NotificationType,
    PipelineOutcomeKind,
    RawStatus,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.contracts.events import ActivityPublished
from app.contracts.extraction import (
    EligibilityConstraints,
    ExtractionResult,
    NormalizedActivity,
)
from app.contracts.notifications import NotificationPayload
from app.core import accounts, deps, timeutil
from app.core.errors import AppError, InvalidStateError, NotFoundError, ValidationError
from app.core.templating import templates
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import search as catalog_search
from app.modules.catalog.storage import CATALOG_MODELS
from app.modules.extraction import service as extraction_service
from app.modules.ingestion import pipeline as pipeline_mod
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion import web as ingestion_web
from app.modules.moderation import service as moderation_service
from app.modules.moderation import web as moderation_web
from app.modules.moderation.policy import ModerationPolicy
from app.modules.notifications import service as notifications_service
from app.modules.verification import feedback as feedback_mod
from app.modules.verification import service as verification_service
from tests.unit.verification.test_web_and_templates import CombinedFakeSession

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


class ModerationFakeSession(CombinedFakeSession):
    """Fake session that also evaluates ``submitted_by`` and ``id IN (...)`` on ``raw_announcements``."""

    def scalars(self, stmt: Any) -> Any:
        sql_str = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        if "FROM raw_announcements" in sql_str:
            rows = list(self.raws)
            for k, v in params.items():
                if "submitted_by" in k and isinstance(v, UUID):
                    rows = [r for r in rows if r.submitted_by == v]
                elif "id" in k and isinstance(v, UUID):
                    rows = [r for r in rows if r.id == v]
                elif "id" in k and isinstance(v, (list, tuple, set)):
                    allowed = set(v)
                    rows = [r for r in rows if r.id in allowed]
                elif "content_hash" in k:
                    rows = [r for r in rows if r.content_hash == v]
                elif "status" in k:
                    rows = [r for r in rows if r.status == v]
                elif "extraction_prompt_version" in k:
                    rows = [r for r in rows if r.extraction_prompt_version == v]
            from tests.unit.ingestion.test_pipeline_and_service import FakeScalarResult

            return FakeScalarResult(rows)
        return super().scalars(stmt)


class InMemoryModerationCatalog:
    """In-memory M6 adapter supporting Plan 4A moderation, source links, revisions, and visibility."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.activities: dict[UUID, ActivityDTO] = {}
        self.source_raw_ids: dict[UUID, list[UUID]] = {}
        self.revisions: list[tuple[UUID, RevisionDTO]] = []
        self.published_events: list[ActivityPublished] = []
        self.reject_reasons: dict[UUID, RejectReason] = {}

    def _find_same_by_title(self, title: str) -> ActivityDTO | None:
        for act in self.activities.values():
            if (
                act.status in (ActivityStatus.PUBLISHED, ActivityStatus.PENDING_REVIEW)
                and act.title.casefold() == title.casefold()
            ):
                return act
        return None

    def upsert_from_extraction(
        self,
        db: Any,
        raw_id: UUID,
        norm: NormalizedActivity,
        submitter_user_id: UUID | None,
        source_url: str | None,
        *,
        batch_activity_count: int | None = None,
    ) -> UpsertOutcome:
        existing = self._find_same_by_title(norm.title)
        if existing is not None:
            links = self.source_raw_ids.setdefault(existing.id, [])
            if raw_id not in links:
                links.append(raw_id)
            return UpsertOutcome(
                decision=DuplicateDecision.SAME,
                activity_id=existing.id,
                created=False,
                status=existing.status,
                candidate_activity_id=None,
                similarity=None,
                changed_fields=[],
                conflicts=[],
                cancellation_conflict=False,
                needs_user_confirmation=False,
            )

        aid = uuid4()
        dto = ActivityDTO(
            id=aid,
            title=norm.title,
            summary=norm.summary,
            organizer=norm.organizer,
            format=norm.format,
            campus_code=norm.campus_code,
            start_at=norm.start_at,
            start_has_time=norm.start_has_time,
            end_at=norm.end_at,
            registration_deadline=norm.registration_deadline,
            tags=list(norm.tags),
            status=ActivityStatus.PUBLISHED,
            overall_basis=None,
            location_text=norm.location_text,
            online_platform=norm.online_platform,
            sessions=[],
            attendance_requirement=norm.attendance_requirement,
            registration_url=norm.registration_url,
            eligibility=norm.eligibility,
            roles_offered=list(norm.roles_offered),
            required_evidence=norm.required_evidence,
            explicit_drl=list(norm.explicit_drl),
            confidence_level=norm.confidence_level,
            missing_fields=list(norm.missing_fields),
            warnings=list(norm.warnings),
            uncertain_fields=list(norm.uncertain_fields),
            year_inferred=norm.year_inferred,
            field_evidence=dict(norm.field_evidence),
            field_sources={f: ValueSource.AI for f in ActivityField},
            created_by=submitter_user_id,
            confirmed_by=None,
            confirmed_at=None,
            canonical_url=source_url,
            source_urls=[source_url] if source_url else [],
            created_at=self.now,
            updated_at=self.now,
        )
        self.activities[aid] = dto
        self.source_raw_ids[aid] = [raw_id]
        self.published_events.append(
            ActivityPublished(activity_id=aid, actor_user_id=submitter_user_id)
        )
        return UpsertOutcome(
            decision=DuplicateDecision.DIFFERENT,
            activity_id=aid,
            created=True,
            status=ActivityStatus.PUBLISHED,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )

    def get_activity(
        self, _db: Any, activity_id: UUID, *, viewer_user_id: UUID | None
    ) -> ActivityDTO:
        act = self.activities.get(activity_id)
        if act is None:
            raise NotFoundError("Không tìm thấy hoạt động.")
        if act.status in (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED):
            return act
        if (
            act.status in (ActivityStatus.PENDING_CONFIRMATION, ActivityStatus.PENDING_REVIEW)
            and viewer_user_id is not None
            and act.created_by == viewer_user_id
        ):
            return act
        raise NotFoundError("Không tìm thấy hoạt động.")

    def submission_posts(
        self,
        db: Any,
        viewer_id: UUID,
        *,
        linked_ids: set[UUID],
        unlinked_limit: int = 0,
    ) -> list[ActivityDTO]:
        if unlinked_limit:
            return [
                a
                for a in self.activities.values()
                if a.created_by == viewer_id and a.id not in linked_ids
            ][:unlinked_limit]
        return [self.get_activity(db, aid, viewer_user_id=viewer_id) for aid in linked_ids]

    def get_activity_for_admin(self, _db: Any, activity_id: UUID) -> ActivityDTO:
        act = self.activities.get(activity_id)
        if act is None:
            raise NotFoundError("Không tìm thấy hoạt động.")
        return act

    def list_pending_review_activities(self, _db: Any, *, limit: int = 50) -> list[ActivityDTO]:
        rows = [
            act for act in self.activities.values() if act.status == ActivityStatus.PENDING_REVIEW
        ]
        rows.sort(key=lambda a: (a.created_at, a.id))
        return rows[:limit]

    @property
    def admin_catalog(self):
        return self

    def page(
        self,
        _db: Any,
        *,
        statuses,
        title="",
        activity_ids=None,
        page=1,
        page_size=20,
        oldest_first=False,
        nearest_event_first=False,
    ) -> Page[ActivityDTO]:
        rows = [
            act
            for act in self.activities.values()
            if act.status in statuses
            and title.casefold() in act.title.casefold()
            and (activity_ids is None or act.id in activity_ids)
        ]
        if nearest_event_first:
            now = datetime.now(UTC)

            def _nearest_key(act: ActivityDTO) -> tuple[int, float, datetime, UUID]:
                if act.start_at is not None and act.start_at >= now:
                    return (0, act.start_at.timestamp(), act.created_at, act.id)
                if act.start_at is not None:
                    return (1, -act.start_at.timestamp(), act.created_at, act.id)
                return (2, 0.0, act.created_at, act.id)

            rows.sort(key=_nearest_key)
        else:
            rows.sort(key=lambda act: (act.created_at, act.id), reverse=not oldest_first)
        page = min(page, max(1, (len(rows) + page_size - 1) // page_size))
        start = (page - 1) * page_size
        return Page[ActivityDTO](
            items=rows[start : start + page_size],
            total=len(rows),
            page=page,
            page_size=page_size,
        )

    def list_activity_source_raw_ids(
        self, _db: Any, activity_ids: list[UUID]
    ) -> dict[UUID, list[UUID]]:
        return {aid: list(self.source_raw_ids.get(aid, [])) for aid in activity_ids}

    def moderate_activity_status(
        self,
        _db: Any,
        actor_user_id: UUID | None,
        activity_id: UUID,
        target_status: ActivityStatus,
        *,
        reject_reason: RejectReason | None = None,
        note_vi: str | None = None,
        emit_published_event: bool = True,
    ) -> RevisionDTO | None:
        act = self.activities.get(activity_id)
        if act is None:
            raise NotFoundError("Không tìm thấy hoạt động.")
        old_status = act.status
        if old_status == target_status:
            return None
        allowed = (
            (
                old_status == ActivityStatus.PUBLISHED
                and target_status == ActivityStatus.PENDING_REVIEW
            )
            or (
                old_status == ActivityStatus.PENDING_REVIEW
                and target_status == ActivityStatus.PUBLISHED
            )
            or (
                old_status == ActivityStatus.PENDING_REVIEW
                and target_status == ActivityStatus.REJECTED
            )
        )
        if not allowed:
            raise InvalidStateError("Trạng thái hoạt động không hợp lệ.")

        if (
            old_status == ActivityStatus.PUBLISHED
            and target_status == ActivityStatus.PENDING_REVIEW
            and note_vi is None
        ):
            self.activities[activity_id] = act.model_copy(update={"status": target_status})
            self.published_events = [
                ev for ev in self.published_events if ev.activity_id != activity_id
            ]
            return None

        rev = RevisionDTO(
            id=uuid4(),
            changes=[
                FieldChange(
                    field=ActivityField.STATUS, old=old_status.value, new=target_status.value
                )
            ],
            value_source=ValueSource.USER if actor_user_id is not None else ValueSource.AI,
            is_significant=True,
            drl_relevant=False,
            change_summary=note_vi,
            reason=RevisionReason.ADMIN_MODERATION,
            created_at=self.now,
        )
        self.revisions.append((activity_id, rev))
        self.activities[activity_id] = act.model_copy(
            update={
                "status": target_status,
                "confirmed_by": actor_user_id
                if target_status == ActivityStatus.PUBLISHED
                else act.confirmed_by,
                "confirmed_at": self.now
                if target_status == ActivityStatus.PUBLISHED
                else act.confirmed_at,
            }
        )
        if target_status == ActivityStatus.REJECTED:
            self.reject_reasons[activity_id] = reject_reason or RejectReason.ADMIN_REJECTED
        elif target_status == ActivityStatus.PUBLISHED and emit_published_event:
            self.published_events.append(
                ActivityPublished(activity_id=activity_id, actor_user_id=actor_user_id)
            )
        return rev

    def link_source(self, _db: Any, activity_id: UUID, raw_id: UUID, _url: str | None) -> None:
        links = self.source_raw_ids.setdefault(activity_id, [])
        if raw_id not in links:
            links.append(raw_id)


def _sample_norm(title: str = "Hội thảo AI HCMUS 2026") -> NormalizedActivity:
    return NormalizedActivity(
        title=title,
        summary="Chia sẻ nghiên cứu AI cho sinh viên.",
        organizer="Khoa CNTT",
        format=ActivityFormat.OFFLINE,
        location_text="Hội trường I",
        campus_code="NVC",
        online_platform=None,
        start_at=NOW + timedelta(days=5),
        start_has_time=True,
        end_at=NOW + timedelta(days=5, hours=2),
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url="https://hcmus.edu.vn/ai-2026",
        registration_deadline=NOW + timedelta(days=3),
        eligibility=EligibilityConstraints(open_to_all_students=True),
        roles_offered=[],
        required_evidence=None,
        tags=[],
        explicit_drl=[],
        is_past_event=False,
        is_cancellation_notice=False,
        year_inferred=False,
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        needs_user_confirmation=False,
        field_evidence={},
    )


def _add_raw(
    db: CombinedFakeSession,
    *,
    user_id: UUID,
    text: str,
    input_type: InputType = InputType.TEXT,
    url: str | None = None,
) -> RawAnnouncement:
    row = RawAnnouncement(
        id=uuid4(),
        input_type=input_type.value,
        submitted_by=user_id,
        url=url,
        raw_text=text,
        content_hash=str(uuid4()),
        reference_date=NOW.date(),
        extraction_prompt_version=None,
        fetch_status=(
            FetchStatus.OK.value
            if input_type == InputType.URL
            else FetchStatus.NOT_APPLICABLE.value
        ),
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
        created_at=NOW,
    )
    db.add(row)
    return row


def _setup_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    policy: ModerationPolicy,
    user_meta: dict[UUID, accounts.UserAccountInfo],
) -> tuple[CombinedFakeSession, InMemoryModerationCatalog, list[dict[str, Any]]]:
    db = ModerationFakeSession()
    catalog = InMemoryModerationCatalog(NOW)
    notifs: list[dict[str, Any]] = []

    monkeypatch.setattr(timeutil, "now", lambda: NOW)
    monkeypatch.setattr(pipeline_mod, "_catalog_service", catalog)
    monkeypatch.setattr(moderation_service, "_catalog_service", catalog)
    monkeypatch.setattr(feedback_mod, "_catalog_service", catalog)
    monkeypatch.setattr(ingestion_web, "_catalog_service", catalog)
    monkeypatch.setattr(ingestion_web.ingestion_service, "_catalog_service", catalog)
    monkeypatch.setattr(moderation_service, "load_moderation_policy", lambda path=None: policy)
    monkeypatch.setattr(
        accounts,
        "get_users_moderation_info",
        lambda _db, uids: {uid: user_meta[uid] for uid in uids if uid in user_meta},
    )

    def _capture_notify(
        _db: Any,
        user_id: UUID,
        notif_type: NotificationType,
        activity_id: UUID | None,
        title_vi: str,
        message_vi: str,
        *,
        payload: NotificationPayload,
        due_at: datetime | None = None,
    ) -> None:
        notifs.append(
            {
                "user_id": user_id,
                "type": notif_type,
                "activity_id": activity_id,
                "title_vi": title_vi,
                "message_vi": message_vi,
                "payload": payload,
            }
        )

    monkeypatch.setattr(notifications_service, "notify", _capture_notify)
    monkeypatch.setattr(moderation_service._notifications_service, "notify", _capture_notify)
    return db, catalog, notifs


def _run_extract_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    db: CombinedFakeSession,
    raw: RawAnnouncement,
    norm: NormalizedActivity,
) -> None:
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, dto: ExtractionResult(
            raw_announcement_id=dto.id,
            extraction_run_id=None,
            prompt_version="extraction/v3",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason=None,
            activities=[norm],
        ),
    )
    pipeline_mod.process_raw_announcement_in_session(db, raw.id)


def test_changing_mode_changes_submission_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    user_a = uuid4()
    meta = {
        user_a: accounts.UserAccountInfo(
            user_id=user_a, email="sv_a@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        )
    }

    # Mode = open -> immediately PUBLISHED
    db_open, cat_open, _ = _setup_env(
        monkeypatch, policy=ModerationPolicy(mode="open"), user_meta=meta
    )
    raw1 = _add_raw(db_open, user_id=user_a, text="Thông báo hội thảo AI 2026 tại Hội trường I")
    _run_extract_pipeline(monkeypatch, db_open, raw1, _sample_norm())
    act_open = next(iter(cat_open.activities.values()))
    assert act_open.status == ActivityStatus.PUBLISHED
    assert raw1.outcome[0]["kind"] == PipelineOutcomeKind.CREATED_PUBLISHED.value
    assert len(cat_open.published_events) == 1

    # Mode = admin_review -> held in PENDING_REVIEW, no ActivityPublished emitted
    db_rev, cat_rev, _ = _setup_env(
        monkeypatch, policy=ModerationPolicy(mode="admin_review"), user_meta=meta
    )
    raw2 = _add_raw(db_rev, user_id=user_a, text="Thông báo hội thảo AI 2026 tại Hội trường I")
    _run_extract_pipeline(monkeypatch, db_rev, raw2, _sample_norm())
    act_rev = next(iter(cat_rev.activities.values()))
    assert act_rev.status == ActivityStatus.PENDING_REVIEW
    assert raw2.outcome[0]["kind"] == PipelineOutcomeKind.PENDING_REVIEW.value
    assert cat_rev.published_events == []


def test_hybrid_n2_two_distinct_users_auto_publish_while_same_user_or_new_account_stays_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, user_b, user_new = uuid4(), uuid4(), uuid4()
    meta = {
        user_a: accounts.UserAccountInfo(
            user_id=user_a, email="a@hcmus.edu.vn", created_at=NOW - timedelta(hours=72)
        ),
        user_b: accounts.UserAccountInfo(
            user_id=user_b, email="b@hcmus.edu.vn", created_at=NOW - timedelta(hours=48)
        ),
        user_new: accounts.UserAccountInfo(
            user_id=user_new, email="new@hcmus.edu.vn", created_at=NOW - timedelta(hours=2)
        ),
    }
    policy = ModerationPolicy(
        mode="hybrid",
        auto_approve_min_independent_sources=2,
        min_account_age_hours=24,
    )
    db, catalog, _ = _setup_env(monkeypatch, policy=policy, user_meta=meta)

    # 1. User A submits -> 1 independent source -> stays PENDING_REVIEW
    raw_a1 = _add_raw(db, user_id=user_a, text="Hội thảo AI 2026 bản 1")
    _run_extract_pipeline(monkeypatch, db, raw_a1, _sample_norm())
    activity_id = next(iter(catalog.activities))
    assert catalog.activities[activity_id].status == ActivityStatus.PENDING_REVIEW

    # 2. User A submits AGAIN -> still 1 independent source -> stays PENDING_REVIEW
    raw_a2 = _add_raw(db, user_id=user_a, text="Hội thảo AI 2026 bản 2 cùng người gửi")
    _run_extract_pipeline(monkeypatch, db, raw_a2, _sample_norm())
    assert catalog.activities[activity_id].status == ActivityStatus.PENDING_REVIEW

    # 3. Brand-new account (< 24h) submits -> still only 1 eligible source -> stays PENDING_REVIEW
    #    AND outcome does NOT leak activity_id of User A's pending post!
    raw_new = _add_raw(db, user_id=user_new, text="Hội thảo AI 2026 từ tài khoản mới")
    _run_extract_pipeline(monkeypatch, db, raw_new, _sample_norm())
    assert catalog.activities[activity_id].status == ActivityStatus.PENDING_REVIEW
    assert raw_new.outcome[0]["kind"] == PipelineOutcomeKind.PENDING_REVIEW.value
    assert raw_new.outcome[0]["activity_id"] is None

    # 4. User B (distinct, >= 24h) submits same event -> 2 independent sources -> auto PUBLISHED!
    raw_b = _add_raw(db, user_id=user_b, text="Hội thảo AI 2026 từ sinh viên B")
    _run_extract_pipeline(monkeypatch, db, raw_b, _sample_norm())
    assert catalog.activities[activity_id].status == ActivityStatus.PUBLISHED
    assert len(catalog.published_events) == 1
    assert catalog.published_events[0].activity_id == activity_id


def test_admin_approve_and_reject_write_revision_and_notify_submitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitter, admin = uuid4(), uuid4()
    meta = {
        submitter: accounts.UserAccountInfo(
            user_id=submitter, email="sv@hcmus.edu.vn", created_at=NOW - timedelta(days=10)
        )
    }
    policy = ModerationPolicy(mode="admin_review")
    db, catalog, notifs = _setup_env(monkeypatch, policy=policy, user_meta=meta)

    raw1 = _add_raw(db, user_id=submitter, text="Bài 1 chờ duyệt")
    _run_extract_pipeline(monkeypatch, db, raw1, _sample_norm("Hội thảo Đã Duyệt"))
    act1_id = next(iter(catalog.activities))

    raw2 = _add_raw(db, user_id=submitter, text="Bài 2 chờ duyệt")
    _run_extract_pipeline(monkeypatch, db, raw2, _sample_norm("Hội thảo Bị Từ Chối"))
    act2_id = next(aid for aid in catalog.activities if aid != act1_id)

    # Approve act1
    approved = moderation_service.approve_activity(
        db, admin, act1_id, note_vi="Đã xác minh từ phòng CTSV."
    )
    assert approved.status == ActivityStatus.PUBLISHED
    assert any(
        aid == act1_id and rev.reason == RevisionReason.ADMIN_MODERATION
        for aid, rev in catalog.revisions
    )
    assert any(ev.activity_id == act1_id for ev in catalog.published_events)
    assert len(notifs) == 1
    assert notifs[0]["user_id"] == submitter
    assert notifs[0]["type"] == NotificationType.MODERATION_DECISION
    assert "đã được duyệt" in notifs[0]["title_vi"].lower()

    # Reject act2 without reason -> ValidationError
    with pytest.raises(ValidationError):
        moderation_service.reject_activity(db, admin, act2_id, reason_vi="   ")

    # Reject act2 with reason -> REJECTED + ADMIN_REJECTED + revision + notification
    moderation_service.reject_activity(
        db, admin, act2_id, reason_vi="Thông báo không đủ căn cứ xác thực."
    )
    assert catalog.activities[act2_id].status == ActivityStatus.REJECTED
    assert catalog.reject_reasons[act2_id] == RejectReason.ADMIN_REJECTED
    reject_revs = [rev for aid, rev in catalog.revisions if aid == act2_id]
    assert len(reject_revs) == 1
    assert reject_revs[0].reason == RevisionReason.ADMIN_MODERATION
    assert "không đủ căn cứ xác thực" in (reject_revs[0].change_summary or "")
    assert len(notifs) == 2
    assert notifs[1]["user_id"] == submitter
    assert notifs[1]["type"] == NotificationType.MODERATION_DECISION
    assert "không đủ căn cứ xác thực" in notifs[1]["message_vi"]


def test_report_escalation_hides_published_activity_back_to_pending_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitter, admin, rep1, rep2 = uuid4(), uuid4(), uuid4(), uuid4()
    meta = {
        submitter: accounts.UserAccountInfo(
            user_id=submitter, email="sv@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        )
    }
    policy = ModerationPolicy(mode="admin_review", escalate_after_reports=2)
    db, catalog, _ = _setup_env(monkeypatch, policy=policy, user_meta=meta)

    raw = _add_raw(db, user_id=submitter, text="Hội thảo có thông tin cần kiểm tra")
    _run_extract_pipeline(monkeypatch, db, raw, _sample_norm("Hội thảo Báo Sai"))
    act_id = next(iter(catalog.activities))
    assert catalog.activities[act_id].status == ActivityStatus.PENDING_REVIEW
    moderation_service.approve_activity(db, admin, act_id)
    assert catalog.activities[act_id].status == ActivityStatus.PUBLISHED

    # 1st report -> stays PUBLISHED
    verification_service.submit_feedback(
        db,
        rep1,
        act_id,
        FeedbackKind.WRONG,
        field=ActivityField.LOCATION,
        suggested_value="Phòng I.23",
    )
    assert catalog.activities[act_id].status == ActivityStatus.PUBLISHED

    # 2nd distinct reporter -> escalated back to PENDING_REVIEW (hidden from non-submitters!)
    verification_service.submit_feedback(
        db,
        rep2,
        act_id,
        FeedbackKind.WRONG,
        field=ActivityField.LOCATION,
        suggested_value="Phòng I.23",
    )
    assert catalog.activities[act_id].status == ActivityStatus.PENDING_REVIEW
    with pytest.raises(NotFoundError):
        catalog.get_activity(db, act_id, viewer_user_id=rep2)
    # Submitter still sees their own escalated activity
    assert (
        catalog.get_activity(db, act_id, viewer_user_id=submitter).status
        == ActivityStatus.PENDING_REVIEW
    )


def test_duplicate_submission_of_published_activity_stays_published_in_admin_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitter, other, admin = uuid4(), uuid4(), uuid4()
    meta = {
        submitter: accounts.UserAccountInfo(
            user_id=submitter, email="sv1@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        ),
        other: accounts.UserAccountInfo(
            user_id=other, email="sv2@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        ),
    }
    policy = ModerationPolicy(mode="admin_review")
    db, catalog, _ = _setup_env(monkeypatch, policy=policy, user_meta=meta)

    raw1 = _add_raw(db, user_id=submitter, text="Hội thảo AI 2026 đợt 1")
    _run_extract_pipeline(monkeypatch, db, raw1, _sample_norm("Hội thảo AI 2026"))
    act_id = next(iter(catalog.activities))
    assert catalog.activities[act_id].status == ActivityStatus.PENDING_REVIEW

    moderation_service.approve_activity(db, admin, act_id)
    assert catalog.activities[act_id].status == ActivityStatus.PUBLISHED

    # Another student submits the same activity -> matches existing PUBLISHED row, MUST stay PUBLISHED!
    raw2 = _add_raw(db, user_id=other, text="Gửi lại thông báo Hội thảo AI 2026")
    _run_extract_pipeline(monkeypatch, db, raw2, _sample_norm("Hội thảo AI 2026"))
    assert catalog.activities[act_id].status == ActivityStatus.PUBLISHED
    assert raw2.outcome is not None
    assert raw2.outcome[0]["kind"] == PipelineOutcomeKind.MERGED.value
    assert raw2.outcome[0]["activity_id"] == str(act_id)


def test_pending_review_is_invisible_to_non_submitter_in_sql_queries_and_detail() -> None:
    owner, other = uuid4(), uuid4()

    # 1. Read visibility SQL: allows PENDING_REVIEW only with created_by == viewer_id
    vis_other = str(
        catalog_search._activity_read_visibility_clause(CATALOG_MODELS, other).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "pending_review" in vis_other
    assert str(other) in vis_other

    vis_anon = str(
        catalog_search._activity_read_visibility_clause(CATALOG_MODELS, None).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "pending_review" not in vis_anon

    # 2. Catalog search predicates NEVER include pending_review (even with include_cancelled=True)
    for include_cancelled in (False, True):
        preds = catalog_search._build_activity_search_predicates(
            CATALOG_MODELS,
            query=ActivitySearchQuery(include_cancelled=include_cancelled),
            now=NOW,
            use_drl_filter_view=False,
        )
        compiled = " AND ".join(
            str(p.compile(compile_kwargs={"literal_binds": True})) for p in preds
        )
        assert "pending_review" not in compiled

    # 3. Recommendable activities (used by M7 recommendations & calendar) strictly require published
    rec_sql = str(
        catalog_search._select_recommendable_activities(CATALOG_MODELS, NOW).compile(
            compile_kwargs={"literal_binds": True}
        )
    )
    assert "pending_review" not in rec_sql
    assert "'published'" in rec_sql

    # 4. Bulk get_activities (used by tracker/calendar) strictly requires published/cancelled
    bulk_sql = str(
        catalog_search._select_activities_by_ids(CATALOG_MODELS, [owner]).compile(
            compile_kwargs={"literal_binds": True}
        )
    )
    assert "pending_review" not in bulk_sql


def _build_moderation_web_app(
    db: CombinedFakeSession,
    *,
    role: str | None,
    user_id: UUID,
) -> FastAPI:
    app = FastAPI()

    @app.exception_handler(AppError)
    def _app_error_handler(_request: Any, exc: AppError) -> Any:
        from fastapi.responses import PlainTextResponse

        return PlainTextResponse(exc.message_vi, status_code=exc.status)

    app.include_router(moderation_web.router)
    app.include_router(ingestion_web.router)
    app.dependency_overrides[deps.get_db] = lambda: db
    app.dependency_overrides[ingestion_web.get_db_dep] = lambda: db
    if role is not None:
        current = CurrentUser(id=user_id, email=f"{role}@hcmus.edu.vn", display_name=role)
        app.dependency_overrides[deps.require_user] = lambda: current
        app.dependency_overrides[ingestion_web.require_user_dep] = lambda: current
        app.dependency_overrides[deps.require_admin] = lambda: (
            current
            if role == "admin"
            else (_ for _ in ()).throw(
                AppError("forbidden", "Bạn không có quyền truy cập khu vực quản trị.", status=403)
            )
        )
    return app


def test_admin_moderation_routes_rbac_filtering_and_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitter, other_user, admin_id = uuid4(), uuid4(), uuid4()
    meta = {
        submitter: accounts.UserAccountInfo(
            user_id=submitter, email="submitter@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        )
    }
    policy = ModerationPolicy(mode="admin_review")
    db, catalog, notifs = _setup_env(monkeypatch, policy=policy, user_meta=meta)
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)

    raw_text = _add_raw(
        db, user_id=submitter, text="Nội dung bài text gốc", input_type=InputType.TEXT
    )
    _run_extract_pipeline(monkeypatch, db, raw_text, _sample_norm("Hoạt động nguồn văn bản"))
    act_text_id = next(iter(catalog.activities))

    raw_fb = _add_raw(
        db,
        user_id=submitter,
        text="Nội dung bài Facebook gốc",
        input_type=InputType.URL,
        url="https://www.facebook.com/doantruong/posts/999",
    )
    _run_extract_pipeline(monkeypatch, db, raw_fb, _sample_norm("Hoạt động nguồn Facebook"))
    act_fb_id = next(aid for aid in catalog.activities if aid != act_text_id)

    # Regular user gets 403 on all /admin/moderation routes
    user_client = TestClient(_build_moderation_web_app(db, role="user", user_id=other_user))
    assert user_client.get("/admin/moderation").status_code == 403
    assert user_client.post(f"/admin/moderation/{act_text_id}/approve").status_code == 403
    assert (
        user_client.post(
            f"/admin/moderation/{act_text_id}/reject", data={"reason_vi": "test"}
        ).status_code
        == 403
    )

    # Regular non-submitter visiting /submissions never sees submitter's pending items
    other_sub_resp = user_client.get("/submissions")
    assert other_sub_resp.status_code == 200
    assert "Hoạt động nguồn văn bản" not in other_sub_resp.text
    assert "Bạn chưa gửi thông báo nào." in other_sub_resp.text

    # Submitter visiting /submissions DOES see their own pending items with "Chờ duyệt"
    owner_client = TestClient(_build_moderation_web_app(db, role="user", user_id=submitter))
    owner_sub_resp = owner_client.get("/submissions")
    assert owner_sub_resp.status_code == 200
    assert "Hoạt động nguồn văn bản" in owner_sub_resp.text
    assert "Chờ duyệt" in owner_sub_resp.text

    # Admin accesses queue, sees raw text & extracted fields, and filters by source=facebook
    admin_client = TestClient(
        _build_moderation_web_app(db, role="admin", user_id=admin_id),
        follow_redirects=False,
    )
    queue_all = admin_client.get("/admin/moderation")
    assert queue_all.status_code == 200
    assert "Hoạt động nguồn văn bản" in queue_all.text
    assert "Hoạt động nguồn Facebook" in queue_all.text
    assert "Nội dung bài text gốc" in queue_all.text

    queue_fb = admin_client.get("/admin/moderation?source=facebook")
    assert queue_fb.status_code == 200
    assert "Hoạt động nguồn Facebook" in queue_fb.text
    assert "Hoạt động nguồn văn bản" not in queue_fb.text

    # Admin approves text activity
    resp_approve = admin_client.post(
        f"/admin/moderation/{act_text_id}/approve",
        data={"note_vi": "Hợp lệ", "source": "all"},
    )
    assert resp_approve.status_code == 303
    assert resp_approve.headers["location"] == "/admin/moderation?done=approved"
    assert catalog.activities[act_text_id].status == ActivityStatus.PUBLISHED

    # Admin rejects Facebook activity without reason -> 422
    resp_bad_reject = admin_client.post(
        f"/admin/moderation/{act_fb_id}/reject",
        data={"reason_vi": "", "source": "facebook"},
    )
    assert resp_bad_reject.status_code == 422

    # Admin rejects Facebook activity with reason -> 303 + REJECTED + notification
    resp_reject = admin_client.post(
        f"/admin/moderation/{act_fb_id}/reject",
        data={"reason_vi": "Bài đăng trùng lặp sự kiện cũ", "source": "facebook"},
    )
    assert resp_reject.status_code == 303
    assert "done=rejected" in resp_reject.headers["location"]
    assert catalog.activities[act_fb_id].status == ActivityStatus.REJECTED
    assert catalog.reject_reasons[act_fb_id] == RejectReason.ADMIN_REJECTED
    assert len(notifs) == 2


def test_admin_reject_preset_reasons_and_custom_other_min_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitter, admin_id = uuid4(), uuid4()
    meta = {
        submitter: accounts.UserAccountInfo(
            user_id=submitter, email="sv@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        ),
    }
    policy = ModerationPolicy(mode="admin_review")
    db, catalog, notifs = _setup_env(monkeypatch, policy=policy, user_meta=meta)

    raw1 = _add_raw(db, user_id=submitter, text="Bài 1 thiếu thông tin")
    _run_extract_pipeline(monkeypatch, db, raw1, _sample_norm("Hoạt động mẫu 1"))
    act1_id = next(iter(catalog.activities))

    raw2 = _add_raw(db, user_id=submitter, text="Bài 2 trùng sự kiện")
    _run_extract_pipeline(monkeypatch, db, raw2, _sample_norm("Hoạt động mẫu 2"))
    act2_id = next(aid for aid in catalog.activities if aid != act1_id)

    admin_client = TestClient(
        _build_moderation_web_app(db, role="admin", user_id=admin_id),
        follow_redirects=False,
    )

    # Queue renders preset dropdown options
    queue_page = admin_client.get("/admin/moderation")
    assert queue_page.status_code == 200
    assert 'name="reason_preset"' in queue_page.text
    assert "Thiếu thông tin quan trọng" in queue_page.text

    # Invalid preset -> 422
    bad_preset = admin_client.post(
        f"/admin/moderation/{act1_id}/reject",
        data={"reason_preset": "bogus_code", "reason_vi": ""},
    )
    assert bad_preset.status_code == 422

    # 'other' with junk / < 10 chars -> 422
    short_other = admin_client.post(
        f"/admin/moderation/{act1_id}/reject",
        data={"reason_preset": "other", "reason_vi": "abc"},
    )
    assert short_other.status_code == 422
    assert catalog.activities[act1_id].status == ActivityStatus.PENDING_REVIEW

    # 1-click preset with empty note -> 303 and uses preset Vietnamese sentence
    ok_preset = admin_client.post(
        f"/admin/moderation/{act1_id}/reject",
        data={"reason_preset": "missing_info", "reason_vi": ""},
    )
    assert ok_preset.status_code == 303
    assert catalog.activities[act1_id].status == ActivityStatus.REJECTED
    assert "Thiếu thông tin quan trọng" in notifs[-1]["message_vi"]

    # Preset + optional extra detail -> 303 and combines both
    ok_combo = admin_client.post(
        f"/admin/moderation/{act2_id}/reject",
        data={"reason_preset": "duplicate", "reason_vi": "Đã có bài đăng ngày 02/12."},
    )
    assert ok_combo.status_code == 303
    assert catalog.activities[act2_id].status == ActivityStatus.REJECTED
    assert "Trùng với hoạt động đã có" in notifs[-1]["message_vi"]
    assert "Đã có bài đăng ngày 02/12." in notifs[-1]["message_vi"]


def test_reused_previous_fails_closed_when_activity_status_lookup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug #28: if reading target activity status raises during reused_previous, hide activity_id."""
    user_a, user_b = uuid4(), uuid4()
    meta = {
        user_a: accounts.UserAccountInfo(
            user_id=user_a, email="a@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        ),
        user_b: accounts.UserAccountInfo(
            user_id=user_b, email="b@hcmus.edu.vn", created_at=NOW - timedelta(days=5)
        ),
    }
    policy = ModerationPolicy(mode="admin_review")
    db, catalog, _ = _setup_env(monkeypatch, policy=policy, user_meta=meta)
    monkeypatch.setattr(ingestion_service, "_catalog_service", catalog)
    monkeypatch.setattr(extraction_service, "current_prompt_version", lambda: "extraction/v3")

    text = (
        "Thông báo Hội thảo AI HCMUS 2026 tổ chức ngày 10/12 tại Hội trường I dành cho sinh viên."
    )
    normalized_text, content_hash = ingestion_service.normalize_and_validate_text(text)
    raw_a = _add_raw(db, user_id=user_a, text=normalized_text)
    raw_a.content_hash = content_hash
    _run_extract_pipeline(monkeypatch, db, raw_a, _sample_norm("Hội thảo AI 2026"))
    act_id = next(iter(catalog.activities))
    assert catalog.activities[act_id].status == ActivityStatus.PENDING_REVIEW

    def _boom(_db: Any, _aid: UUID) -> ActivityDTO:
        raise RuntimeError("simulated status lookup failure")

    monkeypatch.setattr(catalog, "get_activity_for_admin", _boom)

    sub_b = ingestion_service.submit_text(db, user_b, text)
    assert len(sub_b.outcomes) == 1
    assert sub_b.outcomes[0].kind == PipelineOutcomeKind.PENDING_REVIEW
    assert sub_b.outcomes[0].activity_id is None
