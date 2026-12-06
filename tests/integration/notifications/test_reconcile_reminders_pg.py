"""PostgreSQL integration tests for M4 ``reconcile_reminders`` (advisory locks, FOR UPDATE, races).

Owner: M4 | Layer: test
Exercises real PostgreSQL transactions, unique ``dedupe_key`` constraints, ``pg_advisory_xact_lock``,
concurrent reconciliation calls, concurrent delivery vs reconciliation, and transaction rollback.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationPayload
from app.models.catalog import Activity
from app.models.notifications import Notification
from app.models.platform import User
from app.modules.notifications import delivery, service


def _seed_user_and_activity(session_factory: sessionmaker[Session]) -> tuple[UUID, UUID]:
    with session_factory() as db:
        user = User(
            email=f"m4-reconcile-{uuid4().hex[:8]}@campusquest.test",
            password_hash="not-a-real-hash",
            display_name="Sinh viên M4",
        )
        activity = Activity(
            title="Hoạt động kiểm thử đối soát nhắc hạn",
            status="published",
            confidence_level="high",
        )
        db.add_all([user, activity])
        db.commit()
        return user.id, activity.id


def test_pg_reconcile_reminders_s05_flow_restore_delivery_and_rollback(
    session_factory: sessionmaker[Session], freeze_now
) -> None:
    freeze_now("2026-12-06T09:00:00+07:00")  # 02:00 UTC
    user_id, activity_id = _seed_user_and_activity(session_factory)
    session_1, session_2 = uuid4(), uuid4()

    deadline_due = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    shifted_deadline_due = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    s2_due = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    s1_due = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
    end_at = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)

    spec_deadline = service.ReminderSpec(
        type=NotificationType.REMINDER_DEADLINE,
        due_at=deadline_due,
        title_vi="Sắp hết hạn đăng ký",
        message_vi="Còn 24 giờ trước hạn đăng ký.",
        payload=NotificationPayload(link=f"/activities/{activity_id}", activity_end_at=end_at),
    )
    spec_shifted = service.ReminderSpec(
        type=NotificationType.REMINDER_DEADLINE,
        due_at=shifted_deadline_due,
        title_vi="Sắp hết hạn đăng ký (mốc mới)",
        message_vi="Hạn đăng ký đã dời.",
        payload=NotificationPayload(link=f"/activities/{activity_id}", activity_end_at=end_at),
    )
    spec_s2 = service.ReminderSpec(
        type=NotificationType.REMINDER_START,
        due_at=s2_due,
        title_vi="Sắp diễn ra buổi 2",
        message_vi="Buổi 2 sắp bắt đầu.",
        payload=NotificationPayload(
            link=f"/activities/{activity_id}", session_id=session_2, activity_end_at=end_at
        ),
    )
    spec_s1 = service.ReminderSpec(
        type=NotificationType.REMINDER_START,
        due_at=s1_due,
        title_vi="Sắp diễn ra buổi 1",
        message_vi="Buổi 1 sắp bắt đầu.",
        payload=NotificationPayload(
            link=f"/activities/{activity_id}", session_id=session_1, activity_end_at=end_at
        ),
    )

    # 1) Track (Interested) -> creates reminder_deadline
    with session_factory() as db:
        assert service.reconcile_reminders(db, user_id, activity_id, [spec_deadline]) == (
            service.ReminderReconcileResult(created=1)
        )
        db.commit()
        deadline_id = db.scalars(
            select(Notification.id).where(
                Notification.user_id == user_id,
                Notification.type == NotificationType.REMINDER_DEADLINE.value,
            )
        ).one()

    # 2) Transition Interested -> Planned (Session 2, same deadline): keeps same ID
    with session_factory() as db:
        res = service.reconcile_reminders(db, user_id, activity_id, [spec_deadline, spec_s2])
        assert res == service.ReminderReconcileResult(created=1, kept=1)
        db.commit()

    # 3) Shift deadline & switch session -> then revert deadline back: restores original ID
    with session_factory() as db:
        assert service.reconcile_reminders(db, user_id, activity_id, [spec_shifted, spec_s1]) == (
            service.ReminderReconcileResult(created=2, cancelled=2)
        )
        db.commit()

    with session_factory() as db:
        assert service.reconcile_reminders(db, user_id, activity_id, [spec_deadline, spec_s1]) == (
            service.ReminderReconcileResult(kept=1, restored=1, cancelled=1)
        )
        db.commit()

    # 4) Rollback leaves pre-transaction reminders intact
    with session_factory() as db:
        assert service.reconcile_reminders(db, user_id, activity_id, []) == (
            service.ReminderReconcileResult(cancelled=2)
        )
        db.rollback()

    with session_factory() as db:
        active = db.scalars(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.activity_id == activity_id,
                Notification.cancelled.is_(False),
            )
        ).all()
        assert len(active) == 2
        deadline_row = next(
            row for row in active if row.type == NotificationType.REMINDER_DEADLINE.value
        )
        assert deadline_row.id == deadline_id

    # 5) At delivery time, exactly one web notification is delivered for reminder_deadline
    with session_factory() as db:
        delivered = delivery.deliver_due_notifications_in_session(
            db, deadline_due + timedelta(minutes=1)
        )
        assert delivered == 1
        db.commit()
        assert service.unread_count(db, user_id) == 1

    # 6) Reconciling again after delivery preserves delivered_at and never creates a duplicate
    with session_factory() as db:
        res_after = service.reconcile_reminders(db, user_id, activity_id, [spec_deadline, spec_s1])
        assert res_after == service.ReminderReconcileResult(kept=1, delivered_preserved=1)
        db.commit()
        assert service.unread_count(db, user_id) == 1


def test_pg_concurrent_reconcile_reminders_is_serialized_without_duplicates(
    session_factory: sessionmaker[Session], freeze_now
) -> None:
    freeze_now("2026-12-06T09:00:00+07:00")
    user_id, activity_id = _seed_user_and_activity(session_factory)
    due_at = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    end_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    spec = service.ReminderSpec(
        type=NotificationType.REMINDER_DEADLINE,
        due_at=due_at,
        title_vi="Nhắc hạn đồng thời",
        message_vi="Kiểm tra khóa transaction.",
        payload=NotificationPayload(link=f"/activities/{activity_id}", activity_end_at=end_at),
    )

    barrier = Barrier(4)

    def worker() -> service.ReminderReconcileResult:
        with session_factory() as db:
            barrier.wait(timeout=10)
            res = service.reconcile_reminders(db, user_id, activity_id, [spec])
            db.commit()
            return res

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: worker(), range(4)))

    assert sum(r.created for r in results) == 1
    assert sum(r.kept for r in results) == 3

    with session_factory() as db:
        rows = db.scalars(
            select(Notification).where(
                Notification.user_id == user_id, Notification.activity_id == activity_id
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].cancelled is False


def test_pg_concurrent_delivery_and_reconcile_preserves_delivered_row(
    session_factory: sessionmaker[Session], freeze_now
) -> None:
    freeze_now("2026-12-06T09:00:00+07:00")
    user_id, activity_id = _seed_user_and_activity(session_factory)
    due_at = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    end_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    spec = service.ReminderSpec(
        type=NotificationType.REMINDER_DEADLINE,
        due_at=due_at,
        title_vi="Nhắc hạn đua giao",
        message_vi="Kiểm tra giao đồng thời.",
        payload=NotificationPayload(link=f"/activities/{activity_id}", activity_end_at=end_at),
    )
    with session_factory() as db:
        service.reconcile_reminders(db, user_id, activity_id, [spec])
        db.commit()

    # Delivery updates the row in session 1 (holding the row lock) while session 2 reconciles []
    deliver_time = due_at + timedelta(minutes=1)
    freeze_now("2026-12-08T17:01:00+07:00")

    with session_factory() as db_deliver:
        assert delivery.deliver_due_notifications_in_session(db_deliver, deliver_time) == 1

        def run_reconcile() -> service.ReminderReconcileResult:
            with session_factory() as db_reconcile:
                res = service.reconcile_reminders(db_reconcile, user_id, activity_id, [])
                db_reconcile.commit()
                return res

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(run_reconcile)
            # Commit delivery so the waiting FOR UPDATE in reconcile sees delivered_at IS NOT NULL
            db_deliver.commit()
            reconcile_res = future.result(timeout=15)

    assert reconcile_res == service.ReminderReconcileResult(delivered_preserved=1)
    with session_factory() as db:
        row = db.scalars(
            select(Notification).where(
                Notification.user_id == user_id, Notification.activity_id == activity_id
            )
        ).one()
        assert row.delivered_at is not None
        assert row.cancelled is False
        assert service.unread_count(db, user_id) == 1
