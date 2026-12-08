"""Unit tests for M9 verification tasks, confirmation validation, LOCATION conflict preservation, reports and expiry (T9.5–T9.8).

Owner: M9 | Layer: L5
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
)
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    FeedbackKind,
    NoticeAction,
    NoticeKind,
    RejectReason,
    RevisionReason,
    TaskStatus,
    UncertaintyCode,
    ValueSource,
    VerificationTaskType,
)
from app.contracts.events import ActivityMerged
from app.contracts.extraction import EligibilityConstraints
from app.contracts.verification import (
    ConfirmationAnswer,
    ReportDecision,
    VerificationPayload,
)
from app.models.verification import ActivityFeedback, VerificationTask
from app.modules.ingestion.content import ValidationError
from app.modules.verification import feedback as feedback_mod
from app.modules.verification import handlers as handlers_mod
from app.modules.verification import jobs as jobs_mod
from app.modules.verification import service as verification_service
from app.modules.verification.forms import (
    build_conflict_resolution_edit,
    parse_activity_edit_from_form,
    validate_confirmation_answer,
)
from app.modules.verification.tasks import (
    DuplicateFeedbackError,
    NotFoundError,
    NotSubmitterError,
    TaskClosedError,
)


@pytest.mark.parametrize(
    ("start", "hour", "day", "has_time"),
    [
        ("2026-12-12T08:00", 1, 12, True),
        ("2026-12-12 08:00:00", 1, 12, True),
        ("2026-12-12T01:00:00+00:00", 1, 12, True),
        ("2026-12-12T01:00:00Z", 1, 12, True),
        ("2026-12-12", 17, 11, False),
    ],
)
def test_activity_form_local_dates(start: str, hour: int, day: int, has_time: bool) -> None:
    edit = parse_activity_edit_from_form(
        {"start_at": start, "end_at": "2026-12-12", "registration_deadline": "2026-12-11"}
    )
    assert edit.start_at == datetime(2026, 12, day, hour, tzinfo=UTC)
    assert edit.start_has_time is has_time
    assert edit.end_at == datetime(2026, 12, 12, 16, 59, tzinfo=UTC)
    assert edit.registration_deadline == datetime(2026, 12, 11, 16, 59, tzinfo=UTC)


def test_activity_form_invalid_date_names_field() -> None:
    with pytest.raises(ValidationError) as exc:
        parse_activity_edit_from_form({"start_at": "2026-02-30"})
    assert ActivityField.START in exc.value.details


@pytest.mark.parametrize("has_time", [True, False])
def test_activity_form_preserves_untouched_dates(
    fixture_activities: dict[str, ActivityDTO], has_time: bool
) -> None:
    activity = fixture_activities["single_offline"].model_copy(
        update={
            "start_at": datetime(2026, 12, 12, 1, 0, 42, tzinfo=UTC)
            if has_time
            else datetime(2026, 12, 12, tzinfo=UTC),
            "start_has_time": has_time,
            "end_at": datetime(2026, 12, 12, 4, 0, 12, tzinfo=UTC),
        }
    )
    start_value = "2026-12-12T08:00" if has_time else "2026-12-12"
    assert not parse_activity_edit_from_form(
        {"start_at": start_value, "end_at": "2026-12-12 11:00"},
        existing=activity,
    ).model_fields_set


class FakeVerificationSession:
    """In-memory session double for `VerificationTask` and `ActivityFeedback` rows."""

    def __init__(self) -> None:
        self.tasks: list[VerificationTask] = []
        self.feedbacks: list[ActivityFeedback] = []
        self.committed: int = 0

    def add(self, obj: Any) -> None:
        if isinstance(obj, VerificationTask) and obj not in self.tasks:
            self.tasks.append(obj)
        elif isinstance(obj, ActivityFeedback) and obj not in self.feedbacks:
            self.feedbacks.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.committed += 1

    def scalars(self, stmt: Any) -> Any:
        sql_str = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}

        if "FROM verification_tasks" in sql_str:
            rows = list(self.tasks)
            for k, v in params.items():
                if k == "id_1" or k.startswith("id_"):
                    rows = [r for r in rows if r.id == v]
                elif k.startswith("user_id"):
                    rows = [r for r in rows if r.user_id == v]
                elif k.startswith("activity_id"):
                    rows = [r for r in rows if r.activity_id == v]
                elif k.startswith("status"):
                    rows = [r for r in rows if r.status == v]
                elif k.startswith("type_1") and isinstance(v, list | tuple):
                    rows = [r for r in rows if r.type in v]
                elif k.startswith("type"):
                    rows = [r for r in rows if r.type == v]
                elif k.startswith("expires_at"):
                    rows = [r for r in rows if r.expires_at <= v]
            return _Result(rows)

        if "FROM activity_feedback" in sql_str:
            rows = list(self.feedbacks)
            for k, v in params.items():
                if k.startswith("user_id"):
                    rows = [r for r in rows if r.user_id == v]
                elif k.startswith("activity_id_1") and isinstance(v, list | tuple):
                    rows = [r for r in rows if r.activity_id in v]
                elif k.startswith("activity_id"):
                    rows = [r for r in rows if r.activity_id == v]
                elif k.startswith("field"):
                    rows = [r for r in rows if r.field == v]
                elif k.startswith("kind"):
                    rows = [r for r in rows if r.kind == v]
                elif k.startswith("status_1") and isinstance(v, list | tuple):
                    rows = [r for r in rows if r.status in v]
                elif k.startswith("status"):
                    rows = [r for r in rows if r.status == v]
            return _Result(rows)

        return _Result([])


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None


def _make_activity_dto(
    activity_id: UUID,
    *,
    created_by: UUID | None,
    status: ActivityStatus = ActivityStatus.PUBLISHED,
    uncertain: list[UncertainField] | None = None,
) -> ActivityDTO:
    now = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
    return ActivityDTO(
        id=activity_id,
        title="Hội thảo AI 2026",
        summary="Tóm tắt hội thảo",
        organizer="Khoa CNTT",
        format=ActivityFormat.OFFLINE,
        campus_code="CS1",
        start_at=now + timedelta(days=5),
        start_has_time=True,
        end_at=now + timedelta(days=5, hours=3),
        registration_deadline=now + timedelta(days=3),
        tags=[],
        status=status,
        overall_basis=None,
        location_text="Phòng I.23",
        online_platform="Zoom",
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url="https://fit.hcmus.edu.vn/reg",
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=uncertain or [],
        year_inferred=False,
        field_evidence={},
        field_sources={ActivityField.TITLE: ValueSource.AI},
        created_by=created_by,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url="https://fit.hcmus.edu.vn/hoi-thao",
        source_urls=["https://fit.hcmus.edu.vn/hoi-thao"],
        created_at=now,
        updated_at=now,
    )


def test_confirmation_validation_requires_highlighted_fields_checked_or_edited() -> None:
    uf = [
        UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.YEAR_INFERRED,
            message_vi="Năm suy đoán 2026",
        ),
        UncertainField(
            field=ActivityField.LOCATION,
            code=UncertaintyCode.CAMPUS_UNMAPPED,
            message_vi="Cơ sở chưa rõ",
        ),
    ]

    # Missing confirmation on LOCATION -> raises 422 ValidationError "Vui lòng kiểm tra các mục được tô sáng"
    ans_bad = ConfirmationAnswer(
        is_activity=True,
        confirmed_fields=[ActivityField.START],
        edit=None,
    )
    with pytest.raises(ValidationError) as exc_info:
        validate_confirmation_answer(ans_bad, [], uf)
    assert "Vui lòng kiểm tra các mục được tô sáng" in str(exc_info.value)

    # Confirming START and editing LOCATION (`campus_code`) -> passes!
    ans_good = ConfirmationAnswer(
        is_activity=True,
        confirmed_fields=[ActivityField.START],
        edit=ActivityEdit(campus_code="CS2"),
    )
    confirmed = validate_confirmation_answer(ans_good, [], uf)
    assert ActivityField.START in confirmed
    assert ActivityField.LOCATION in confirmed


def test_conflict_resolution_preserves_unmentioned_location_subfields() -> None:
    """M6 handoff B09: choosing 'new' for LOCATION when only campus_code changed keeps room & Zoom."""
    conflict = FieldConflict(
        field=ActivityField.LOCATION,
        existing={
            "location_text": "Phòng A.101",
            "campus_code": "CS1",
            "online_platform": "Zoom",
        },
        new={
            "location_text": None,
            "campus_code": "CS2",
            "online_platform": None,
        },
        existing_source=ValueSource.USER,
        existing_display_vi="Phòng A.101 (CS1, Zoom)",
        new_display_vi="Cơ sở 2",
    )
    edit = build_conflict_resolution_edit(
        [conflict],
        {ActivityField.LOCATION: "new"},
    )
    assert edit.campus_code == "CS2"
    assert "campus_code" in edit.model_fields_set
    assert "location_text" not in edit.model_fields_set
    assert "online_platform" not in edit.model_fields_set


def test_two_distinct_user_reports_trigger_banner_task_and_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeVerificationSession()
    submitter = uuid4()
    reporter1 = uuid4()
    reporter2 = uuid4()
    activity_id = uuid4()

    act = _make_activity_dto(activity_id, created_by=submitter)
    applied_changes: list[tuple[UUID | None, UUID, ActivityEdit, RevisionReason]] = []

    monkeypatch.setattr(
        feedback_mod._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: act,
    )
    monkeypatch.setattr(
        feedback_mod._catalog_service,
        "apply_user_changes",
        lambda _db, actor, aid, edit, reason: applied_changes.append((actor, aid, edit, reason)),
    )

    monkeypatch.setattr(
        feedback_mod._catalog_service.admin_catalog, "lock_version", lambda *_: None
    )

    # Submitter cannot report their own activity
    with pytest.raises((NotSubmitterError, ValidationError)):
        verification_service.submit_feedback(
            session,  # type: ignore[arg-type]
            submitter,
            activity_id,
            FeedbackKind.WRONG,
            field=ActivityField.LOCATION,
            suggested_value="Hội trường B",
        )

    # First reporter: count = 1, banner not shown yet, no task yet
    sum1 = verification_service.submit_feedback(
        session,  # type: ignore[arg-type]
        reporter1,
        activity_id,
        FeedbackKind.WRONG,
        field=ActivityField.LOCATION,
        suggested_value="Hội trường B",
    )
    assert sum1.show_banner is False
    assert len(session.tasks) == 0

    # Duplicate report by same reporter1 -> 409 DuplicateFeedbackError
    with pytest.raises(DuplicateFeedbackError):
        verification_service.submit_feedback(
            session,  # type: ignore[arg-type]
            reporter1,
            activity_id,
            FeedbackKind.WRONG,
            field=ActivityField.LOCATION,
            suggested_value="Hội trường B",
        )

    # Second distinct reporter: threshold (2) reached -> show_banner=True + REPORT_RESOLUTION task created!
    sum2 = verification_service.submit_feedback(
        session,  # type: ignore[arg-type]
        reporter2,
        activity_id,
        FeedbackKind.WRONG,
        field=ActivityField.LOCATION,
        suggested_value="  Hội   trường B ",
    )
    assert sum2.show_banner is True
    assert len(session.tasks) == 1
    task = session.tasks[0]
    assert task.type == VerificationTaskType.REPORT_RESOLUTION.value
    assert task.user_id == submitter
    assert verification_service.list_reported_activity_ids(
        session,
        [activity_id],  # type: ignore[arg-type]
    ) == [activity_id]

    # Another user cannot resolve the submitter's report
    with pytest.raises((NotFoundError, NotSubmitterError)):
        verification_service.answer_report(
            session,  # type: ignore[arg-type]
            reporter1,
            task.id,
            ReportDecision(decision="accept"),
        )

    # Submitter accepts the report -> applies user changes, marks feedback applied, banner disappears
    res = verification_service.answer_report(
        session,  # type: ignore[arg-type]
        submitter,
        task.id,
        ReportDecision(
            decision="accept",
            edit=ActivityEdit(location_text="Hội trường B"),
        ),
    )
    assert res.activity_id == activity_id
    assert len(applied_changes) == 1
    assert applied_changes[0][0] == submitter
    assert applied_changes[0][2].location_text == "Hội trường B"
    assert applied_changes[0][3] == RevisionReason.REPORT_CORRECTION

    sum_after = verification_service.get_feedback_summary(
        session,
        activity_id,
        reporter1,  # type: ignore[arg-type]
    )
    assert sum_after.show_banner is False
    assert (
        verification_service.list_reported_activity_ids(
            session,
            [activity_id],  # type: ignore[arg-type]
        )
        == []
    )


def test_expiry_job_after_14_days_rejects_pending_and_keeps_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeVerificationSession()
    user_id = uuid4()
    pending_aid = uuid4()
    published_aid = uuid4()
    t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)

    rejected: list[tuple[UUID, RejectReason]] = []
    monkeypatch.setattr(
        jobs_mod._catalog_service,
        "reject_activity",
        lambda _db, _actor, aid, reason: rejected.append((aid, reason)),
    )

    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS.value,
            user_id=user_id,
            activity_id=pending_aid,
            candidate_activity_id=None,
            raw_announcement_id=None,
            payload=VerificationPayload().model_dump(mode="json"),
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=t0,
            expires_at=t0 + timedelta(days=14),
        )
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.CONFLICTING_UPDATE.value,
            user_id=user_id,
            activity_id=published_aid,
            candidate_activity_id=None,
            raw_announcement_id=None,
            payload=VerificationPayload().model_dump(mode="json"),
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=t0,
            expires_at=t0 + timedelta(days=14),
        )
    )

    frozen_after_14d = t0 + timedelta(days=14, hours=1)
    expired_count = jobs_mod.expire_tasks_in_session(
        session,
        frozen_after_14d,  # type: ignore[arg-type]
    )
    assert expired_count == 2
    assert all(t.status == TaskStatus.EXPIRED.value for t in session.tasks)
    assert rejected == [(pending_aid, RejectReason.EXPIRED)]


def test_activity_merged_handler_closes_open_tasks_of_from_activity() -> None:
    session = FakeVerificationSession()
    from_id = uuid4()
    into_id = uuid4()
    actor_id = uuid4()
    t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)

    task = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.UNCERTAIN_FIELDS.value,
        user_id=actor_id,
        activity_id=from_id,
        candidate_activity_id=into_id,
        raw_announcement_id=None,
        payload=VerificationPayload().model_dump(mode="json"),
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=t0,
        expires_at=t0 + timedelta(days=14),
    )
    session.add(task)

    closed = handlers_mod.close_merged_activity_tasks_in_session(
        session,  # type: ignore[arg-type]
        ActivityMerged(
            from_activity_id=from_id,
            into_activity_id=into_id,
            actor_user_id=actor_id,
            occurred_at=t0,
        ),
    )
    assert closed == 1
    assert task.status == TaskStatus.ANSWERED.value
    assert task.answer["merged_into_id"] == str(into_id)
    assert isinstance(TaskClosedError("closed"), Exception)


def test_notice_confirmation_cancel_vs_postpone_with_and_without_schedule_and_ambiguous_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify explicit cancel, postpone with schedule, postpone without schedule, and ambiguous notice fail-closed."""
    session = FakeVerificationSession()
    user_id = uuid4()
    activity_id = uuid4()
    raw_id = uuid4()
    t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)

    act = _make_activity_dto(activity_id, created_by=user_id, status=ActivityStatus.PUBLISHED)
    cancelled_calls: list[tuple[UUID | None, UUID, UUID | None]] = []
    postponed_calls: list[tuple[UUID | None, UUID, UUID | None]] = []
    applied_edits: list[tuple[UUID | None, UUID, ActivityEdit, RevisionReason]] = []

    monkeypatch.setattr(
        verification_service._catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: act,
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "set_cancelled",
        lambda _db, actor, aid, rid: cancelled_calls.append((actor, aid, rid)),
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "set_postponed",
        lambda _db, actor, aid, rid: postponed_calls.append((actor, aid, rid)),
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "apply_user_changes",
        lambda _db, actor, aid, edit, reason: applied_edits.append((actor, aid, edit, reason)),
    )

    new_start_iso = (t0 + timedelta(days=12)).isoformat()
    conflicts = [
        FieldConflict(
            field=ActivityField.TITLE,
            existing=act.title,
            new="Thông báo tạm hoãn Hội thảo AI 2026",
            existing_source=ValueSource.AI,
            existing_display_vi=act.title,
            new_display_vi="Thông báo tạm hoãn Hội thảo AI 2026",
        ),
        FieldConflict(
            field=ActivityField.START,
            existing={
                "start_at": act.start_at.isoformat() if act.start_at else None,
                "start_has_time": True,
            },
            new={"start_at": new_start_iso, "start_has_time": True},
            existing_source=ValueSource.AI,
            existing_display_vi="24/11/2026 08:00",
            new_display_vi="01/12/2026 08:00",
        ),
    ]

    def _open_conflict_task(
        *, candidate_id: UUID | None = None, task_conflicts: list[FieldConflict] = conflicts
    ) -> VerificationTask:
        t = VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.CONFLICTING_UPDATE.value,
            user_id=user_id,
            activity_id=activity_id,
            candidate_activity_id=candidate_id,
            raw_announcement_id=raw_id,
            payload=VerificationPayload(
                conflicts=task_conflicts,
                cancellation=True,
            ).model_dump(mode="json"),
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=t0,
            expires_at=t0 + timedelta(days=14),
        )
        session.add(t)
        return t

    # 1. Ambiguous / missing action choice on cancellation notice -> fails closed with 422 ValidationError
    t_ambig = _open_conflict_task()
    with pytest.raises(ValidationError):
        verification_service.submit_confirmation(
            session,  # type: ignore[arg-type]
            user_id,
            activity_id,
            ConfirmationAnswer(
                is_activity=True,
                field_choices={ActivityField.START: "new"},
            ),
        )
    assert len(cancelled_calls) == 0
    assert len(applied_edits) == 0
    assert t_ambig.status == TaskStatus.OPEN.value

    # 2. Multiple notice targets require an explicit selection.
    t_ambig.payload["notice_target_ids"] = [str(activity_id), str(uuid4())]
    with pytest.raises(ValidationError):
        verification_service.submit_confirmation(
            session,  # type: ignore[arg-type]
            user_id,
            activity_id,
            ConfirmationAnswer(
                is_activity=True,
                notice_action=NoticeAction.CANCEL,
            ),
        )
    assert len(cancelled_calls) == 0

    # 3. Keep closes the task without changing the catalog, even with an old STATUS choice.
    res_ignore = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        activity_id,
        ConfirmationAnswer(
            is_activity=True,
            notice_action=NoticeAction.KEEP,
            field_choices={ActivityField.STATUS: "new"},
        ),
    )
    assert res_ignore.status == ActivityStatus.PUBLISHED
    assert len(cancelled_calls) == 0
    assert len(applied_edits) == 0
    assert t_ambig.status == TaskStatus.ANSWERED.value

    # 4. Postponement WITH confirmed new schedule -> applies ONLY confirmed schedule fields, ignores non-schedule TITLE
    t_postpone_sched = _open_conflict_task(candidate_id=activity_id)
    res_postpone_sched = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        activity_id,
        ConfirmationAnswer(
            is_activity=True,
            notice_action=NoticeAction.POSTPONE,
            field_choices={
                ActivityField.TITLE: "new",  # Non-schedule field must not overwrite title on postponement
                ActivityField.START: "new",
            },
        ),
    )
    assert res_postpone_sched.status == ActivityStatus.PUBLISHED
    assert len(cancelled_calls) == 0
    assert len(applied_edits) == 1
    applied_edit = applied_edits[0][2]
    assert "start_at" in applied_edit.model_fields_set
    assert "title" not in applied_edit.model_fields_set
    assert t_postpone_sched.status == TaskStatus.ANSWERED.value

    # 5. Postponement WITHOUT new schedule (null start_at / empty sessions) -> preserves old schedule & status
    applied_edits.clear()
    empty_schedule_conflicts = [
        FieldConflict(
            field=ActivityField.START,
            existing={
                "start_at": act.start_at.isoformat() if act.start_at else None,
                "start_has_time": True,
            },
            new={"start_at": None, "start_has_time": False},
            existing_source=ValueSource.AI,
            existing_display_vi="24/11/2026 08:00",
            new_display_vi="Chưa có lịch mới",
        ),
        FieldConflict(
            field=ActivityField.SESSIONS,
            existing=[],
            new=[],
            existing_source=ValueSource.AI,
            existing_display_vi="1 buổi",
            new_display_vi="Chưa rõ",
        ),
    ]
    t_postpone_no_sched = _open_conflict_task(task_conflicts=empty_schedule_conflicts)
    res_postpone_no_sched = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        activity_id,
        ConfirmationAnswer(
            is_activity=True,
            notice_action=NoticeAction.POSTPONE,
            field_choices={
                ActivityField.START: "new",
                ActivityField.SESSIONS: "new",
            },
        ),
    )
    assert res_postpone_no_sched.status == ActivityStatus.PUBLISHED
    assert len(cancelled_calls) == 0
    assert postponed_calls == [(user_id, activity_id, raw_id)]
    assert len(applied_edits) == 0  # Old schedule preserved intact!
    assert t_postpone_no_sched.status == TaskStatus.ANSWERED.value

    # 6. Explicit cancellation confirmed -> calls set_cancelled exactly once
    t_cancel = _open_conflict_task(candidate_id=activity_id)
    res_cancel = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        activity_id,
        ConfirmationAnswer(
            is_activity=True,
            notice_action=NoticeAction.CANCEL,
        ),
    )
    assert res_cancel.status == ActivityStatus.CANCELLED
    assert cancelled_calls == [(user_id, activity_id, raw_id)]
    assert len(applied_edits) == 0
    assert t_cancel.status == TaskStatus.ANSWERED.value

    # 7. Contracts 1.3.1: multi-target notice_target_ids + notice_action (cancel / postpone / keep)
    cancelled_calls.clear()
    applied_edits.clear()
    alt_target_id = uuid4()
    t_multi = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.CONFLICTING_UPDATE.value,
        user_id=user_id,
        activity_id=activity_id,
        candidate_activity_id=None,
        raw_announcement_id=raw_id,
        payload=VerificationPayload(
            cancellation=True,
            notice_kind=NoticeKind.POSTPONED,
            notice_target_ids=[activity_id, alt_target_id],
            notice_edit=ActivityEdit(start_at=t0 + timedelta(days=15), start_has_time=True),
        ).model_dump(mode="json"),
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=t0,
        expires_at=t0 + timedelta(days=14),
    )
    session.add(t_multi)

    # Missing notice_target_activity_id when len(notice_target_ids) >= 2 -> 422 ValidationError
    with pytest.raises(ValidationError):
        verification_service.submit_confirmation(
            session,  # type: ignore[arg-type]
            user_id,
            activity_id,
            ConfirmationAnswer(notice_action=NoticeAction.POSTPONE),
        )

    # Target not in notice_target_ids -> 422 ValidationError
    with pytest.raises(ValidationError):
        verification_service.submit_confirmation(
            session,  # type: ignore[arg-type]
            user_id,
            activity_id,
            ConfirmationAnswer(
                notice_action=NoticeAction.POSTPONE,
                notice_target_activity_id=uuid4(),
            ),
        )

    # Valid notice_action=POSTPONE + notice_target_activity_id=alt_target_id -> applies payload.notice_edit
    res_131_postpone = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        activity_id,
        ConfirmationAnswer(
            notice_action=NoticeAction.POSTPONE,
            notice_target_activity_id=alt_target_id,
        ),
    )
    assert res_131_postpone.activity_id == alt_target_id
    assert len(applied_edits) == 1
    assert applied_edits[0][1] == alt_target_id
    assert applied_edits[0][2].model_fields_set == {"start_at", "start_has_time"}
    assert t_multi.status == TaskStatus.ANSWERED.value


def test_merge_into_strips_legacy_status_field_choice_per_io_26(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IO-26: legacy `field_choices[ActivityField.STATUS]` is stripped before calling M6 `merge_into`."""
    session = FakeVerificationSession()
    user_id = uuid4()
    pending_id = uuid4()
    candidate_id = uuid4()
    t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)

    pending_act = _make_activity_dto(
        pending_id,
        created_by=user_id,
        status=ActivityStatus.PENDING_CONFIRMATION,
    )
    candidate_act = _make_activity_dto(
        candidate_id,
        created_by=user_id,
        status=ActivityStatus.PUBLISHED,
    )
    session.add(
        VerificationTask(
            id=uuid4(),
            type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
            user_id=user_id,
            activity_id=pending_id,
            candidate_activity_id=candidate_id,
            raw_announcement_id=None,
            payload=VerificationPayload().model_dump(mode="json"),
            status=TaskStatus.OPEN.value,
            answer=None,
            answered_at=None,
            created_at=t0,
            expires_at=t0 + timedelta(days=14),
        )
    )

    merged_choices_seen: list[dict[ActivityField, str]] = []
    monkeypatch.setattr(
        verification_service._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: (
            pending_act if aid == pending_id else candidate_act
        ),
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "merge_into",
        lambda _db, _actor, _from_id, _into_id, choices: merged_choices_seen.append(dict(choices)),
    )

    res = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        pending_id,
        ConfirmationAnswer(
            is_activity=True,
            duplicate_choice="same",
            field_choices={
                ActivityField.LOCATION: "new",
                ActivityField.STATUS: "new",
            },
        ),
    )
    assert res.activity_id == candidate_id
    assert merged_choices_seen == [{ActivityField.LOCATION: "new"}]


def test_merge_requires_confirmation_for_uncertain_new_value_and_dismisses_all_closed_task_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uncertain new value selected in merge requires confirmation, and closing multiple tasks dismisses every task_id."""
    from app.modules.verification import tasks as tasks_mod

    session = FakeVerificationSession()
    user_id = uuid4()
    pending_id = uuid4()
    candidate_id = uuid4()
    t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
    uf = [
        UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.YEAR_INFERRED,
            message_vi="Năm suy đoán 2026",
        )
    ]
    pending_act = _make_activity_dto(
        pending_id,
        created_by=user_id,
        status=ActivityStatus.PENDING_CONFIRMATION,
        uncertain=uf,
    )
    candidate_act = _make_activity_dto(
        candidate_id,
        created_by=user_id,
        status=ActivityStatus.PUBLISHED,
    )
    dup_task = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.POSSIBLE_DUPLICATE.value,
        user_id=user_id,
        activity_id=pending_id,
        candidate_activity_id=candidate_id,
        raw_announcement_id=None,
        payload=VerificationPayload().model_dump(mode="json"),
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=t0,
        expires_at=t0 + timedelta(days=14),
    )
    uncertain_task = VerificationTask(
        id=uuid4(),
        type=VerificationTaskType.UNCERTAIN_FIELDS.value,
        user_id=user_id,
        activity_id=pending_id,
        candidate_activity_id=None,
        raw_announcement_id=None,
        payload=VerificationPayload(uncertain_fields=uf).model_dump(mode="json"),
        status=TaskStatus.OPEN.value,
        answer=None,
        answered_at=None,
        created_at=t0,
        expires_at=t0 + timedelta(days=14),
    )
    session.add(dup_task)
    session.add(uncertain_task)

    dismissed_calls: list[tuple[UUID, list[UUID]]] = []
    monkeypatch.setattr(
        tasks_mod,
        "_safe_dismiss_verification_notifications",
        lambda _db, uid, tids: dismissed_calls.append((uid, list(tids))) or len(tids),
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "get_activity",
        lambda _db, aid, *, viewer_user_id=None: (
            pending_act if aid == pending_id else candidate_act
        ),
    )
    monkeypatch.setattr(
        verification_service._catalog_service,
        "merge_into",
        lambda *_args: None,
    )

    # Choosing "new" on uncertain START without confirming fails 422 and keeps tasks open
    with pytest.raises(ValidationError):
        verification_service.submit_confirmation(
            session,  # type: ignore[arg-type]
            user_id,
            pending_id,
            ConfirmationAnswer(
                is_activity=True,
                duplicate_choice="same",
                field_choices={ActivityField.START: "new"},
            ),
        )
    assert dismissed_calls == []
    assert dup_task.status == TaskStatus.OPEN.value

    # Confirming START succeeds, closes BOTH tasks, and dismisses BOTH task_ids
    res = verification_service.submit_confirmation(
        session,  # type: ignore[arg-type]
        user_id,
        pending_id,
        ConfirmationAnswer(
            is_activity=True,
            duplicate_choice="same",
            field_choices={ActivityField.START: "new"},
            confirmed_fields=[ActivityField.START],
        ),
    )
    assert res.activity_id == candidate_id
    assert dup_task.status == TaskStatus.ANSWERED.value
    assert uncertain_task.status == TaskStatus.ANSWERED.value
    assert len(dismissed_calls) == 1
    assert dismissed_calls[0][0] == user_id
    assert set(dismissed_calls[0][1]) == {dup_task.id, uncertain_task.id}
