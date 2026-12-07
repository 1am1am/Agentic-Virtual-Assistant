"""Exercise M8 Tracker and M4 notification storage together on PostgreSQL."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.events import ActivityCancelled, ActivityChanged
from app.contracts.tracker import TransitionRequest
from app.models.catalog import Activity
from app.models.notifications import Notification
from app.models.tracker import Participation
from app.modules.notifications import service as notifications
from app.modules.notifications.delivery import deliver_due_notifications_in_session
from app.modules.tracker import handlers
from app.modules.tracker import service as tracker

PS = ParticipationStatus


def _pending(db: Session, user_id: UUID, activity_id: UUID) -> list[Notification]:
    stmt = select(Notification).where(
        Notification.user_id == user_id,
        Notification.activity_id == activity_id,
        Notification.type.in_([item.value for item in notifications.TRACKER_REMINDER_TYPES]),
        Notification.delivered_at.is_(None),
        Notification.cancelled.is_(False),
    )
    return list(db.scalars(stmt.order_by(Notification.due_at)))


def _plan(db: Session, user_id: UUID, participation_id: UUID, session_id: UUID) -> None:
    tracker.transition(
        db,
        user_id,
        participation_id,
        TransitionRequest(to_status=PS.PLANNED, selected_session_ids=[session_id]),
    )


def _revise_deadline(db: Session, activity_id: UUID, deadline: datetime, *, title: str) -> None:
    activity = db.get_one(Activity, activity_id)
    activity.registration_deadline = deadline
    activity.title = title
    db.flush()
    handlers.handle_activity_changed(
        db,
        ActivityChanged(
            activity_id=activity_id,
            revision_id=uuid4(),
            changed_fields=[ActivityField.REGISTRATION_DEADLINE],
            changes=[],
            significant=True,
            drl_relevant=False,
            summary_vi=None,
            actor_user_id=None,
        ),
    )


def test_s05_same_deadline_survives_session_edits_and_is_delivered_once(
    s05: tuple[UUID, UUID, list[UUID], datetime, UUID, UUID],
    session_factory: sessionmaker[Session],
    freeze_now: Callable[..., datetime],
    make_user: Callable[..., UUID],
) -> None:
    user_id, activity_id, (session_1, session_2), deadline, participation, original_id = s05
    due_at = deadline - timedelta(hours=24)
    with session_factory() as db:
        _plan(db, user_id, participation, session_2)
        db.commit()
        reminder, *starts = _pending(db, user_id, activity_id)
        assert reminder.id == original_id
        assert reminder.due_at == due_at
        assert len(starts) == 2
        assert {row.payload["session_id"] for row in starts} == {str(session_2)}
        start_ids = {row.id for row in starts}

        for _ in range(2):
            _plan(db, user_id, participation, session_2)
            edit = TransitionRequest(
                to_status=PS.PLANNED, role=ParticipantRole.VOLUNTEER, note="Đi"
            )
            tracker.transition(db, user_id, participation, edit)
        assert {row.id for row in _pending(db, user_id, activity_id)} == {original_id, *start_ids}
        db.commit()

        _plan(db, user_id, participation, session_1)
        reminder, *starts = _pending(db, user_id, activity_id)
        assert reminder.id == original_id
        assert len(starts) == 2
        assert {row.payload["session_id"] for row in starts} == {str(session_1)}
        assert all(db.get_one(Notification, row_id).cancelled for row_id in start_ids)
        db.commit()

        # The deadline reminder is already due but the delivery job has not swept it yet.
        freeze_now(due_at.isoformat())
        tracker.schedule_reminders_for(db, participation)
        assert _pending(db, user_id, activity_id)[0].id == original_id
        db.commit()

    late_user = make_user("tracker-s05-late@campusquest.test")
    with session_factory() as db:
        tracker.track(db, late_user, activity_id)
        assert _pending(db, late_user, activity_id) == []
        assert deliver_due_notifications_in_session(db, due_at, startup=True) == 1
        db.commit()
        assert deliver_due_notifications_in_session(db, due_at) == 0
        tracker.schedule_reminders_for(db, participation)
        (delivered,) = notifications.list_notifications(db, user_id)
        assert delivered.id == original_id
        assert db.get_one(Notification, original_id).delivered_at == due_at


def test_activity_revision_restores_original_key_and_updates_same_minute(
    s05: tuple[UUID, UUID, list[UUID], datetime, UUID, UUID], session_factory: sessionmaker[Session]
) -> None:
    user_id, activity_id, _, deadline, participation, original_id = s05
    with session_factory() as db:
        _revise_deadline(db, activity_id, deadline + timedelta(days=1), title="Hạn mới")
        (shifted,) = _pending(db, user_id, activity_id)
        assert shifted.id != original_id
        assert db.get_one(Notification, original_id).cancelled
        db.commit()

        _revise_deadline(db, activity_id, deadline, title="Trở lại lịch cũ")
        (restored,) = _pending(db, user_id, activity_id)
        assert restored.id == original_id
        db.commit()

        exact_deadline = deadline + timedelta(seconds=30)
        _revise_deadline(db, activity_id, exact_deadline, title="Cập nhật trong phút")
        (updated,) = _pending(db, user_id, activity_id)
        assert updated.id == original_id
        assert updated.due_at == exact_deadline - timedelta(hours=24)
        assert "Cập nhật trong phút" in updated.title_vi
        db.commit()

        tracker.transition(db, user_id, participation, TransitionRequest(to_status=PS.WITHDRAWN))
        assert _pending(db, user_id, activity_id) == []
        db.rollback()
        assert _pending(db, user_id, activity_id)[0].id == original_id

        activity = db.get_one(Activity, activity_id)
        activity.status = ActivityStatus.CANCELLED.value
        db.flush()
        handlers.handle_activity_cancelled(
            db, ActivityCancelled(activity_id=activity_id, revision_id=uuid4(), actor_user_id=None)
        )
        db.commit()
    with session_factory() as db:
        tracker.schedule_reminders_for(db, participation)
        assert _pending(db, user_id, activity_id) == []


def test_concurrent_tracker_edits_keep_one_set_of_reminders(
    s05: tuple[UUID, UUID, list[UUID], datetime, UUID, UUID], session_factory: sessionmaker[Session]
) -> None:
    user_id, activity_id, (_, session_2), _, participation, original_id = s05
    synchronize = Barrier(3)

    def worker() -> None:
        with session_factory() as db:
            # All workers load the old state in their ORM session first.
            loaded = db.get_one(Participation, participation)
            assert loaded.status == PS.INTERESTED.value
            synchronize.wait(timeout=10)
            _plan(db, user_id, participation, session_2)
            db.commit()

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(worker) for _ in range(3)]
        for future in futures:
            future.result(timeout=20)

    with session_factory() as db:
        reminder, *starts = _pending(db, user_id, activity_id)
        assert reminder.id == original_id
        assert len(starts) == 2
        assert {row.payload["session_id"] for row in starts} == {str(session_2)}
        history = tracker.get_participation(db, user_id, participation).status_history
        assert [entry.status for entry in history] == [PS.INTERESTED, PS.PLANNED]
