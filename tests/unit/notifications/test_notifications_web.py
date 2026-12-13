"""Route, partial, ownership and XSS tests for T4.6 notifications web UI.

Owner: M4 | Status: implemented
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, MetaData, Table, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.contracts.common import CurrentUser
from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationPayload
from app.core.deps import get_db, require_user
from app.core.middleware import register_error_handlers
from app.models.notifications import Notification
from app.modules.notifications import service, web


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    monkeypatch.setattr(web.catalog, "get_activities", lambda db, ids: [])
    monkeypatch.setattr(
        Notification.__table__.c.payload,
        "type",
        Notification.__table__.c.payload.type.with_variant(JSON(), "sqlite"),
    )
    metadata = MetaData()
    columns = [col._copy() for col in Notification.__table__.columns]  # noqa: SLF001
    for col in columns:
        col.foreign_keys.clear()
        if col.name == "payload":
            col.type = JSON()
            col.server_default = None
    Table(Notification.__table__.name, metadata, *columns)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _make_client(db: Session, user: CurrentUser) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(web.router)
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_notifications_page_bell_and_mark_read_flow(db: Session, freeze_now) -> None:
    freeze_now("2026-11-23T15:00:00+07:00")
    user_a = CurrentUser(id=uuid4(), email="a@hcmus.edu.vn", display_name="SV A")
    user_b = CurrentUser(id=uuid4(), email="b@hcmus.edu.vn", display_name="SV B")
    aid = uuid4()

    service.notify(
        db,
        user_a.id,
        NotificationType.VERIFICATION_NEEDED,
        aid,
        "Cần xác nhận hoạt động",
        "AI chưa chắc chắn địa điểm.",
        payload=NotificationPayload(task_id=uuid4(), link=f"/confirm/{aid}"),
    )
    service.notify(
        db,
        user_b.id,
        NotificationType.ACTIVITY_CHANGED,
        aid,
        "Thông báo riêng của B",
        "Nội dung bí mật của B",
        payload=NotificationPayload(revision_id=uuid4()),
    )

    client_a = _make_client(db, user_a)

    # Bell partial shows 1 unread and polls every 60s
    bell_resp = client_a.get("/partials/bell")
    assert bell_resp.status_code == 200
    assert 'hx-get="/partials/bell"' in bell_resp.text
    assert "every 60s" in bell_resp.text
    assert 'data-unread-count="1"' in bell_resp.text

    preview = client_a.get("/partials/notifications/recent")
    assert preview.status_code == 200
    assert "Cần xác nhận hoạt động" in preview.text
    assert "Thông báo riêng của B" not in preview.text
    assert 'href="/notifications#notice-' in preview.text
    assert service.unread_count(db, user_a.id) == 1

    # List page shows A's notification, link, and never leaks B's
    list_resp = client_a.get("/notifications")
    assert list_resp.status_code == 200
    assert "Cần xác nhận hoạt động" in list_resp.text
    assert f"/confirm/{aid}" in list_resp.text
    assert "Thông báo riêng của B" not in list_resp.text

    # Accessing B's notification returns 404
    b_notif = service.list_notifications(db, user_b.id)[0]
    forbidden_resp = client_a.post(f"/notifications/{b_notif.id}/read")
    assert forbidden_resp.status_code == 404

    # HTMX mark read updates state and sets HX-Trigger
    a_notif = service.list_notifications(db, user_a.id)[0]
    read_resp = client_a.post(
        f"/notifications/{a_notif.id}/read",
        headers={"HX-Request": "true"},
    )
    assert read_resp.status_code == 200
    assert read_resp.headers.get("HX-Trigger") == "notificationsChanged"
    assert service.unread_count(db, user_a.id) == 0

    # Empty unread filter shows clear next-step guidance
    unread_resp = client_a.get("/notifications?unread_only=true")
    assert unread_resp.status_code == 200
    assert "Không có thông báo chưa đọc" in unread_resp.text


def test_unread_filter_survives_mark_read_on_older_page(db, freeze_now):
    freeze_now()
    user = CurrentUser(id=uuid4(), email="a@hcmus.edu.vn", display_name="SV A")
    for index in range(33):
        service.notify(
            db,
            user.id,
            NotificationType.ACTIVITY_CHANGED,
            uuid4(),
            str(index),
            "Cập nhật",
            payload=NotificationPayload(revision_id=uuid4()),
        )
    client = _make_client(db, user)
    first = BeautifulSoup(client.get("/notifications?unread_only=true").text, "html.parser")
    older = first.find("a", string="Thông báo cũ hơn")["href"]
    second = BeautifulSoup(client.get(older).text, "html.parser")

    def ids(page):
        return {a["data-notification-id"] for a in page.select("article[data-notification-id]")}

    assert len(ids(first)) == 30 and len(ids(second)) == 3
    assert not ids(first) & ids(second)
    form = second.select_one("article form")
    target = form["action"]
    response = client.post(target, headers={"HX-Request": "true"})
    fragment = BeautifulSoup(response.text, "html.parser")
    assert fragment.select_one('a[aria-current="page"]').get_text(strip=True) == "Chưa đọc"
    assert len(ids(fragment)) == 2
    regular = client.post(target, follow_redirects=False)
    assert regular.headers["location"] == older


def test_mark_all_read_route_and_xss_protection(db: Session, freeze_now) -> None:
    freeze_now("2026-11-23T16:00:00+07:00")
    user = CurrentUser(id=uuid4(), email="a@hcmus.edu.vn", display_name="SV A")
    xss = "<script>alert(1)</script>"

    service.notify(
        db,
        user.id,
        NotificationType.ACTIVITY_CHANGED,
        uuid4(),
        f"Tiêu đề {xss}",
        f"Nội dung {xss}",
        payload=NotificationPayload(revision_id=uuid4(), link="javascript:alert(1)"),
    )

    client = _make_client(db, user)
    resp = client.get("/notifications")
    assert resp.status_code == 200
    assert xss not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text
    assert "javascript:alert(1)" not in resp.text

    preview = client.get("/partials/notifications/recent")
    assert xss not in preview.text
    assert "&lt;script&gt;" in preview.text

    # Regular POST redirects 303 and marks all read
    post_resp = client.post("/notifications/read-all", follow_redirects=False)
    assert post_resp.status_code == 303
    assert post_resp.headers["location"] == "/notifications"
    assert service.unread_count(db, user.id) == 0
