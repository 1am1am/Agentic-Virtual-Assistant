"""Black-box adapters from tracker (M8) to catalog (M6), drl.service (M5), notifications (M4), calendar (M7).

Owner: M8 | Layer: L5 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Same pattern as app/modules/profile/integrations.py: every call to another module goes through
one function here and uses the real public function of that module's ``service.py`` (exact
contract signature, docs/03 §4.4, §4.6, §4.7). The M8 unit tests, which run on SQLite, replace
these functions with the doubles of ``tests/m8_fakes.py``.
"""

import logging
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.drl import EvaluationDTO, ParticipationSnapshot
from app.contracts.enums import NotificationType
from app.contracts.notifications import NotificationPayload
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.notifications import service as notifications_service
from app.modules.notifications.service import ReminderSpec

logger = logging.getLogger(__name__)


# --- M6 catalog -------------------------------------------------------------------------------


def get_activity(db: Session, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    """[service][read] catalog.get_activity (pending chỉ người tạo xem được).

    Đầu vào: db, activity_id, viewer_user_id.
    Đầu ra: ActivityDTO.
    Cam kết: hợp đồng docs/03 §4.4.
    Lỗi: NotFoundError.
    Tác dụng: chỉ đọc.
    """
    return catalog_service.get_activity(db, activity_id, viewer_user_id=viewer_user_id)


def get_activities(db: Session, ids: list[UUID]) -> list[ActivityDTO]:
    """[service][read] catalog.get_activities: chỉ published/cancelled; id thiếu bị bỏ qua.

    Đầu vào: db, ids.
    Đầu ra: list[ActivityDTO].
    Cam kết: hợp đồng docs/03 §4.4.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    if not ids:
        return []
    return list(catalog_service.get_activities(db, ids))


# --- M5 drl.service ---------------------------------------------------------------------------


def get_current_evaluation(db: Session, activity_id: UUID) -> EvaluationDTO | None:
    """[service][read] drl.get_current_evaluation (đánh giá ĐRL hiện hành của hoạt động).

    Đầu vào: db, activity_id.
    Đầu ra: EvaluationDTO hoặc None.
    Cam kết: None nếu hoạt động chưa được đánh giá.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    return drl_service.get_current_evaluation(db, activity_id)


def sync_participation_scores(db: Session, snapshot: ParticipationSnapshot) -> None:
    """[service][write] drl.sync_participation_scores — CÙNG transaction với transition (ADR-15).

    Đầu vào: db, ParticipationSnapshot (trạng thái mới, vai trò, evaluation lúc lên kế hoạch,
             điểm chính thức khi confirmed).
    Đầu ra: None.
    Cam kết: M8 không bao giờ tự quyết dòng điểm nào thay đổi — M5 quyết (IO §10.5).
    Lỗi: ValidationError khi confirmed mà thiếu official_points (như hợp đồng M5).
    Tác dụng: M5 ghi score_entries.
    """
    drl_service.sync_participation_scores(db, snapshot)


# --- M4 notifications -------------------------------------------------------------------------


def reconcile_reminders(
    db: Session, user_id: UUID, activity_id: UUID, desired: Sequence[ReminderSpec]
) -> None:
    """Reconcile Tracker reminders through M4 in the caller's transaction."""
    notifications_service.reconcile_reminders(db, user_id, activity_id, desired)


def notify(
    db: Session,
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    title_vi: str,
    message_vi: str,
    *,
    payload: NotificationPayload,
    due_at: datetime | None = None,
) -> None:
    """[service][write] notifications.notify (M4 tự dựng dedupe_key từ type + payload, CR-18).

    Đầu vào: db, user_id, type, activity_id, title_vi, message_vi, payload, due_at (None = ngay).
    Đầu ra: None.
    Cam kết: trùng khóa → im lặng bỏ qua (idempotent).
    Lỗi: ValidationError nếu payload thiếu id mà loại thông báo cần.
    Tác dụng: INSERT notifications.
    """
    notifications_service.notify(
        db,
        user_id,
        type,
        activity_id,
        title_vi,
        message_vi,
        payload=payload,
        due_at=due_at,
    )


def cancel_pending(
    db: Session, user_id: UUID, activity_id: UUID, types: list[NotificationType]
) -> int:
    """[service][write] notifications.cancel_pending: hủy các nhắc nhở CHƯA gửi.

    Đầu vào: db, user_id, activity_id, types.
    Đầu ra: số thông báo đã hủy.
    Cam kết: không động tới thông báo đã gửi.
    Lỗi: không có.
    Tác dụng: DELETE notifications chưa gửi.
    """
    return int(notifications_service.cancel_pending(db, user_id, activity_id, types))


# --- M7 calendar (auto-sync of the student's own plan, Plan 6) -------------------------------------


def reconcile_calendar_events(
    db: Session, user_id: UUID, activity: ActivityDTO, session_ids: list[UUID] | None
) -> None:
    """[service][write] calendar.reconcile_activity_events; lỗi chỉ được log, không ném.

    Đầu vào: db, user_id, activity, session_ids (None = mọi buổi).
    Đầu ra: None.
    Cam kết: lỗi đồng bộ lịch không làm hỏng việc đổi trạng thái của sinh viên.
    Lỗi: không có.
    Tác dụng: chỉ ghi trạng thái mong muốn vào hàng đợi của M7 (không gọi Google).
    """
    try:
        calendar_service.reconcile_activity_events(db, user_id, activity, session_ids)
    except Exception as exc:  # never break a participation change
        logger.warning("calendar reconcile failed: %s", type(exc).__name__)


def queue_calendar_removal(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """Persist deletion work or let the caller roll back the catalog removal."""
    calendar_service.remove_activity_events(db, user_id, activity_id)


def remove_calendar_events(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """[service][write] calendar.remove_activity_events; lỗi chỉ được log, không ném.

    Đầu vào: db, user_id, activity_id.
    Đầu ra: None.
    Cam kết: như reconcile_calendar_events.
    Lỗi: không có.
    Tác dụng: đánh dấu xóa trong hàng đợi của M7.
    """
    try:
        queue_calendar_removal(db, user_id, activity_id)
    except Exception as exc:
        logger.warning("calendar remove failed: %s", type(exc).__name__)


def calendar_sync_user_ids(db: Session, user_ids: Sequence[UUID]) -> set[UUID]:
    """[service][read] calendar.event_sync_user_ids; lỗi → tập rỗng.

    Đầu vào: db, user_ids.
    Đầu ra: tập user đang bật tự đồng bộ.
    Cam kết: một query; lỗi → set().
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    try:
        return set(calendar_service.event_sync_user_ids(db, user_ids))
    except Exception as exc:
        logger.warning("calendar sync lookup failed: %s", type(exc).__name__)
        return set()
