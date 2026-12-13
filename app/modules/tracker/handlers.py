"""ActivityChanged, ActivityCancelled, ActivityMerged handlers.

Owner: M8 | Layer: L5 | Status: implemented
Event subscribers. Registered from app/main.py via register(); never imported by other modules.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Post-commit subscribers (IO-51) use their own sessions. Catalog removal queues its
database work in the publisher's transaction so a failure can roll back the deletion.

Idempotency: notifications are deduplicated by M4 (``activity_changed:{user}:{revision}``);
M4 reconciles reminders against the current schedule; merging moves rows only once (a second
delivery finds nothing left on ``from_activity_id``).
"""

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.enums import ActivityField, NotificationType, ParticipationStatus
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    UserContextChanged,
)
from app.contracts.notifications import NotificationPayload
from app.core import events, timeutil
from app.core.errors import NotFoundError
from app.db import get_session_factory
from app.models.tracker import Evidence, Participation
from app.modules.notifications.service import is_catalog_removal
from app.modules.tracker import integrations, reminders, service, state_machine, timing

logger = logging.getLogger(__name__)
PS = ParticipationStatus
RECIPIENT_STATUSES = [PS.PLANNED, PS.REGISTERED]  # TRK-04: only planned / registered users
# Fields that appear in the Google event (title/summary are not "significant" but are shown).
CALENDAR_FIELDS = frozenset(
    {
        ActivityField.TITLE,
        ActivityField.SUMMARY,
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.LOCATION,
        ActivityField.FORMAT,
        ActivityField.STATUS,
    }
)

# Tests replace this with a factory bound to their own engine.
session_factory: Callable[[], Session] = lambda: get_session_factory()()  # noqa: E731


def handle_activity_changed(db: Session, event: ActivityChanged) -> int:
    """[service][write] Báo thay đổi quan trọng cho người planned/registered (trừ người sửa).

    Đầu vào: db, ActivityChanged.
    Đầu ra: số người nhận đã được thông báo.
    Cam kết: chỉ khi event.significant; payload có revision_id + changes (old → new) + link;
             nội dung có "Hãy cập nhật sự kiện trong Google Calendar của bạn nếu đã thêm";
             nhắc nhở của mọi người đang theo dõi được tính lại theo giờ mới.
    Lỗi: không ném lỗi khi hoạt động không còn xem được (bỏ qua).
    Tác dụng: notify và đối soát nhắc nhở (M4) trong transaction của db.
    """
    if is_catalog_removal(event.changes):
        return _queue_removal(db, event)
    if not event.significant:
        if CALENDAR_FIELDS & set(event.changed_fields):
            try:
                changed = integrations.get_activity(db, event.activity_id, viewer_user_id=None)
            except NotFoundError:
                return 0
            service.resync_calendar_for_activity(db, changed)
        return 0
    try:
        activity = integrations.get_activity(db, event.activity_id, viewer_user_id=None)
    except NotFoundError:
        return 0
    recipients = [
        u
        for u in service.list_tracker_user_ids(db, event.activity_id, RECIPIENT_STATUSES)
        if u != event.actor_user_id
    ]
    synced = integrations.calendar_sync_user_ids(db, recipients)
    auto = reminders.change_notice(activity, event, auto_sync=True)
    manual = reminders.change_notice(activity, event)
    payload = NotificationPayload(
        link=f"/activities/{activity.id}",
        revision_id=event.revision_id,
        changes=list(event.changes),
        activity_end_at=timing.activity_end(activity),
    )
    for user_id in recipients:
        title, message = auto if user_id in synced else manual
        integrations.notify(
            db,
            user_id,
            NotificationType.ACTIVITY_CHANGED,
            activity.id,
            title,
            message,
            payload=payload,
        )
    rows = db.scalars(
        select(Participation.id)
        .where(
            Participation.activity_id == event.activity_id,
            Participation.status.in_([s.value for s in state_machine.ACTIVE_STATUSES]),
        )
        .order_by(Participation.id)
    ).all()
    for participation_id in rows:
        service.schedule_reminders_for(db, participation_id)
    return len(recipients)


def handle_activity_cancelled(db: Session, event: ActivityCancelled) -> int:
    """[service][write] Hoạt động bị hủy: báo người planned/registered và hủy nhắc nhở.

    Đầu vào: db, ActivityCancelled.
    Đầu ra: số người nhận.
    Cam kết: participation KHÔNG bị đổi trạng thái (user tự rút lui, M08 §8); nhắc nhở chưa gửi
             của mọi người đang theo dõi bị hủy.
    Lỗi: không ném lỗi khi hoạt động không còn xem được.
    Tác dụng: notify và đối soát với lịch nhắc rỗng (M4); sự kiện Google Calendar của người
             planned/registered được giữ và đánh dấu "[Đã hủy]" (không còn nhắc), người khác bị xóa.
    """
    try:
        activity = integrations.get_activity(db, event.activity_id, viewer_user_id=None)
    except NotFoundError:
        activity = None
    recipients = service.list_tracker_user_ids(db, event.activity_id, RECIPIENT_STATUSES)
    if activity is not None:
        synced = integrations.calendar_sync_user_ids(db, recipients)
        auto = reminders.cancel_notice(activity, auto_sync=True)
        manual = reminders.cancel_notice(activity)
        payload = NotificationPayload(
            link=f"/activities/{activity.id}",
            revision_id=event.revision_id,
            field=ActivityField.STATUS,
            activity_end_at=timing.activity_end(activity),
        )
        for user_id in recipients:
            title, message = auto if user_id in synced else manual
            integrations.notify(
                db,
                user_id,
                NotificationType.ACTIVITY_CHANGED,
                event.activity_id,
                title,
                message,
                payload=payload,
            )
    _clear_activity_reminders(db, event.activity_id, cancelled=activity)
    return len(recipients)


def _queue_removal(db: Session, event: ActivityChanged) -> int:
    """Queue all deletion effects in the catalog transaction, before any provider runs."""
    if not is_catalog_removal(event.changes):
        return 0
    trackers = _clear_activity_reminders(db, event.activity_id)
    recipients = [
        user_id
        for user_id, status in trackers
        if status in RECIPIENT_STATUSES and user_id != event.actor_user_id
    ]
    payload = NotificationPayload(revision_id=event.revision_id, changes=event.changes)
    for user_id in recipients:
        integrations.notify(
            db,
            user_id,
            NotificationType.ACTIVITY_CHANGED,
            event.activity_id,
            event.summary_vi or "Một bài đăng trong kế hoạch của bạn đã được gỡ",
            "CampusQuest đã dừng nhắc lịch cho bài này. Hãy kiểm tra thông báo của ban tổ chức "
            "và cập nhật các sự kiện bạn tự thêm vào lịch.",
            payload=payload,
        )
    return len(recipients)


def _clear_activity_reminders(
    db: Session, activity_id: UUID, *, cancelled: ActivityDTO | None = None
) -> list[tuple[UUID, ParticipationStatus]]:
    """Cancel reminders and remove calendar copies unless showing an official cancellation."""
    trackers = db.execute(
        select(Participation.user_id, Participation.status)
        .where(Participation.activity_id == activity_id)
        .order_by(Participation.id)
        .with_for_update()
    ).all()
    for user_id, status in trackers:
        integrations.reconcile_reminders(db, user_id, activity_id, [])
        if cancelled is None:
            integrations.queue_calendar_removal(db, user_id, activity_id)
        elif PS(status) not in service.CALENDAR_ACTIVE:
            integrations.remove_calendar_events(db, user_id, activity_id)
    if cancelled is not None:
        service.resync_calendar_for_activity(db, cancelled)
    return [(user_id, PS(status)) for user_id, status in trackers]


def handle_activity_merged(db: Session, event: ActivityMerged) -> int:
    """[service][write] Chuyển participation từ hoạt động bị gộp sang hoạt động giữ lại.

    Đầu vào: db, ActivityMerged(from_activity_id, into_activity_id).
    Đầu ra: số participation đã chuyển/gộp.
    Cam kết: user có cả hai → giữ trạng thái "tiến xa hơn" (ADVANCEMENT), gộp minh chứng, xóa dòng
             còn lại; buổi đã chọn bị xóa (id buổi thuộc hoạt động cũ); điểm được đồng bộ lại
             (M5) và nhắc nhở tính lại; publish UserContextChanged(participation).
    Lỗi: không có.
    Tác dụng: UPDATE/DELETE participations, UPDATE evidence; gọi M5/M4.
    """
    source = select(Participation).where(Participation.activity_id == event.from_activity_id)
    moved = db.scalars(source.order_by(Participation.id).with_for_update()).all()
    now = timeutil.now()
    affected: list[UUID] = []
    for old in moved:
        integrations.cancel_pending(db, old.user_id, old.activity_id, reminders.REMINDER_TYPES)
        integrations.remove_calendar_events(db, old.user_id, event.from_activity_id)
        target = db.scalars(
            select(Participation).where(
                Participation.user_id == old.user_id,
                Participation.activity_id == event.into_activity_id,
            )
        ).first()
        if target is None:
            old.activity_id = event.into_activity_id
            old.selected_session_ids = []
            old.updated_at = now
            affected.append(old.id)
            continue
        if state_machine.ADVANCEMENT[PS(old.status)] > state_machine.ADVANCEMENT[PS(target.status)]:
            target.status = old.status
            target.role = old.role
            target.status_history = list(old.status_history or [])
            target.evaluation_id_at_planning = old.evaluation_id_at_planning
            target.selected_session_ids = []
        target.has_evidence = bool(target.has_evidence or old.has_evidence)
        target.note = target.note or old.note
        target.updated_at = now
        for item in db.scalars(select(Evidence).where(Evidence.participation_id == old.id)):
            item.participation_id = target.id
        db.flush()
        db.delete(old)  # its score rows cascade; the kept row is re-synced below
        affected.append(target.id)
    db.flush()
    for participation_id in affected:
        row = db.get(Participation, participation_id)
        if row is None:
            continue
        integrations.sync_participation_scores(db, service._snapshot(row))
        service.schedule_reminders_for(db, participation_id)
        events.publish(db, UserContextChanged(user_id=row.user_id, reason="participation"))
    return len(affected)


def _run(name: str, work: Callable[[Session], object]) -> None:
    session = session_factory()
    try:
        work(session)
        session.commit()
    except Exception:  # IO-51: never raise to the publisher
        session.rollback()
        logger.exception("tracker handler %s failed", name)
    finally:
        session.close()


def on_activity_changed(event: ActivityChanged) -> None:
    """[handler] Subscriber ActivityChanged (session riêng, commit, không ném lỗi)."""
    if is_catalog_removal(event.changes):
        return  # Already persisted with the admin action.
    _run("activity_changed", lambda db: handle_activity_changed(db, event))


def on_activity_cancelled(event: ActivityCancelled) -> None:
    """[handler] Subscriber ActivityCancelled (session riêng, commit, không ném lỗi)."""
    _run("activity_cancelled", lambda db: handle_activity_cancelled(db, event))


def on_activity_merged(event: ActivityMerged) -> None:
    """[handler] Subscriber ActivityMerged (session riêng, commit, không ném lỗi)."""
    _run("activity_merged", lambda db: handle_activity_merged(db, event))


def register() -> None:
    """[config] Đăng ký 3 subscriber với event bus (app/main.py gọi một lần khi khởi động).

    Đầu vào: không có.
    Đầu ra: None.
    Cam kết: gọi nhiều lần không đăng ký trùng.
    Lỗi: không có.
    Tác dụng: sửa registry của app.core.events.
    """
    events.subscribe_in_transaction(ActivityChanged, _queue_removal)
    events.subscribe(ActivityChanged, on_activity_changed)
    events.subscribe(ActivityCancelled, on_activity_cancelled)
    events.subscribe(ActivityMerged, on_activity_merged)
