"""Submit contract 1.3.1 notice forms through the real M9 and M6 app."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityStatus, TaskStatus
from app.contracts.extraction import ExtractionResult
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.ingestion import pipeline

FIXTURES = Path(__file__).parents[1] / "fixtures/llm/extraction/t2-7-handoff"
OLD_START = datetime(2026, 11, 21, 1, tzinfo=UTC)
OLD_END = datetime(2026, 11, 21, 4, tzinfo=UTC)


@pytest.mark.parametrize(
    ("case", "action"),
    [
        ("cancelled", "keep"),
        ("cancelled", "cancel"),
        ("postponed-with-date", "postpone"),
        ("postponed-no-date", "postpone"),
        ("mixed-link", "cancel"),
        ("multiple", "cancel"),
        ("legacy", "cancel"),
        ("ordinary", "keep"),
    ],
)
def test_notice_confirmation_form(
    case: str,
    action: str,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    email = "m9-notice-form@example.test"
    submitter = make_user(email)
    client = login_as(email)
    fixture = "cancelled" if case in {"multiple", "legacy", "ordinary"} else case
    extraction = ExtractionResult.model_validate_json((FIXTURES / f"{fixture}.json").read_bytes())
    notice = extraction.activities[0]
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: extraction)
    url = "https://example.test/m9-notice" if case in {"mixed-link", "multiple"} else None
    with session_factory.begin() as db:
        catalog_fields = dict(
            start_at=OLD_START,
            end_at=OLD_END,
            start_has_time=True,
            canonical_url=url,
            status="published",
            confidence_level="high",
        )
        original = Activity(title=notice.title, **catalog_fields)
        alternate = Activity(title="Hội thảo ứng viên thứ hai", **catalog_fields)
        raw = RawAnnouncement(
            id=extraction.raw_announcement_id,
            submitted_by=submitter,
            url=url,
            input_type="url" if url else "text",
            fetch_status="ok" if url else "not_applicable",
            raw_text="Thông báo tổng hợp <b>kiểm thử</b>",
            reference_date=date(2026, 11, 20),
            status="received",
        )
        db.add_all([raw, original])
        if case == "multiple":
            db.add(alternate)
        db.flush()
        pipeline.process_raw_announcement_in_session(db, raw.id)
        assert len(raw.outcome) == (2 if case == "mixed-link" else 1)
        anchor_id = UUID(raw.outcome[0]["activity_id"])
        task = db.scalar(select(VerificationTask).where(VerificationTask.activity_id == anchor_id))
        assert task is not None
        if case in {"legacy", "ordinary"}:
            task.payload = {"cancellation": case == "legacy"}
        task_id = task.id
        raw_id = raw.id
        original_id, alt_id = original.id, alternate.id
        mixed_id = UUID(raw.outcome[1]["activity_id"]) if case == "mixed-link" else None

    path = f"/confirm/{anchor_id}"
    page = client.get(path)
    assert page.status_code == 200
    assert "&lt;b&gt;kiểm thử&lt;/b&gt;" in page.text
    form = BeautifulSoup(page.text, "html.parser").select_one(f'form[action="{path}"]')
    assert form is not None
    token = form.select_one('input[name="csrf_token"]')
    assert token and token.get("value")
    data = {"csrf_token": token["value"], "notice_action": action}
    if case == "ordinary":
        assert client.post(path, data={**data, "notice_action": "cancel"}).status_code == 422
        return
    assert form.select_one(f'input[name="notice_action"][value="{action}"]') is not None
    assert form.select_one('input[name="choice_status"]') is None
    assert "21/11/2026" in form.text
    if case == "postponed-with-date":
        assert "28/11/2026" in form.text
    if case == "postponed-no-date":
        assert "Chưa có lịch mới" in form.text

    target = original_id
    if case == "multiple":
        options = form.select('select[name="notice_target_activity_id"] option[value]')
        expected_ids = {str(original_id), str(alt_id)}
        assert {option["value"] for option in options if option["value"]} == expected_ids
        target = alt_id if anchor_id == original_id else original_id
        keep_error = client.post(
            path,
            data={**data, "notice_action": "keep", "notice_target_activity_id": str(target)},
        )
        assert keep_error.status_code == 422
        error_form = BeautifulSoup(keep_error.text, "html.parser")
        retained = error_form.select_one(
            'select[name="notice_target_activity_id"] option[selected]'
        )
        assert retained and retained["value"] == str(target)
        assert error_form.select_one('input[name="notice_action"][value="keep"][checked]')
        for invalid in ("", "khong-phai-uuid", str(uuid4())):
            error = client.post(path, data={**data, "notice_target_activity_id": invalid})
            assert error.status_code == 422
        assert client.post(path, data={**data, "notice_action": "khong-hop-le"}).status_code == 422
        assert client.post(path, data={"notice_action": action}).status_code == 422
        with session_factory() as db:
            assert db.get(VerificationTask, task_id).status == TaskStatus.OPEN
        data["notice_target_activity_id"] = str(target)

    confirmed = client.post(path, data=data)
    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == f"/submissions/{raw_id}"
    submission_page = client.get(confirmed.headers["location"])
    assert submission_page.status_code == 200
    assert f"/activities/{target}?back=/submissions/{raw_id}" in submission_page.text
    if case != "mixed-link":
        assert "Cần kiểm tra thông tin" not in submission_page.text
    else:
        # Activity 2 in the mixed announcement still awaits confirmation while activity 1 is resolved.
        assert f'href="/confirm/{mixed_id}"' in submission_page.text
        assert f'href="/confirm/{anchor_id}"' not in submission_page.text
    with session_factory() as db:
        saved = db.get(Activity, target)
        expected_status = "cancelled" if action == "cancel" else "published"
        assert saved.status == expected_status
        assert saved.schedule_postponed is (case == "postponed-no-date")
        moved = case == "postponed-with-date"
        assert saved.start_at == (notice.start_at if moved else OLD_START)
        assert saved.end_at == (notice.end_at if moved else OLD_END)
        assert db.get(VerificationTask, task_id).status == TaskStatus.ANSWERED
        if case == "multiple":
            assert db.get(Activity, anchor_id).status == ActivityStatus.PUBLISHED
        if mixed_id is not None:
            assert db.get(Activity, mixed_id).status == ActivityStatus.PENDING_CONFIRMATION


def test_postponed_no_date_full_lifecycle_events_reminders_web_and_rollback(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """Full S02/PUB-03 lifecycle on PostgreSQL:
    rollback isolation -> M9 confirm postpone (no date) -> fresh session & web display ->
    after-commit ActivityChanged -> Tracker reminder cancellation -> idempotency ->
    new schedule publication (including same timestamp) -> cancel after postpone ->
    ordinary unknown-time regression.
    """
    from datetime import timedelta

    from app.contracts.activity import ActivityEdit
    from app.contracts.enums import (
        ActivityField,
        NotificationType,
        ParticipationStatus,
        RevisionReason,
    )
    from app.contracts.events import ActivityCancelled, ActivityChanged
    from app.core import events as core_events
    from app.models.catalog import ActivityRevision
    from app.modules.catalog import service as catalog_service
    from app.modules.tracker import reminders as tracker_reminders

    email = "m6-m9-postpone-lifecycle@example.test"
    submitter = make_user(email)
    client = login_as(email)
    extraction = ExtractionResult.model_validate_json(
        (FIXTURES / "postponed-no-date.json").read_bytes()
    )
    notice = extraction.activities[0]
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: extraction)

    changed_events: list[ActivityChanged] = []
    cancelled_events: list[ActivityCancelled] = []
    monkeypatch.setattr(
        core_events,
        "_subscribers",
        {k: list(v) for k, v in core_events._subscribers.items()},
    )
    core_events.subscribe(ActivityChanged, changed_events.append)
    core_events.subscribe(ActivityCancelled, cancelled_events.append)

    with session_factory.begin() as db:
        original = Activity(
            title=notice.title,
            start_at=OLD_START,
            end_at=OLD_END,
            start_has_time=True,
            status="published",
            confidence_level="high",
            created_by=submitter,
        )
        raw = RawAnnouncement(
            id=extraction.raw_announcement_id,
            submitted_by=submitter,
            url=None,
            input_type="text",
            fetch_status="not_applicable",
            raw_text="Thông báo tạm hoãn chưa công bố thời gian mới.",
            reference_date=date(2026, 11, 20),
            status="received",
        )
        db.add_all([raw, original])
        db.flush()
        original_id = original.id
        pipeline.process_raw_announcement_in_session(db, raw.id)
        anchor_id = UUID(raw.outcome[0]["activity_id"])

    # 1. Rollback must NOT persist schedule_postponed or dispatch ActivityChanged
    with session_factory() as db:
        catalog_service.set_postponed(db, submitter, original_id, None)
        db.rollback()
    assert changed_events == []
    with session_factory() as db:
        assert (
            catalog_service.get_activity(db, original_id, viewer_user_id=None).schedule_postponed
            is False
        )

    # 2. Confirm postpone (no new date) through real M9 web form
    path = f"/confirm/{anchor_id}"
    page = client.get(path)
    assert page.status_code == 200
    token = BeautifulSoup(page.text, "html.parser").select_one('input[name="csrf_token"]')["value"]
    confirmed = client.post(path, data={"csrf_token": token, "notice_action": "postpone"})
    assert confirmed.status_code == 303

    # Fresh DB session reads schedule_postponed=True and keeps old schedule for reference
    with session_factory() as db:
        dto = catalog_service.get_activity(db, original_id, viewer_user_id=None)
        assert dto.status == ActivityStatus.PUBLISHED
        assert dto.schedule_postponed is True
        assert dto.start_at == OLD_START
        assert dto.end_at == OLD_END
        revs_after_postpone = db.scalars(
            select(ActivityRevision).where(ActivityRevision.activity_id == original_id)
        ).all()
        assert len(revs_after_postpone) == 1

    # After-commit ActivityChanged fired with START in changed_fields (Discord & Tracker trigger)
    assert len(changed_events) == 1
    assert changed_events[0].activity_id == original_id
    assert changed_events[0].significant is True
    assert ActivityField.START in changed_events[0].changed_fields

    # Web detail page shows Tạm hoãn + Chưa công bố thời gian mới + Lịch cũ
    detail = client.get(f"/activities/{original_id}")
    assert detail.status_code == 200
    assert "Tạm hoãn" in detail.text
    assert "Chưa công bố thời gian mới" in detail.text
    assert "Lịch cũ" in detail.text

    # Tracker reminder planner produces NO stale reminders for the old postponed schedule
    now_before_old = OLD_START - timedelta(days=2)
    assert (
        tracker_reminders.plan_reminders(
            dto, ParticipationStatus.PLANNED, None, now_before_old, now_before_old
        )
        == []
    )

    # 3. Idempotency: repeat M9 submit and repeat set_postponed create NO duplicate revision or event
    repeat_post = client.post(path, data={"csrf_token": token, "notice_action": "postpone"})
    assert repeat_post.status_code == 200
    assert "Đã xử lý" in repeat_post.text
    with session_factory.begin() as db:
        assert catalog_service.set_postponed(db, submitter, original_id, None) is None
    assert len(changed_events) == 1
    with session_factory() as db:
        revs_repeat = db.scalars(
            select(ActivityRevision).where(ActivityRevision.activity_id == original_id)
        ).all()
        assert len(revs_repeat) == 1

    # 4. Publishing a new schedule clears schedule_postponed and emits ActivityChanged after commit
    new_start = OLD_START + timedelta(days=7)
    new_end = OLD_END + timedelta(days=7)
    with session_factory.begin() as db:
        catalog_service.apply_user_changes(
            db,
            submitter,
            original_id,
            ActivityEdit(start_at=new_start, start_has_time=True, end_at=new_end),
            RevisionReason.SUBMITTER_EDIT,
        )
    assert len(changed_events) == 2
    with session_factory() as db:
        rescheduled = catalog_service.get_activity(db, original_id, viewer_user_id=None)
        assert rescheduled.schedule_postponed is False
        assert rescheduled.start_at == new_start
        assert rescheduled.end_at == new_end
    detail_after = client.get(f"/activities/{original_id}")
    assert detail_after.status_code == 200
    assert "Chưa công bố thời gian mới" not in detail_after.text
    new_reminders = tracker_reminders.plan_reminders(
        rescheduled, ParticipationStatus.PLANNED, None, now_before_old, now_before_old
    )
    assert any(r.type == NotificationType.REMINDER_START for r in new_reminders)

    # 4b. Saving the old schedule is a no-op. An explicit admin action can restore it.
    with session_factory.begin() as db:
        assert catalog_service.set_postponed(db, submitter, original_id, None) is not None
    with session_factory.begin() as db:
        rev_same = catalog_service.apply_user_changes(
            db,
            submitter,
            original_id,
            ActivityEdit(start_at=new_start, start_has_time=True),
            RevisionReason.SUBMITTER_EDIT,
        )
        assert rev_same is None
    admin = make_user("m6-m9-resume-admin@example.test", role="admin")
    with session_factory.begin() as db:
        still_postponed = catalog_service.get_activity(db, original_id, viewer_user_id=None)
        assert still_postponed.schedule_postponed
        restored = catalog_service.admin_catalog.resume_schedule(
            db,
            admin,
            original_id,
            ActivityEdit(),
            expected_updated_at=still_postponed.updated_at,
        )
        assert restored is not None
    with session_factory() as db:
        assert (
            catalog_service.get_activity(db, original_id, viewer_user_id=None).schedule_postponed
            is False
        )

    # 5. Cancelling a postponed activity clears schedule_postponed and emits ActivityCancelled
    with session_factory.begin() as db:
        assert catalog_service.set_postponed(db, submitter, original_id, None) is not None
    with session_factory.begin() as db:
        catalog_service.set_cancelled(db, submitter, original_id, None)
    assert len(cancelled_events) == 1
    assert cancelled_events[0].activity_id == original_id
    with session_factory() as db:
        cancelled_dto = catalog_service.get_activity(db, original_id, viewer_user_id=None)
        assert cancelled_dto.status == ActivityStatus.CANCELLED
        assert cancelled_dto.schedule_postponed is False

    # 6. Regression: ordinary unknown-time activity still renders "Chưa rõ thời gian" & plans TIME_UNKNOWN
    with session_factory.begin() as db:
        ordinary = Activity(
            title="Hoạt động thường chưa rõ giờ",
            start_at=None,
            end_at=None,
            start_has_time=False,
            status="published",
            confidence_level="high",
            created_by=submitter,
        )
        db.add(ordinary)
        db.flush()
        ordinary_id = ordinary.id
    with session_factory() as db:
        ordinary_dto = catalog_service.get_activity(db, ordinary_id, viewer_user_id=None)
        assert ordinary_dto.schedule_postponed is False
    ordinary_page = client.get(f"/activities/{ordinary_id}")
    assert ordinary_page.status_code == 200
    assert "Chưa rõ thời gian" in ordinary_page.text
    assert "Chưa công bố thời gian mới" not in ordinary_page.text
    ord_reminders = tracker_reminders.plan_reminders(
        ordinary_dto, ParticipationStatus.PLANNED, None, now_before_old, now_before_old
    )
    assert [r.type for r in ord_reminders] == [NotificationType.TIME_UNKNOWN]


def test_postponed_no_date_multi_target_only_updates_selected_activity(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """When a postpone-no-date notice matches several candidates, only the chosen one is postponed."""
    from app.modules.catalog import service as catalog_service

    email = "m6-m9-postpone-multi@example.test"
    submitter = make_user(email)
    client = login_as(email)
    extraction = ExtractionResult.model_validate_json(
        (FIXTURES / "postponed-no-date.json").read_bytes()
    )
    notice = extraction.activities[0]
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: extraction)
    url = "https://example.test/m9-postpone-multi"

    with session_factory.begin() as db:
        common = dict(
            start_at=OLD_START,
            end_at=OLD_END,
            start_has_time=True,
            canonical_url=url,
            status="published",
            confidence_level="high",
            created_by=submitter,
        )
        first = Activity(title=notice.title, **common)
        second = Activity(title="Hoạt động ứng viên thứ hai", **common)
        raw = RawAnnouncement(
            id=extraction.raw_announcement_id,
            submitted_by=submitter,
            url=url,
            input_type="url",
            fetch_status="ok",
            raw_text="Thông báo tạm hoãn chưa rõ lịch mới.",
            reference_date=date(2026, 11, 20),
            status="received",
        )
        db.add_all([raw, first, second])
        db.flush()
        first_id, second_id = first.id, second.id
        pipeline.process_raw_announcement_in_session(db, raw.id)
        anchor_id = UUID(raw.outcome[0]["activity_id"])

    chosen_id = second_id if anchor_id == first_id else first_id
    untouched_id = first_id if chosen_id == second_id else second_id

    path = f"/confirm/{anchor_id}"
    page = client.get(path)
    assert page.status_code == 200
    token = BeautifulSoup(page.text, "html.parser").select_one('input[name="csrf_token"]')["value"]
    resp = client.post(
        path,
        data={
            "csrf_token": token,
            "notice_action": "postpone",
            "notice_target_activity_id": str(chosen_id),
        },
    )
    assert resp.status_code == 303

    with session_factory() as db:
        chosen_dto = catalog_service.get_activity(db, chosen_id, viewer_user_id=None)
        untouched_dto = catalog_service.get_activity(db, untouched_id, viewer_user_id=None)
        assert chosen_dto.schedule_postponed is True
        assert chosen_dto.start_at == OLD_START
        assert untouched_dto.schedule_postponed is False
