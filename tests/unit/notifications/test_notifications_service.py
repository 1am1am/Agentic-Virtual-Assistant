"""Unit tests for T4.6 notifications service and scheduled delivery job.

Uses an in-memory SQLite copy of the ``notifications`` table (with JSON variant for
JSONB and stripped cross-table FKs) to exercise real SQL queries, unique dedupe_key
constraints, frozen clock delivery, start-up catch-up, cancellation and ownership.

Owner: M4 | Status: implemented
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import JSON, MetaData, Table, create_engine, select
from sqlalchemy.orm import Session

from app.contracts.enums import ActivityField, NotificationType
from app.contracts.notifications import NotificationPayload
from app.core.errors import NotFoundError, ValidationError
from app.models.notifications import Notification
from app.modules.notifications import delivery, service


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    monkeypatch.setattr(
        Notification.__table__.c.payload,
        "type",
        Notification.__table__.c.payload.type.with_variant(JSON(), "sqlite"),
    )
    metadata = MetaData()
    columns = [
        col._copy()  # noqa: SLF001
        for col in Notification.__table__.columns
    ]
    for col in columns:
        col.foreign_keys.clear()
        if col.name == "payload":
            col.type = JSON()
            col.server_default = None
    Table(Notification.__table__.name, metadata, *columns)
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def test_dedupe_keys_match_contract_table_for_all_six_types() -> None:
    uid, aid, sid, rid, tid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    due = datetime(2026, 11, 23, 14, 30, tzinfo=UTC)

    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.REMINDER_DEADLINE,
            activity_id=aid,
            payload=NotificationPayload(),
            due_at=due,
        )
        == f"reminder_deadline:{uid}:{aid}:20261123T1430Z"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.REMINDER_START,
            activity_id=aid,
            payload=NotificationPayload(session_id=sid),
            due_at=due,
        )
        == f"reminder_start:{uid}:{aid}:{sid}:20261123T1430Z"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.REMINDER_START,
            activity_id=aid,
            payload=NotificationPayload(session_id=None),
            due_at=due,
        )
        == f"reminder_start:{uid}:{aid}:activity:20261123T1430Z"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.TIME_UNKNOWN,
            activity_id=aid,
            payload=NotificationPayload(),
            due_at=None,
        )
        == f"time_unknown:{uid}:{aid}"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.ACTIVITY_CHANGED,
            activity_id=aid,
            payload=NotificationPayload(revision_id=rid),
            due_at=None,
        )
        == f"activity_changed:{uid}:{rid}"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.VERIFICATION_NEEDED,
            activity_id=aid,
            payload=NotificationPayload(task_id=tid),
            due_at=None,
        )
        == f"verification_needed:{tid}"
    )
    assert (
        service._build_dedupe_key(
            user_id=uid,
            type=NotificationType.REPORT_RECEIVED,
            activity_id=aid,
            payload=NotificationPayload(task_id=tid, field=ActivityField.START),
            due_at=None,
        )
        == f"report_received:{uid}:{aid}:start"
    )


def test_notify_rejects_missing_required_payload_ids_or_naive_datetimes(db: Session) -> None:
    uid, aid = uuid4(), uuid4()

    with pytest.raises(ValidationError):
        service.notify(
            db,
            uid,
            NotificationType.ACTIVITY_CHANGED,
            aid,
            "Thay đổi",
            "Thiếu revision_id",
            payload=NotificationPayload(),
        )

    with pytest.raises(ValidationError):
        service.notify(
            db,
            uid,
            NotificationType.VERIFICATION_NEEDED,
            aid,
            "Cần xác nhận",
            "Thiếu task_id",
            payload=NotificationPayload(),
        )

    with pytest.raises(ValidationError):
        service.notify(
            db,
            uid,
            NotificationType.REPORT_RECEIVED,
            aid,
            "Có báo sai",
            "Thiếu field",
            payload=NotificationPayload(task_id=uuid4()),
        )

    with pytest.raises(ValidationError):
        service.notify(
            db,
            uid,
            NotificationType.REMINDER_DEADLINE,
            aid,
            "Nhắc hạn",
            "Thiếu due_at",
            payload=NotificationPayload(),
            due_at=None,
        )

    with pytest.raises(ValidationError):
        service.notify(
            db,
            uid,
            NotificationType.REMINDER_DEADLINE,
            aid,
            "Nhắc hạn",
            "Naive due_at",
            payload=NotificationPayload(),
            due_at=datetime(2026, 11, 25, 10, 0),  # naive
        )


def test_notify_deduplicates_silently_and_immediate_delivery(db: Session, freeze_now) -> None:
    freeze_now("2026-11-23T09:00:00+07:00")
    uid, aid, tid = uuid4(), uuid4(), uuid4()

    service.notify(
        db,
        uid,
        NotificationType.VERIFICATION_NEEDED,
        aid,
        "Cần kiểm tra thông tin",
        "Vui lòng xác nhận thời gian hoạt động.",
        payload=NotificationPayload(task_id=tid, link=f"/confirm/{aid}"),
        due_at=None,
    )
    # Exact duplicate is a silent no-op
    service.notify(
        db,
        uid,
        NotificationType.VERIFICATION_NEEDED,
        aid,
        "Cần kiểm tra thông tin (trùng)",
        "Không được ghi thêm.",
        payload=NotificationPayload(task_id=tid, link=f"/confirm/{aid}"),
        due_at=None,
    )

    items = service.list_notifications(db, uid)
    assert len(items) == 1
    assert items[0].title_vi == "Cần kiểm tra thông tin"
    assert items[0].read is False
    assert service.unread_count(db, uid) == 1


def test_due_delivery_startup_catchup_and_stale_reminder_cancellation(
    db: Session, freeze_now
) -> None:
    t0 = freeze_now("2026-11-23T08:00:00+00:00")
    uid, aid1, aid2, aid3 = uuid4(), uuid4(), uuid4(), uuid4()

    # 1. Reminder due at 09:00, activity ended at 09:30 -> stale when app starts at 10:00
    service.notify(
        db,
        uid,
        NotificationType.REMINDER_START,
        aid1,
        "Sắp bắt đầu (đã qua)",
        "Hoạt động đã kết thúc trước khi mở app.",
        payload=NotificationPayload(activity_end_at=t0 + timedelta(hours=1, minutes=30)),
        due_at=t0 + timedelta(hours=1),
    )
    # 2. Reminder due at 09:00, activity ends at 12:00 -> still relevant at 10:00
    service.notify(
        db,
        uid,
        NotificationType.REMINDER_DEADLINE,
        aid2,
        "Sắp hết hạn đăng ký",
        "Hạn đăng ký còn 2 giờ.",
        payload=NotificationPayload(activity_end_at=t0 + timedelta(hours=4)),
        due_at=t0 + timedelta(hours=1),
    )
    # 3. Future reminder due at 11:00 -> not due yet at 10:00
    service.notify(
        db,
        uid,
        NotificationType.REMINDER_START,
        aid3,
        "Nhắc tương lai",
        "Chưa tới giờ gửi.",
        payload=NotificationPayload(activity_end_at=t0 + timedelta(hours=5)),
        due_at=t0 + timedelta(hours=3),
    )

    # Before due time: nothing delivered yet
    assert service.list_notifications(db, uid) == []
    assert service.unread_count(db, uid) == 0

    # App starts at 10:00 (t0 + 2h): cancels #1, delivers #2, leaves #3 pending
    t_startup = t0 + timedelta(hours=2)
    delivered_first = delivery.deliver_due_notifications_in_session(db, t_startup, startup=True)
    assert delivered_first == 1

    # Start-up catch-up delivers once: repeating at same timestamp delivers 0
    delivered_repeat = delivery.deliver_due_notifications_in_session(db, t_startup, startup=True)
    assert delivered_repeat == 0

    visible = service.list_notifications(db, uid)
    assert [n.title_vi for n in visible] == ["Sắp hết hạn đăng ký"]

    # Verify #1 was cancelled in DB
    rows = db.scalars(select(Notification).where(Notification.activity_id == aid1)).all()
    assert len(rows) == 1 and rows[0].cancelled is True and rows[0].delivered_at is None

    # At 11:00 (t0 + 3h), #3 becomes due and is delivered
    delivered_later = delivery.deliver_due_notifications_in_session(
        db, t0 + timedelta(hours=3), startup=False
    )
    assert delivered_later == 1
    assert service.unread_count(db, uid) == 2


def test_cancel_pending_only_cancels_matching_undelivered_notifications(
    db: Session, freeze_now
) -> None:
    t0 = freeze_now("2026-11-23T08:00:00+00:00")
    uid, other_uid, aid = uuid4(), uuid4(), uuid4()

    # Pending reminder for uid
    service.notify(
        db,
        uid,
        NotificationType.REMINDER_START,
        aid,
        "Nhắc bắt đầu",
        "Chưa giao",
        payload=NotificationPayload(),
        due_at=t0 + timedelta(hours=2),
    )
    # Already delivered notification for uid + aid
    service.notify(
        db,
        uid,
        NotificationType.TIME_UNKNOWN,
        aid,
        "Chưa rõ giờ",
        "Đã giao ngay",
        payload=NotificationPayload(),
        due_at=None,
    )
    # Pending reminder for another user on same activity
    service.notify(
        db,
        other_uid,
        NotificationType.REMINDER_START,
        aid,
        "Nhắc user khác",
        "Không được hủy",
        payload=NotificationPayload(),
        due_at=t0 + timedelta(hours=2),
    )

    cancelled = service.cancel_pending(
        db,
        uid,
        aid,
        [NotificationType.REMINDER_START, NotificationType.TIME_UNKNOWN],
    )
    assert cancelled == 1

    # Deliver at t0 + 3h: uid gets 0 new (cancelled), other_uid gets 1
    assert delivery.deliver_due_notifications_in_session(db, t0 + timedelta(hours=3)) == 1
    assert len(service.list_notifications(db, uid)) == 1
    assert len(service.list_notifications(db, other_uid)) == 1


def test_mark_read_mark_all_read_and_ownership_isolation(db: Session, freeze_now) -> None:
    freeze_now("2026-11-23T10:00:00+07:00")
    user_a, user_b, aid = uuid4(), uuid4(), uuid4()

    service.notify(
        db,
        user_a,
        NotificationType.ACTIVITY_CHANGED,
        aid,
        "Cập nhật 1",
        "Đổi phòng học",
        payload=NotificationPayload(revision_id=uuid4()),
    )
    service.notify(
        db,
        user_a,
        NotificationType.ACTIVITY_CHANGED,
        aid,
        "Cập nhật 2",
        "Đổi giờ bắt đầu",
        payload=NotificationPayload(revision_id=uuid4()),
    )
    service.notify(
        db,
        user_b,
        NotificationType.ACTIVITY_CHANGED,
        aid,
        "Thông báo của B",
        "Riêng tư",
        payload=NotificationPayload(revision_id=uuid4()),
    )

    a_items = service.list_notifications(db, user_a)
    b_items = service.list_notifications(db, user_b)
    assert len(a_items) == 2 and len(b_items) == 1

    # User A cannot mark User B's notification as read -> NotFoundError (404)
    with pytest.raises(NotFoundError):
        service.mark_read(db, user_a, b_items[0].id)

    # Mark one of A's notifications read
    service.mark_read(db, user_a, a_items[0].id)
    assert service.unread_count(db, user_a) == 1
    assert len(service.list_notifications(db, user_a, unread_only=True)) == 1

    # Mark all remaining for A as read; B unaffected
    service.mark_all_read(db, user_a)
    assert service.unread_count(db, user_a) == 0
    assert service.unread_count(db, user_b) == 1


def test_service_reexports_deliver_due_notifications_for_app_jobs() -> None:
    assert service.deliver_due_notifications is delivery.deliver_due_notifications


def test_dismiss_verification_notifications_removes_closed_tasks_and_keeps_open_and_others(
    db: Session, freeze_now
) -> None:
    freeze_now("2026-11-23T11:00:00+07:00")
    user_a, user_b = uuid4(), uuid4()
    aid_closed, aid_open = uuid4(), uuid4()
    task_dup, task_uncertain, task_open, task_other_user = uuid4(), uuid4(), uuid4(), uuid4()

    # Two tasks closed together for one confirmation form
    for tid in (task_dup, task_uncertain):
        service.notify(
            db,
            user_a,
            NotificationType.VERIFICATION_NEEDED,
            aid_closed,
            "Cần xác nhận",
            "Kiểm tra hoạt động.",
            payload=NotificationPayload(task_id=tid, link=f"/confirm/{aid_closed}"),
        )
    # Another open verification task for user_a
    service.notify(
        db,
        user_a,
        NotificationType.VERIFICATION_NEEDED,
        aid_open,
        "Yêu cầu khác đang mở",
        "Vẫn phải hiện.",
        payload=NotificationPayload(task_id=task_open, link=f"/confirm/{aid_open}"),
    )
    # A non-verification notification for user_a
    service.notify(
        db,
        user_a,
        NotificationType.ACTIVITY_CHANGED,
        aid_closed,
        "Hoạt động thay đổi",
        "Đổi địa điểm.",
        payload=NotificationPayload(revision_id=uuid4()),
    )
    # Another user's verification notification
    service.notify(
        db,
        user_b,
        NotificationType.VERIFICATION_NEEDED,
        aid_closed,
        "Của user B",
        "Không được xóa.",
        payload=NotificationPayload(task_id=task_other_user, link=f"/confirm/{aid_closed}"),
    )

    assert service.unread_count(db, user_a) == 4
    assert len(service.list_notifications(db, user_a)) == 4

    # Dismissing both closed task_ids removes them from list and bell count
    dismissed = service.dismiss_verification_notifications(db, user_a, [task_dup, task_uncertain])
    assert dismissed == 2
    assert service.unread_count(db, user_a) == 2
    remaining_a = service.list_notifications(db, user_a)
    assert len(remaining_a) == 2
    remaining_task_ids = {n.payload.task_id for n in remaining_a}
    assert task_open in remaining_task_ids
    assert task_dup not in remaining_task_ids
    assert task_uncertain not in remaining_task_ids

    # User B's notification is untouched, and dismissing user_b's task as user_a is a no-op
    assert service.dismiss_verification_notifications(db, user_a, [task_other_user]) == 0
    assert service.unread_count(db, user_b) == 1
