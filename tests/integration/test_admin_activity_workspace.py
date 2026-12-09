"""Test the admin workspace through the real auth, catalog and feedback routes."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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
from app.models.catalog import Activity, ActivityRevision, ActivitySourceLink
from app.models.ingestion import RawAnnouncement
from app.models.verification import ActivityFeedback, VerificationTask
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
