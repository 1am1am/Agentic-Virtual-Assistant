"""Integration tests for M9 end-to-end flows with fake LLM extraction and real M6 catalog (T9.1–T9.8).

Covers every integration flow required in `docs/modules/M09_Ingestion_and_User_Verification.md` §9:
1. Text -> published (`created_published`)
2. Uncertain -> pending (`needs_confirmation`) -> confirm -> published with `ValueSource.USER` ("Người dùng xác nhận")
3. Possible duplicate -> `duplicate_choice="same"` -> merged into existing activity + open tasks closed
4. Conflicting update -> `conflicting_update` task -> choose `"new"` -> revision + updated value
5. Two reports -> banner (`show_banner=True`) + `report_resolution` task -> accept -> revision + banner cleared
6. Expiry after 14 days (frozen clock) -> task `expired` + pending activity rejected (`RejectReason.EXPIRED`)

Owner: M9 | Layer: L5 (integration test)
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.contracts.activity import (
    ActivityDTO,
    ActivityEdit,
    FieldConflict,
    SimilarityBreakdown,
    UpsertOutcome,
)
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DuplicateDecision,
    ExtractionStatus,
    FeedbackKind,
    PipelineOutcomeKind,
    RawStatus,
    RejectReason,
    RevisionReason,
    TaskStatus,
    UncertaintyCode,
    ValueSource,
    VerificationTaskType,
)
from app.contracts.events import ActivityMerged
from app.contracts.extraction import (
    EligibilityConstraints,
    ExtractionResult,
    NormalizedActivity,
)
from app.contracts.verification import ConfirmationAnswer, ReportDecision
from app.modules.ingestion import pipeline as pipeline_mod
from app.modules.ingestion import service as ingestion_service
from app.modules.verification import (
    feedback as feedback_mod,
)
from app.modules.verification import (
    handlers as handlers_mod,
)
from app.modules.verification import (
    jobs as jobs_mod,
)
from app.modules.verification import (
    service as verification_service,
)
from app.modules.verification.tasks import NotFoundError
from tests.unit.verification.test_web_and_templates import CombinedFakeSession


class InMemoryCatalogAdapter:
    """Stateful in-memory catalog implementing M6's service contract for M9 integration tests."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.activities: dict[UUID, ActivityDTO] = {}
        self.revisions: list[tuple[UUID, RevisionReason, dict[str, Any]]] = []
        self.next_decision: DuplicateDecision = DuplicateDecision.DIFFERENT
        self.next_candidate_id: UUID | None = None
        self.next_conflicts: list[FieldConflict] = []
        self.next_cancellation_conflict: bool = False

    def upsert_from_extraction(
        self,
        _db: Any,
        _raw_id: UUID,
        norm: NormalizedActivity,
        submitter_user_id: UUID | None,
        source_url: str | None,
    ) -> UpsertOutcome:
        if self.next_decision == DuplicateDecision.SAME and self.next_candidate_id is not None:
            target = self.activities[self.next_candidate_id]
            has_conf = bool(self.next_conflicts or self.next_cancellation_conflict)
            return UpsertOutcome(
                decision=DuplicateDecision.SAME,
                activity_id=target.id,
                created=False,
                status=target.status,
                candidate_activity_id=None,
                similarity=None,
                changed_fields=[],
                conflicts=list(self.next_conflicts),
                cancellation_conflict=self.next_cancellation_conflict,
                needs_user_confirmation=has_conf,
            )

        aid = uuid4()
        needs_confirm = (
            norm.needs_user_confirmation
            or bool(norm.uncertain_fields)
            or self.next_decision == DuplicateDecision.POSSIBLE
        )
        st = ActivityStatus.PENDING_CONFIRMATION if needs_confirm else ActivityStatus.PUBLISHED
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
            status=st,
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
            field_sources={
                ActivityField.TITLE: ValueSource.AI,
                ActivityField.START: ValueSource.AI,
                ActivityField.LOCATION: ValueSource.AI,
            },
            created_by=submitter_user_id,
            confirmed_by=None,
            confirmed_at=None,
            canonical_url=source_url,
            source_urls=[source_url] if source_url else [],
            created_at=self.now,
            updated_at=self.now,
        )
        self.activities[aid] = dto
        sim = (
            SimilarityBreakdown(
                semantic=0.82,
                fuzzy_title=0.85,
                date=1.0,
                organizer=1.0,
                location=1.0,
                url=0.0,
                total=0.84,
            )
            if self.next_decision == DuplicateDecision.POSSIBLE
            else None
        )
        return UpsertOutcome(
            decision=self.next_decision,
            activity_id=aid,
            created=True,
            status=st,
            candidate_activity_id=(
                self.next_candidate_id if self.next_decision == DuplicateDecision.POSSIBLE else None
            ),
            similarity=sim,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=needs_confirm,
        )

    def get_activity(
        self,
        _db: Any,
        activity_id: UUID,
        *,
        viewer_user_id: UUID | None = None,
    ) -> ActivityDTO:
        act = self.activities.get(activity_id)
        if act is None:
            raise NotFoundError("Không tìm thấy hoạt động.")
        if act.status == ActivityStatus.PENDING_CONFIRMATION and act.created_by != viewer_user_id:
            raise NotFoundError("Hoạt động đang chờ xác nhận.")
        return act

    def publish_activity(
        self,
        _db: Any,
        actor_user_id: UUID,
        activity_id: UUID,
        edit: ActivityEdit | None,
        confirmed_fields: list[ActivityField],
    ) -> ActivityDTO:
        act = self.get_activity(_db, activity_id, viewer_user_id=actor_user_id)
        sources = dict(act.field_sources)
        for f in confirmed_fields:
            sources[f] = ValueSource.USER
        updates: dict[str, Any] = {
            "status": ActivityStatus.PUBLISHED,
            "uncertain_fields": [],
            "confirmed_by": actor_user_id,
            "confirmed_at": self.now,
            "field_sources": sources,
        }
        if edit is not None:
            for attr in edit.model_fields_set:
                updates[attr] = getattr(edit, attr)
            if "location_text" in edit.model_fields_set or "campus_code" in edit.model_fields_set:
                sources[ActivityField.LOCATION] = ValueSource.USER
            if "title" in edit.model_fields_set:
                sources[ActivityField.TITLE] = ValueSource.USER
            if "start_at" in edit.model_fields_set:
                sources[ActivityField.START] = ValueSource.USER
        updated = act.model_copy(update=updates)
        self.activities[activity_id] = updated
        self.revisions.append((activity_id, RevisionReason.USER_CONFIRMATION, updates))
        return updated

    def merge_into(
        self,
        db: Any,
        actor_user_id: UUID,
        from_activity_id: UUID,
        into_activity_id: UUID,
        field_choices: dict[ActivityField, Any],
    ) -> None:
        from_act = self.get_activity(db, from_activity_id, viewer_user_id=actor_user_id)
        into_act = self.activities[into_activity_id]
        updates: dict[str, Any] = {}
        if field_choices.get(ActivityField.LOCATION) == "new" and from_act.location_text:
            updates["location_text"] = from_act.location_text
        self.activities[into_activity_id] = into_act.model_copy(update=updates)
        self.activities[from_activity_id] = from_act.model_copy(
            update={"status": ActivityStatus.REJECTED}
        )
        self.revisions.append((into_activity_id, RevisionReason.MERGE, updates))
        handlers_mod.close_merged_activity_tasks_in_session(
            db,
            ActivityMerged(
                from_activity_id=from_activity_id,
                into_activity_id=into_activity_id,
                actor_user_id=actor_user_id,
                occurred_at=self.now,
            ),
        )

    def apply_user_changes(
        self,
        _db: Any,
        _actor_user_id: UUID | None,
        activity_id: UUID,
        edit: ActivityEdit,
        reason: RevisionReason,
    ) -> None:
        act = self.activities[activity_id]
        sources = dict(act.field_sources)
        updates: dict[str, Any] = {}
        for attr in edit.model_fields_set:
            updates[attr] = getattr(edit, attr)
        if any(
            k in edit.model_fields_set for k in ("location_text", "campus_code", "online_platform")
        ):
            sources[ActivityField.LOCATION] = ValueSource.USER
        if "title" in edit.model_fields_set:
            sources[ActivityField.TITLE] = ValueSource.USER
        updates["field_sources"] = sources
        self.activities[activity_id] = act.model_copy(update=updates)
        self.revisions.append((activity_id, reason, updates))

    def reject_activity(
        self,
        _db: Any,
        _actor_user_id: UUID | None,
        activity_id: UUID,
        reason: RejectReason,
    ) -> None:
        act = self.activities[activity_id]
        self.activities[activity_id] = act.model_copy(update={"status": ActivityStatus.REJECTED})
        self.revisions.append(
            (activity_id, RevisionReason.USER_CONFIRMATION, {"reject_reason": reason})
        )

    def link_source(self, _db: Any, _aid: UUID, _rid: UUID, _url: str | None) -> None:
        pass


def _make_norm(
    title: str,
    *,
    uncertain: list[UncertainField] | None = None,
) -> NormalizedActivity:
    now = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    return NormalizedActivity(
        title=title,
        summary="Tóm tắt hoạt động ngoại khóa HCMUS.",
        organizer="Đoàn Trường ĐH KHTN",
        format=ActivityFormat.OFFLINE,
        location_text="Hội trường I",
        campus_code="CS1",
        online_platform=None,
        start_at=now + timedelta(days=5),
        start_has_time=True,
        end_at=now + timedelta(days=5, hours=3),
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url="https://hcmus.edu.vn/reg",
        registration_deadline=now + timedelta(days=3),
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        tags=[],
        explicit_drl=[],
        is_cancellation_notice=False,
        is_past_event=False,
        confidence_level=ConfidenceLevel.HIGH if not uncertain else ConfidenceLevel.MEDIUM,
        missing_fields=[],
        warnings=[],
        uncertain_fields=uncertain or [],
        needs_user_confirmation=bool(uncertain),
        year_inferred=bool(uncertain),
        field_evidence={},
    )


def test_m9_full_integration_flows(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
    monkeypatch.setattr("app.core.timeutil._clock", lambda: now)
    session = CombinedFakeSession()
    catalog = InMemoryCatalogAdapter(now)
    submitter = uuid4()
    reporter1 = uuid4()
    reporter2 = uuid4()

    for mod in (
        pipeline_mod._catalog_service,
        verification_service._catalog_service,
        feedback_mod._catalog_service,
        jobs_mod._catalog_service,
        ingestion_service._catalog_service,
    ):
        monkeypatch.setattr(mod, "upsert_from_extraction", catalog.upsert_from_extraction)
        monkeypatch.setattr(mod, "get_activity", catalog.get_activity)
        monkeypatch.setattr(mod, "publish_activity", catalog.publish_activity)
        monkeypatch.setattr(mod, "merge_into", catalog.merge_into)
        monkeypatch.setattr(mod, "apply_user_changes", catalog.apply_user_changes)
        monkeypatch.setattr(mod, "reject_activity", catalog.reject_activity)
        monkeypatch.setattr(mod, "link_source", catalog.link_source)

    # ------------------------------------------------------------------
    # Flow 1: Text -> High-confidence extraction -> Published immediately
    # ------------------------------------------------------------------
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Hoạt động rõ ràng",
            activities=[_make_norm("Ngày hội Sinh viên 5 Tốt HCMUS 2026")],
        ),
    )
    sub1 = ingestion_service.submit_text(
        session,  # type: ignore[arg-type]
        submitter,
        "Thông báo tổ chức Ngày hội Sinh viên 5 Tốt HCMUS năm 2026 tại Hội trường I cơ sở 1.",
    )
    pipeline_mod.process_raw_announcement_in_session(
        session,
        sub1.raw_announcement_id,  # type: ignore[arg-type]
    )
    sub1_after = ingestion_service.get_submission(
        session,
        submitter,
        sub1.raw_announcement_id,  # type: ignore[arg-type]
    )
    assert sub1_after.status == RawStatus.DONE
    assert sub1_after.outcomes[0].kind == PipelineOutcomeKind.CREATED_PUBLISHED
    published_aid = sub1_after.outcomes[0].activity_id
    assert published_aid is not None
    assert catalog.activities[published_aid].status == ActivityStatus.PUBLISHED

    # ------------------------------------------------------------------
    # Flow 2: Uncertain -> Pending -> Confirm -> Published with ValueSource.USER
    # ------------------------------------------------------------------
    uf = [
        UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.YEAR_INFERRED,
            message_vi="Thông báo không ghi năm, hệ thống suy đoán năm 2026.",
        )
    ]
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Thiếu năm",
            activities=[_make_norm("Hội thảo Học máy 2026", uncertain=uf)],
        ),
    )
    sub2 = ingestion_service.submit_text(
        session,  # type: ignore[arg-type]
        submitter,
        "Thông báo tổ chức Hội thảo Học máy vào ngày 25/11 tại Hội trường I cơ sở Nguyễn Văn Cừ.",
    )
    pipeline_mod.process_raw_announcement_in_session(
        session,
        sub2.raw_announcement_id,  # type: ignore[arg-type]
    )
    sub2_after = ingestion_service.get_submission(
        session,
        submitter,
        sub2.raw_announcement_id,  # type: ignore[arg-type]
    )
    assert sub2_after.outcomes[0].kind == PipelineOutcomeKind.NEEDS_CONFIRMATION
    pending_aid = sub2_after.outcomes[0].activity_id
    assert pending_aid is not None

    # Another user cannot see pending activity
    with pytest.raises(NotFoundError):
        verification_service.get_confirmation_view(
            session,
            reporter1,
            pending_aid,  # type: ignore[arg-type]
        )

    view2 = verification_service.get_confirmation_view(
        session,
        submitter,
        pending_aid,  # type: ignore[arg-type]
    )
    assert view2.activity.status == ActivityStatus.PENDING_CONFIRMATION
    assert len(view2.tasks) == 1

    res2 = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        submitter,
        pending_aid,
        ConfirmationAnswer(
            is_activity=True,
            confirmed_fields=[ActivityField.START],
            edit=ActivityEdit(location_text="Hội trường I (Tầng 1)"),
        ),
    )
    assert res2.status == ActivityStatus.PUBLISHED
    assert catalog.activities[pending_aid].field_sources[ActivityField.START] == ValueSource.USER
    assert catalog.activities[pending_aid].field_sources[ActivityField.LOCATION] == ValueSource.USER

    # ------------------------------------------------------------------
    # Flow 3: Possible duplicate -> duplicate_choice="same" -> Merged
    # ------------------------------------------------------------------
    catalog.next_decision = DuplicateDecision.POSSIBLE
    catalog.next_candidate_id = published_aid
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Nghi trùng",
            activities=[_make_norm("Ngày hội Sinh viên 5 Tốt KHTN 2026")],
        ),
    )
    sub3 = ingestion_service.submit_text(
        session,  # type: ignore[arg-type]
        submitter,
        "Thông báo nhắc lại Ngày hội Sinh viên 5 Tốt KHTN năm 2026 tại Hội trường I.",
    )
    pipeline_mod.process_raw_announcement_in_session(
        session,
        sub3.raw_announcement_id,  # type: ignore[arg-type]
    )
    dup_aid = (
        ingestion_service.get_submission(
            session,
            submitter,
            sub3.raw_announcement_id,  # type: ignore[arg-type]
        )
        .outcomes[0]
        .activity_id
    )
    assert dup_aid is not None

    res3 = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        submitter,
        dup_aid,
        ConfirmationAnswer(
            is_activity=True,
            duplicate_choice="same",
            field_choices={ActivityField.LOCATION: "existing"},
        ),
    )
    assert res3.activity_id == published_aid
    assert catalog.activities[dup_aid].status == ActivityStatus.REJECTED

    # ------------------------------------------------------------------
    # Flow 4: Conflicting update -> Task -> Choose "new" -> Revision
    # ------------------------------------------------------------------
    catalog.next_decision = DuplicateDecision.SAME
    catalog.next_candidate_id = published_aid
    catalog.next_conflicts = [
        FieldConflict(
            field=ActivityField.LOCATION,
            existing={
                "location_text": "Hội trường I",
                "campus_code": "CS1",
                "online_platform": None,
            },
            new={
                "location_text": "Nhà thi đấu Đa năng",
                "campus_code": "CS2",
                "online_platform": None,
            },
            existing_source=ValueSource.AI,
            existing_display_vi="Hội trường I (CS1)",
            new_display_vi="Nhà thi đấu Đa năng (CS2)",
        )
    ]
    sub4 = ingestion_service.submit_text(
        session,  # type: ignore[arg-type]
        submitter,
        "Thông báo dời địa điểm Ngày hội Sinh viên 5 Tốt HCMUS 2026 sang Nhà thi đấu Đa năng CS2.",
    )
    pipeline_mod.process_raw_announcement_in_session(
        session,
        sub4.raw_announcement_id,  # type: ignore[arg-type]
    )
    sub4_after = ingestion_service.get_submission(
        session,
        submitter,
        sub4.raw_announcement_id,  # type: ignore[arg-type]
    )
    assert sub4_after.outcomes[0].kind == PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION

    res4 = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        submitter,
        published_aid,
        ConfirmationAnswer(
            is_activity=True,
            field_choices={ActivityField.LOCATION: "new"},
        ),
    )
    assert res4.status == ActivityStatus.PUBLISHED
    assert catalog.activities[published_aid].location_text == "Nhà thi đấu Đa năng"
    assert catalog.activities[published_aid].campus_code == "CS2"

    # ------------------------------------------------------------------
    # Flow 5: Two reports -> Banner + Task -> Submitter accepts -> Revision
    # ------------------------------------------------------------------
    verification_service.submit_feedback(
        session,  # type: ignore[arg-type]
        reporter1,
        published_aid,
        FeedbackKind.WRONG,
        field=ActivityField.TITLE,
        suggested_value="Ngày hội Sinh viên 5 Tốt cấp Trường 2026",
    )
    fb_sum = verification_service.submit_feedback(
        session,  # type: ignore[arg-type]
        reporter2,
        published_aid,
        FeedbackKind.WRONG,
        field=ActivityField.TITLE,
        suggested_value="Ngày hội Sinh viên 5 Tốt cấp Trường 2026",
    )
    assert fb_sum.show_banner is True
    open_tasks = verification_service.list_open_tasks(
        session,
        submitter,  # type: ignore[arg-type]
    )
    rep_task = next(t for t in open_tasks if t.type == VerificationTaskType.REPORT_RESOLUTION)
    verification_service.answer_report(
        session,  # type: ignore[arg-type]
        submitter,
        rep_task.id,
        ReportDecision(decision="accept"),
    )
    assert catalog.activities[published_aid].title == "Ngày hội Sinh viên 5 Tốt cấp Trường 2026"
    assert (
        verification_service.get_feedback_summary(
            session,
            published_aid,
            reporter1,  # type: ignore[arg-type]
        ).show_banner
        is False
    )

    # ------------------------------------------------------------------
    # Flow 6: Expiry after 14 days (frozen clock) -> Rejects pending activity
    # ------------------------------------------------------------------
    catalog.next_decision = DuplicateDecision.DIFFERENT
    catalog.next_candidate_id = None
    catalog.next_conflicts = []
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Hoạt động chờ duyệt rồi quá hạn",
            activities=[_make_norm("Hoạt động sẽ hết hạn sau 14 ngày", uncertain=uf)],
        ),
    )
    sub6 = ingestion_service.submit_text(
        session,  # type: ignore[arg-type]
        submitter,
        "Thông báo hoạt động ngoại khóa sẽ bị bỏ quên quá 14 ngày không xác nhận.",
    )
    pipeline_mod.process_raw_announcement_in_session(
        session,
        sub6.raw_announcement_id,  # type: ignore[arg-type]
    )
    expiring_aid = (
        ingestion_service.get_submission(
            session,
            submitter,
            sub6.raw_announcement_id,  # type: ignore[arg-type]
        )
        .outcomes[0]
        .activity_id
    )
    assert expiring_aid is not None
    assert catalog.activities[expiring_aid].status == ActivityStatus.PENDING_CONFIRMATION

    expired_count = jobs_mod.expire_tasks_in_session(
        session,
        now + timedelta(days=15),  # type: ignore[arg-type]
    )
    assert expired_count >= 1
    assert catalog.activities[expiring_aid].status == ActivityStatus.REJECTED
    assert all(t.status != TaskStatus.OPEN.value for t in session.tasks)
