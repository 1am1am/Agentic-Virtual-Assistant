"""Test the admin workspace through the real auth, catalog and feedback routes."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityField, ActivityStatus, FeedbackKind, FeedbackStatus
from app.contracts.events import ActivityCancelled, ActivityChanged
from app.core import events
from app.models.catalog import Activity, ActivityRevision, ActivitySession, ActivitySourceLink
from app.models.ingestion import RawAnnouncement
from app.models.notifications import Notification
from app.models.profile import Term
from app.models.tracker import Participation
from app.models.verification import ActivityFeedback, VerificationTask
from app.modules.tracker import handlers as tracker_handlers
from app.modules.verification import service as verification


def _html(response: Response) -> BeautifulSoup:
    assert response.status_code == 200, response.text[:400]
    return BeautifulSoup(response.text, "html.parser")


def _create_activity(
    owner: UUID,
    title: str,
    *,
    pending: bool = False,
    created_at: datetime = datetime(2026, 12, 2, tzinfo=UTC),
) -> Activity:
    return Activity(
        title=title,
        created_by=owner,
        location_text="Hội trường I",
        status=(ActivityStatus.PENDING_REVIEW if pending else ActivityStatus.PUBLISHED).value,
        confidence_level="high",
        created_at=created_at,
        updated_at=created_at,
        start_at=datetime(2026, 12, 21, 1, tzinfo=UTC),
        start_has_time=True,
    )


def test_queue_filters_by_source_before_paginating(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    email = "queue-admin@hcmus.edu.vn"
    make_user(email, role="admin")
    owner = make_user("queue-student@hcmus.edu.vn")
    first_day = datetime(2026, 12, 2, tzinfo=UTC)
    with session_factory.begin() as db:
        db.add_all(
            _create_activity(owner, f"Thông báo lớp {index}", pending=True) for index in range(105)
        )
        late = _create_activity(
            owner,
            "Ngày hội Robotics từ Facebook",
            pending=True,
            created_at=first_day + timedelta(days=1),
        )
        source = RawAnnouncement(
            submitted_by=owner,
            input_type="url",
            url="https://www.facebook.com/hcmus/posts/1234567",
            raw_text="Nội dung để đối chiếu tại hàng đợi.",
            fetch_status="ok",
            status="done",
            outcome=[],
            reference_date=first_day.date(),
        )
        crawler = _create_activity(owner, "Bài từ crawler không có URL", pending=True)
        crawler_source = RawAnnouncement(
            input_type="text",
            source="facebook",
            source_post_id="fixture-post",
            source_page_id="fixture-page",
            raw_text="Nội dung đi qua crawler.",
            fetch_status="not_applicable",
            status="done",
            outcome=[],
            reference_date=first_day.date(),
        )
        db.add_all([late, source, crawler, crawler_source])
        db.flush()
        db.add(
            ActivitySourceLink(activity_id=late.id, raw_announcement_id=source.id, url=source.url)
        )
        db.add(ActivitySourceLink(activity_id=crawler.id, raw_announcement_id=crawler_source.id))

    client = login_as(email)
    first = _html(client.get("/admin/moderation"))
    assert "107 bài chờ duyệt" in first.get_text(" ", strip=True)
    assert len(first.select("[data-activity-id]")) == 12
    assert late.title not in first.get_text(" ", strip=True)
    filtered = _html(client.get("/admin/moderation", params={"source": "facebook", "page": 99}))
    rows = filtered.select("[data-activity-id]")
    assert len(rows) == 2
    crawler_card = next(row for row in rows if row["data-activity-id"] == str(crawler.id))
    assert "Facebook" in crawler_card.get_text(" ", strip=True)
    assert crawler_source.raw_text in crawler_card.get_text(" ", strip=True)
    assert late.title in filtered.get_text(" ", strip=True)
    assert source.raw_text in filtered.get_text(" ", strip=True)
    assert "queue-student@hcmus.edu.vn" not in str(filtered)
    counts = _html(client.get("/admin/summary"))
    assert counts.select_one("dd").get_text(strip=True) == "107"
    assert len(counts.select(".cq-admin-inbox a")) == 4
    assert counts.select_one('a[href*="reported=true"]')


@pytest.mark.parametrize(
    ("action", "final_status"), [("approve", "published"), ("reject", "rejected")]
)
def test_bulk_moderation_checks_reviewed_versions_and_preserves_page_size(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
    action: str,
    final_status: str,
) -> None:
    email = "bulk-admin@hcmus.edu.vn"
    make_user(email, role="admin")
    owner = make_user("bulk-student@hcmus.edu.vn")
    with session_factory.begin() as db:
        stale = _create_activity(owner, "Bài sẽ được sửa", pending=True)
        current = _create_activity(owner, "Bài giữ nguyên", pending=True)
        db.add_all([stale, current])

    client = login_as(email)
    token = csrf_for(client)
    queue = "/admin/moderation"
    selection = _html(client.get(queue, params={"page_size": 24}))
    versions = {
        box["value"]: box["data-version"] for box in selection.select(".cq-bulk-item-check")
    }
    assert len(versions) == 2
    assert all(
        form.select_one('[name="page_size"]')["value"] == "24"
        for form in selection.select('main form[action^="/admin/moderation/"]')
    )
    with session_factory.begin() as db:
        revised = db.get(Activity, stale.id)
        revised.title = "Bài đã sửa"
        revised.updated_at = stale.updated_at + timedelta(seconds=1)

    data = {"csrf_token": token, "page_size": "24", "reason_preset": "duplicate"}
    bulk = f"{queue}/bulk-{action}"
    unversioned = client.post(bulk, data=data | {"activity_ids": str(current.id)})
    assert unversioned.status_code == 422

    stale_only = client.post(
        bulk,
        data=data | {"activity_ids": str(stale.id), "activity_versions": versions[str(stale.id)]},
    )
    assert stale_only.status_code == 409
    error_page = BeautifulSoup(stale_only.text, "html.parser")
    assert error_page.select_one("[data-clear-bulk-selection]")
    assert error_page.select_one("#queue-page-size option[selected]")["value"] == "24"

    activity_ids = [str(stale.id), str(current.id)]
    partial = client.post(
        bulk,
        data=data
        | {
            "activity_ids": activity_ids,
            "activity_versions": [versions[aid] for aid in activity_ids],
        },
    )
    assert partial.status_code == 303
    redirect = partial.headers["location"]
    assert parse_qs(urlsplit(redirect).query) == {
        "done": ["bulk_approved" if action == "approve" else "bulk_rejected"],
        "count": ["1"],
        "skipped": ["1"],
        "page_size": ["24"],
    }
    assert "Đã bỏ qua 1 bài" in client.get(redirect).text
    with session_factory() as db:
        assert db.get(Activity, stale.id).status == "pending_review"
        assert db.get(Activity, current.id).status == final_status

    with session_factory() as db:
        updated_version = db.get(Activity, stale.id).updated_at.isoformat()
    single = client.post(f"{queue}/{stale.id}/{action}", data=data | {"version": updated_version})
    assert single.status_code == 303
    assert parse_qs(urlsplit(single.headers["location"]).query)["page_size"] == ["24"]


def test_admin_edit_resolves_only_the_changed_field_and_allows_restore(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    monkeypatch.setenv("MODERATION_MODE", "open")
    owner = make_user("review-owner@hcmus.edu.vn")
    reporter_email = "review-reporter@hcmus.edu.vn"
    reporter = make_user(reporter_email)
    second_reporter = make_user("review-second@hcmus.edu.vn")
    admin_email = "review-admin@hcmus.edu.vn"
    admin = make_user(admin_email, role="admin")

    with session_factory.begin() as db:
        row = _create_activity(owner, "Ngày hội tình nguyện tại KHTN")
        db.add(row)
        db.flush()
        for field, suggestion in (
            (ActivityField.LOCATION, "Phòng F.102"),
            (ActivityField.TITLE, "Ngày hội Sinh viên"),
        ):
            for student_id in (reporter, second_reporter):
                verification.submit_feedback(
                    db, student_id, row.id, FeedbackKind.WRONG, field, suggestion
                )
    activity_id = row.id
    endpoint = f"/admin/activities/{activity_id}"
    student = login_as(reporter_email)
    client = login_as(admin_email)
    token = csrf_for(client)
    assert student.get(endpoint).status_code == 403
    assert (
        student.post(
            f"{endpoint}/status",
            data={
                "csrf_token": csrf_for(student),
                "version": row.updated_at.isoformat(),
                "action": "hold",
            },
        ).status_code
        == 403
    )

    listed = _html(client.get("/admin/activities?reported=true&q=tình+nguyện"))
    assert row.title in listed.get_text(" ", strip=True)
    detail = _html(client.get(endpoint))
    assert "Phòng F.102" in detail.get_text()
    assert reporter_email not in str(detail)
    assert str(reporter) not in str(detail)
    assert client.post(f"{endpoint}/edit", data={"intent": "save"}).status_code == 422

    edit = _html(client.get(f"{endpoint}/edit"))
    form = {
        control["name"]: control.get("value", control.get_text())
        for control in edit.select("main input[name], main textarea[name]")
    }
    form.update(location_text="Phòng F.102", start_at="2026-12-21 09:00")
    preview = _html(client.post(f"{endpoint}/edit", data=form | {"intent": "preview"}))
    assert "Hội trường I" in preview.select_one("main table").get_text(" ", strip=True)
    assert "Phòng F.102" in preview.select_one("main table").get_text(" ", strip=True)
    with session_factory() as db:
        assert db.get(Activity, activity_id).location_text == "Hội trường I"

    changed: list[ActivityChanged] = []
    events.subscribe(ActivityChanged, changed.append)
    saved = client.post(f"{endpoint}/edit", data=form | {"intent": "save"})
    assert saved.status_code == 303, saved.text[:400]
    assert any(
        event.activity_id == activity_id and event.actor_user_id == admin for event in changed
    )
    assert client.post(f"{endpoint}/edit", data=form | {"intent": "save"}).status_code == 409

    with session_factory() as db:
        activity = db.get(Activity, activity_id)
        assert activity.location_text == "Phòng F.102"
        assert activity.start_at == datetime(2026, 12, 21, 2, tzinfo=UTC)
        version = activity.updated_at.isoformat()
        states = dict(
            db.execute(
                select(ActivityFeedback.field, ActivityFeedback.status).where(
                    ActivityFeedback.activity_id == activity_id
                )
            ).all()
        )
        assert states == {
            ActivityField.LOCATION.value: FeedbackStatus.APPLIED.value,
            ActivityField.TITLE.value: FeedbackStatus.OPEN.value,
        }
        assert (
            db.scalar(
                select(ActivityRevision.changed_by).where(
                    ActivityRevision.activity_id == activity_id
                )
            )
            == admin
        )

    report_data = {"csrf_token": token, "version": version, "field": ActivityField.TITLE.value}
    assert client.post(f"{endpoint}/reports/keep", data=report_data).status_code == 303
    assert client.post(f"{endpoint}/reports/keep", data=report_data).status_code == 409
    assert "Đã xem và giữ nguyên" in _html(client.get(endpoint)).get_text()
    assert row.title not in _html(client.get("/admin/activities?reported=true")).get_text()
    with session_factory() as db:
        tasks = db.scalars(
            select(VerificationTask).where(VerificationTask.activity_id == activity_id)
        ).all()
        assert len(tasks) == 2
        assert all(task.status == "answered" for task in tasks)

    action_data = {"csrf_token": token, "version": version, "action": "hold"}
    assert client.post(f"{endpoint}/status", data=action_data).status_code == 422
    held = client.post(
        f"{endpoint}/status", data=action_data | {"reason": "Chờ đối chiếu với khoa"}
    )
    assert held.status_code == 303
    assert student.get(f"/activities/{activity_id}").status_code == 404
    assert row.title in _html(client.get("/admin/moderation")).get_text()
    approval_url = f"/admin/moderation/{activity_id}/approve"
    assert (
        client.post(approval_url, data={"csrf_token": token, "version": version}).status_code == 409
    )
    with session_factory() as db:
        current_version = db.get(Activity, activity_id).updated_at.isoformat()
    approved = client.post(approval_url, data={"csrf_token": token, "version": current_version})
    assert approved.status_code == 303
    assert student.get(f"/activities/{activity_id}").status_code == 200
    assert "Chờ đối chiếu với khoa" in _html(client.get(endpoint)).get_text()


def test_admin_records_official_postponement_and_cancellation(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    email = "notice-admin@hcmus.edu.vn"
    admin = make_user(email, role="admin")
    owner = make_user("notice-owner@hcmus.edu.vn")
    with session_factory.begin() as db:
        row = _create_activity(owner, "Workshop Git cho sinh viên")
        db.add(row)

    client = login_as(email)
    endpoint = f"/admin/activities/{row.id}/status"
    changed: list[ActivityChanged] = []
    cancelled: list[ActivityCancelled] = []
    events.subscribe(ActivityChanged, changed.append)
    events.subscribe(ActivityCancelled, cancelled.append)
    data = {"csrf_token": csrf_for(client), "version": row.updated_at.isoformat()}
    assert client.post(endpoint, data=data | {"action": "postpone"}).status_code == 422
    postponed = client.post(endpoint, data=data | {"action": "postpone", "official_notice": "true"})
    assert postponed.status_code == 303
    assert any(event.activity_id == row.id and event.actor_user_id == admin for event in changed)
    with session_factory() as db:
        activity = db.get(Activity, row.id)
        assert activity.schedule_postponed
        data["version"] = activity.updated_at.isoformat()
    cancelled_response = client.post(
        endpoint, data=data | {"action": "cancel", "official_notice": "true"}
    )
    assert cancelled_response.status_code == 303
    assert any(event.activity_id == row.id and event.actor_user_id == admin for event in cancelled)
    with session_factory() as db:
        assert db.get(Activity, row.id).status == ActivityStatus.CANCELLED.value


@pytest.mark.parametrize("action", ["resume", "reschedule"])
def test_admin_can_publish_postponed_schedule(
    session_factory,
    make_user,
    login_as,
    csrf_for,
    action,
) -> None:
    email = "resume-admin@hcmus.edu.vn"
    admin_id = make_user(email, role="admin")
    owner_id = make_user("resume-owner@hcmus.edu.vn")
    with session_factory.begin() as db:
        activity = _create_activity(owner_id, "Tham quan trung tâm dữ liệu")
        activity.schedule_postponed = True
        activity.end_at = activity.start_at + timedelta(hours=2)
        activity.field_sources = {"start": "ai", "end": "user"}
        db.add(activity)
        db.flush()
        session = ActivitySession(
            activity_id=activity.id,
            position=0,
            label="Tham quan",
            start_at=activity.start_at + timedelta(minutes=30),
            start_has_time=True,
            end_at=activity.end_at,
            location_text="Phòng B",
        )
        db.add(session)
    path = f"/admin/activities/{activity.id}"
    client = login_as(email)
    page = _html(client.get(path))
    assert (
        page.select_one('#notice-action option[value="resume"]').text
        == "Gỡ hoãn và dùng lịch đang lưu"
    )
    when = page.select_one(".cq-admin-when").get_text(" ", strip=True)
    assert when.count("21/12/2026") == 1
    assert "08:00–10:00" in when
    assert "21/12/2026" in page.select_one('[data-for-action="resume"]').text
    assert "Tham quan" in page.select_one('[data-for-action="resume"]').text
    data = {
        "csrf_token": csrf_for(client),
        "version": activity.updated_at.isoformat(),
        "action": action,
    }
    subscription: list[ActivityChanged] = []
    events.subscribe(ActivityChanged, subscription.append)

    if action == "reschedule":
        data |= {
            "official_notice": "true",
            "start_at": "2026-12-24 13:30",
            "end_at": "2026-12-24 10:00",
            "session_start": ["2026-12-24 14:00"],
            "session_end": ["2026-12-24 15:00"],
        }
        invalid = client.post(f"{path}/status", data=data)
        assert invalid.status_code == 422
        html = BeautifulSoup(invalid.text, "html.parser")
        assert html.select_one("dialog[data-reopen]")
        assert html.select_one('#notice-end[aria-invalid="true"]')["value"] == data["end_at"]
        assert html.select_one('[name="session_start"]')["value"] == data["session_start"][0]
        assert not subscription
        data["end_at"] = "2026-12-24 16:00"

    student = login_as("resume-owner@hcmus.edu.vn")
    denied = student.post(f"{path}/status", data=data | {"csrf_token": csrf_for(student)})
    assert denied.status_code == 403

    concurrent_version = activity.updated_at + timedelta(seconds=1)
    with session_factory.begin() as db:
        db.get(Activity, activity.id).updated_at = concurrent_version
    assert client.post(f"{path}/status", data=data).status_code == 409
    with session_factory() as db:
        assert db.get(Activity, activity.id).schedule_postponed
    assert not subscription

    data["version"] = concurrent_version.isoformat()
    saved = client.post(f"{path}/status", data=data)
    assert saved.status_code == 303, saved.text[:500]
    assert client.post(f"{path}/status", data=data).status_code == 409
    assert len(subscription) == 1
    event = subscription[0]
    assert (
        event.actor_user_id == admin_id and event.significant and event.activity_id == activity.id
    )
    assert ActivityField.START in event.changed_fields

    with session_factory() as db:
        current = db.get(Activity, activity.id)
        current_session = db.get(ActivitySession, session.id)
        revision = db.get(ActivityRevision, event.revision_id)
        assert not current.schedule_postponed and current.status == ActivityStatus.PUBLISHED.value
        assert revision.changed_by == admin_id and "Đã gỡ hoãn" in revision.change_summary
        assert current_session.label == "Tham quan" and current_session.location_text == "Phòng B"
        if action == "reschedule":
            assert current.start_at == datetime(2026, 12, 24, 6, 30, tzinfo=UTC)
            assert current.end_at == datetime(2026, 12, 24, 9, tzinfo=UTC)
            assert current_session.start_at == datetime(2026, 12, 24, 7, tzinfo=UTC)
            assert current_session.end_at == datetime(2026, 12, 24, 8, tzinfo=UTC)
        else:
            assert (current.start_at, current.end_at) == (activity.start_at, activity.end_at)
            assert current.field_sources == activity.field_sources
            assert (current_session.start_at, current_session.end_at) == (
                session.start_at,
                session.end_at,
            )


@pytest.mark.parametrize("view", ["detail", "compact"])
def test_reject_dialog_keeps_reason_on_validation_error(
    session_factory,
    make_user,
    login_as,
    csrf_for,
    view,
) -> None:
    email = "reject-admin@hcmus.edu.vn"
    make_user(email, role="admin")
    owner = make_user("reject-owner@hcmus.edu.vn")
    with session_factory.begin() as db:
        activity = _create_activity(owner, "Workshop cần đối chiếu nguồn", pending=True)
        db.add(activity)
    client = login_as(email)
    page = _html(client.get("/admin/moderation", params={"view": view}))
    dialog_id = f"reject-{activity.id}"
    trigger = page.select_one(f'button[data-admin-dialog="{dialog_id}"]')
    dialog = page.select_one(f"main > dialog#{dialog_id}")
    assert trigger["aria-controls"] == dialog_id and trigger["type"] == "button"
    assert dialog.select_one("[name=view]")["value"] == view
    assert dialog.select_one("form.cq-admin-reject-form")["action"].endswith("/reject")
    assert not page.select_one("table dialog, .cq-admin-card-actions dialog")
    url = f"/admin/moderation/{activity.id}/reject"
    data = {
        "version": activity.updated_at.isoformat(),
        "csrf_token": csrf_for(client),
        "reason_preset": "other",
        "reason_vi": "Thiếu",
        "view": view,
    }
    invalid = client.post(url, data=data)
    assert invalid.status_code == 422
    html = BeautifulSoup(invalid.text, "html.parser")
    dialog = html.select_one(f"dialog#{dialog_id}[data-reopen]")
    assert dialog.select_one('option[value="other"][selected]')
    assert dialog.select_one('input[name="reason_vi"][aria-invalid="true"]')["value"] == "Thiếu"

    concurrent_version = activity.updated_at + timedelta(seconds=1)
    with session_factory.begin() as db:
        db.get(Activity, activity.id).updated_at = concurrent_version
    conflict = client.post(url, data=data)
    assert conflict.status_code == 409
    assert not BeautifulSoup(conflict.text, "html.parser").select_one("dialog[data-reopen]")
    data["version"] = concurrent_version.isoformat()
    assert (
        client.post(url, data=data | {"reason_vi": "Thiếu xác nhận từ đơn vị tổ chức."}).status_code
        == 303
    )
    with session_factory() as db:
        assert db.get(Activity, activity.id).status == ActivityStatus.REJECTED.value


def test_admin_sets_drl_category_points_and_format(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    from app.modules.verification import admin_web
    from tests.unit.verification.test_admin_drl_edit import regulation

    monkeypatch.setattr(admin_web, "active_regulation", lambda db: regulation())
    owner = make_user("drl-owner@hcmus.edu.vn")
    admin_email = "drl-admin@hcmus.edu.vn"
    make_user(admin_email, role="admin")
    with session_factory.begin() as db:
        row = _create_activity(owner, "Ngày hội hiến máu", pending=True)
        db.add(row)
    endpoint = f"/admin/activities/{row.id}"
    client = login_as(admin_email)

    edit = _html(client.get(f"{endpoint}/edit"))
    options = [o["value"] for o in edit.select("select[name=drl_category] option")]
    assert options == ["", "C1", "C2", "C3", "C4", "C5"]
    form = {
        control["name"]: control.get("value", control.get_text())
        for control in edit.select("main input[name], main textarea[name]")
    }
    form.update(drl_category="C5", drl_points_min="12", format="hybrid", online_platform="Zoom")

    refused = client.post(f"{endpoint}/edit", data=form | {"intent": "preview"})
    assert refused.status_code == 422
    assert "từ 0 đến 10" in refused.text

    form["drl_points_min"] = "3"
    preview = _html(client.post(f"{endpoint}/edit", data=form | {"intent": "preview"}))
    table = preview.select_one("main table").get_text(" ", strip=True)
    assert "C5 – Nhóm C5: 3 điểm" in table
    assert "Kết hợp" in table

    saved = client.post(f"{endpoint}/edit", data=form | {"intent": "save"})
    assert saved.status_code == 303, saved.text[:400]
    with session_factory() as db:
        activity = db.get(Activity, row.id)
        assert activity.format == "hybrid"
        assert activity.online_platform == "Zoom"
        [claim] = activity.explicit_drl
        assert (claim["category_text"], claim["points_min"], claim["points_max"]) == ("C5", 3, 3)
        assert claim["excerpt"].startswith(admin_web.ADMIN_DRL_EXCERPT_PREFIX)
        assert activity.field_sources[ActivityField.EXPLICIT_DRL.value] == "user"

    again = _html(client.get(f"{endpoint}/edit"))
    assert again.select_one("select[name=drl_category] option[selected]")["value"] == "C5"
    assert again.select_one("input[name=drl_points_min]")["value"] == "3"


def test_admin_manages_activity_from_public_detail(
    session_factory,
    make_user,
    login_as,
    csrf_for,
    make_client,
    monkeypatch,
) -> None:
    admin_id = make_user("direct-admin@hcmus.edu.vn", role="admin")
    student_id = make_user("direct-student@hcmus.edu.vn")
    with session_factory.begin() as db:
        activity = _create_activity(student_id, "Workshop chỉnh từ bài đăng", pending=True)
        db.add(activity)
        db.flush()

    public = f"/activities/{activity.id}"
    admin_url = f"/admin/activities/{activity.id}"
    admin = login_as("direct-admin@hcmus.edu.vn")
    student = login_as("direct-student@hcmus.edu.vn")
    guest = make_client()
    assert guest.get(public).status_code == 404
    assert not _html(student.get(public)).select_one(".cq-activity-admin")
    page = _html(admin.get(public))
    approve = page.select_one('#activity-status option[value="approve"]')
    assert approve is not None
    assert not page.select_one('#activity-status option[value="hold"]')
    assert page.select_one('a[role="button"][href$="/edit?from_public=true"]')

    values = {
        "csrf_token": csrf_for(admin),
        "version": activity.updated_at.isoformat(),
        "from_public": "true",
    }
    approved = admin.post(f"{admin_url}/status", data=values | {"action": "approve"})
    assert approved.status_code == 303
    assert approved.headers["location"] == f"{public}?admin_done=approved"
    assert not _html(guest.get(public)).select_one(".cq-activity-admin")
    assert not _html(student.get(public)).select_one("#activity-delete")

    edit_html = _html(admin.get(f"{admin_url}/edit?from_public=true"))
    values["version"] = edit_html.select_one('input[name="version"]')["value"]
    assert edit_html.select_one('input[name="from_public"]')["value"] == "true"
    edited = admin.post(
        f"{admin_url}/edit",
        data=values
        | {"intent": "save", "title": "Workshop đã sửa", "location_text": "Hội trường I"},
    )
    assert edited.status_code == 303 and edited.headers["location"] == f"{public}?admin_done=saved"
    page = _html(admin.get(edited.headers["location"]))
    assert page.h1.get_text() == "Workshop đã sửa"
    assert "Đã lưu chỉnh sửa" in page.get_text()
    form = page.select_one("#activity-delete form")
    warning = page.select_one("#activity-delete-description").get_text()
    assert "đã lên kế hoạch hoặc đăng ký" in warning and "Google Calendar" in warning
    assert form["action"] == f"{admin_url}/delete"

    deletion = values | {"reason": "Bài đăng thử nghiệm"}
    assert admin.post(form["action"], data=deletion).status_code == 409
    deletion["version"] = form.select_one('input[name="version"]')["value"]
    assert (
        student.post(form["action"], data=deletion | {"csrf_token": csrf_for(student)}).status_code
        == 403
    )
    missing_csrf = {key: value for key, value in deletion.items() if key != "csrf_token"}
    assert admin.post(form["action"], data=missing_csrf).status_code == 422
    invalid = admin.post(form["action"], data=deletion | {"reason": " "})
    assert invalid.status_code == 422
    assert BeautifulSoup(invalid.text, "html.parser").select_one(
        '#activity-delete[data-reopen] [aria-invalid="true"]'
    )
    assert guest.get(public).status_code == 200

    with session_factory.begin() as db:
        term = Term(
            code="2026-2027-HK1",
            name="Học kỳ 1",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 1, 31),
            is_current=True,
        )
        db.add(term)
        db.flush()
        participation = Participation(
            user_id=student_id,
            activity_id=activity.id,
            term_id=term.id,
            status="planned",
            role="participant",
        )
        db.add(participation)

    removed: list[tuple[UUID, UUID]] = []
    reminders: list[tuple[UUID, UUID]] = []
    monkeypatch.setattr(
        tracker_handlers.integrations,
        "queue_calendar_removal",
        lambda db, user_id, activity_id: removed.append((user_id, activity_id)),
    )
    monkeypatch.setattr(
        tracker_handlers.integrations,
        "reconcile_reminders",
        lambda db, user_id, activity_id, specs: reminders.append((user_id, activity_id)),
    )

    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    deleted = admin.post(form["action"], data=deletion)
    assert deleted.status_code == 303
    assert "Đã xóa bài khỏi danh mục" in admin.get(deleted.headers["location"]).text
    assert guest.get(public).status_code == 404
    assert student.get(public).status_code == 404
    assert not _html(guest.get("/activities?status=all&include_past=true")).select_one(
        f'[data-activity-id="{activity.id}"]'
    )
    assert removed == reminders == [(student_id, activity.id)]
    assert admin.post(form["action"], data=deletion).status_code == 409
    inbox = _html(student.get("/notifications"))
    notice = next(
        item
        for item in inbox.select("[data-notification-id]")
        if "Đã gỡ bài đăng" in item.get_text()
    )
    assert "Workshop đã sửa" in notice.get_text()
    assert "Bài đăng thử nghiệm" not in notice.get_text()
    assert not notice.select_one(f'a[href*="{activity.id}"]')
    assert not inbox.select_one(f'a[href="{public}"]')
    history = _html(admin.get(admin_url))
    assert "Quản trị viên xóa bài: Bài đăng thử nghiệm" in history.get_text()
    assert str(admin_id)[:8] in history.get_text()
    assert not history.select_one("#activity-delete")
    with session_factory() as db:
        assert db.get(Activity, activity.id).status == ActivityStatus.REJECTED.value
        assert db.get(Participation, participation.id).status == "planned"
        notices = db.scalars(
            select(Notification).where(
                Notification.activity_id == activity.id, Notification.type == "activity_changed"
            )
        ).all()
        assert len(notices) == 1 and notices[0].user_id == student_id
