"""Black-box adapters from tracker (M8) to catalog (M6), drl.service (M5), notifications (M4).

Owner: M8 | Layer: L5 | Status: implemented (stubs until M4/M5/M6 land)
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Same pattern as app/modules/profile/integrations.py: each function calls the real public
function of the other module's ``service.py`` (exact contract signature, docs/03 §4.4, §4.6,
§4.7) as soon as it exists; until then a contract-valid stub answers (IO-12, IO-58):

* M6 ``get_activity`` / ``get_activities``: in-memory registry, else
  ``tests/fixtures/contracts/ActivityDTO/*.json``;
* M5 ``get_current_evaluation``: ``None`` (no regulation loaded yet);
  ``sync_participation_scores``: no-op that logs and records the snapshot (M5 owns the scores);
* M4 ``notify`` / ``cancel_pending``: an in-memory outbox with the dedupe key M4 will build
  (IO §10.4), so duplicates are silent no-ops exactly like the real service.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.drl import EvaluationDTO, ParticipationSnapshot
from app.contracts.enums import ActivityStatus, NotificationType, ParticipationStatus
from app.contracts.notifications import NotificationPayload
from app.core import timeutil
from app.core.errors import NotFoundError, ValidationError
from app.core.stubs import load_fixture
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.notifications import service as notifications_service
from app.modules.notifications.service import ReminderSpec

logger = logging.getLogger(__name__)
_CONTRACT_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "contracts"


def _fixture_names(model: type[BaseModel]) -> list[str]:
    folder = _CONTRACT_FIXTURES / model.__name__
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


@dataclass
class FakeNotification:
    """One row of the stub outbox (mirrors the columns M4 will store)."""

    dedupe_key: str
    user_id: UUID
    type: NotificationType
    activity_id: UUID | None
    title_vi: str
    message_vi: str
    payload: NotificationPayload
    due_at: datetime
    delivered: bool = False


_FAKE_ACTIVITIES: dict[UUID, ActivityDTO] = {}
FAKE_OUTBOX: list[FakeNotification] = []
SYNC_CALLS: list[ParticipationSnapshot] = []


def register_fake_activity(activity: ActivityDTO) -> None:
    """[test helper] Đăng ký ActivityDTO cho stub catalog của tracker."""
    _FAKE_ACTIVITIES[activity.id] = activity


def reset_fakes() -> None:
    """[test helper] Xóa activity giả, outbox giả và nhật ký sync điểm."""
    _FAKE_ACTIVITIES.clear()
    FAKE_OUTBOX.clear()
    SYNC_CALLS.clear()


def _fixture_activity(activity_id: UUID) -> ActivityDTO | None:
    for name in _fixture_names(ActivityDTO):
        candidate = load_fixture(ActivityDTO, name)
        if candidate.id == activity_id:
            return candidate
    return None


# --- M6 catalog -------------------------------------------------------------------------------


def get_activity(db: Session, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    """[service][read] catalog.get_activity (pending chỉ người tạo xem được).

    Đầu vào: db, activity_id, viewer_user_id.
    Đầu ra: ActivityDTO.
    Cam kết: hợp đồng docs/03 §4.4.
    Lỗi: NotFoundError.
    Tác dụng: chỉ đọc.
    """
    real = getattr(catalog_service, "get_activity", None)
    if callable(real):
        return real(db, activity_id, viewer_user_id=viewer_user_id)
    # TODO: Future update - M6 Catalog: when app/modules/catalog/service.py defines get_activity,
    # delete the stub lines below.
    activity = _FAKE_ACTIVITIES.get(activity_id) or _fixture_activity(activity_id)
    if activity is None or (
        activity.status == ActivityStatus.PENDING_CONFIRMATION
        and activity.created_by != viewer_user_id
    ):
        raise NotFoundError("Không tìm thấy hoạt động.")
    return activity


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
    real = getattr(catalog_service, "get_activities", None)
    if callable(real):
        return list(real(db, ids))
    # TODO: Future update - M6 Catalog: replaced automatically by catalog.get_activities.
    visible = (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED)
    found = [_FAKE_ACTIVITIES.get(i) or _fixture_activity(i) for i in ids]
    return [a for a in found if a is not None and a.status in visible]


# --- M5 drl.service ---------------------------------------------------------------------------


def get_current_evaluation(db: Session, activity_id: UUID) -> EvaluationDTO | None:
    """[service][read] drl.get_current_evaluation (đánh giá ĐRL hiện hành của hoạt động).

    Đầu vào: db, activity_id.
    Đầu ra: EvaluationDTO hoặc None.
    Cam kết: stub → None (chưa có quy chế / chưa đánh giá).
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    real = getattr(drl_service, "get_current_evaluation", None)
    if callable(real):
        return real(db, activity_id)
    # TODO: Future update - M5 ĐRL: replaced automatically by drl.get_current_evaluation.
    return None


def sync_participation_scores(db: Session, snapshot: ParticipationSnapshot) -> None:
    """[service][write] drl.sync_participation_scores — CÙNG transaction với transition (ADR-15).

    Đầu vào: db, ParticipationSnapshot (trạng thái mới, vai trò, evaluation lúc lên kế hoạch,
             điểm chính thức khi confirmed).
    Đầu ra: None.
    Cam kết: M8 không bao giờ tự quyết dòng điểm nào thay đổi — M5 quyết (IO §10.5).
    Lỗi: ValidationError khi confirmed mà thiếu official_points (như hợp đồng M5).
    Tác dụng: thật: M5 ghi score_entries; stub: chỉ log + lưu snapshot vào SYNC_CALLS.
    """
    real = getattr(drl_service, "sync_participation_scores", None)
    if callable(real):
        real(db, snapshot)
        return
    # TODO: Future update - M5 ĐRL: when app/modules/drl/service.py defines
    # sync_participation_scores(db, snapshot), delete the stub lines below.
    if snapshot.status == ParticipationStatus.CONFIRMED and not snapshot.official_points:
        raise ValidationError(
            "Cần nhập điểm chính thức khi xác nhận.", details={"official_points": "Bắt buộc."}
        )
    SYNC_CALLS.append(snapshot)
    logger.info(
        "stub drl.sync_participation_scores participation=%s status=%s",
        snapshot.participation_id,
        snapshot.status.value,
    )


# --- M4 notifications -------------------------------------------------------------------------


def reconcile_reminders(
    db: Session, user_id: UUID, activity_id: UUID, desired: Sequence[ReminderSpec]
) -> None:
    """Reconcile Tracker reminders through M4 in the caller's transaction."""
    notifications_service.reconcile_reminders(db, user_id, activity_id, desired)


def _dedupe_key(
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    payload: NotificationPayload,
    due_at: datetime,
) -> str:
    """Key exactly as M4 will build it (IO §10.4 table). Times are UTC %Y%m%dT%H%MZ."""
    when = due_at.astimezone(UTC).strftime("%Y%m%dT%H%MZ")
    if type == NotificationType.REMINDER_DEADLINE:
        return f"reminder_deadline:{user_id}:{activity_id}:{when}"
    if type == NotificationType.REMINDER_START:
        session = payload.session_id or "activity"
        return f"reminder_start:{user_id}:{activity_id}:{session}:{when}"
    if type == NotificationType.TIME_UNKNOWN:
        return f"time_unknown:{user_id}:{activity_id}"
    if type == NotificationType.ACTIVITY_CHANGED:
        if payload.revision_id is None:
            raise ValidationError("Thiếu revision_id cho thông báo thay đổi.")
        return f"activity_changed:{user_id}:{payload.revision_id}"
    return f"{type.value}:{user_id}:{activity_id}:{when}"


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
    Tác dụng: thật: INSERT notifications; stub: thêm vào FAKE_OUTBOX + log.
    """
    real = getattr(notifications_service, "notify", None)
    if callable(real):
        real(
            db,
            user_id,
            type,
            activity_id,
            title_vi,
            message_vi,
            payload=payload,
            due_at=due_at,
        )
        return
    # TODO: Future update - M4 Notifications: when app/modules/notifications/service.py defines
    # notify(...), delete the stub lines below (outbox in memory).
    when = due_at or timeutil.now()
    key = _dedupe_key(user_id, type, activity_id, payload, when)
    if any(n.dedupe_key == key for n in FAKE_OUTBOX):
        return
    FAKE_OUTBOX.append(
        FakeNotification(key, user_id, type, activity_id, title_vi, message_vi, payload, when)
    )
    logger.info("stub notify type=%s due=%s", type.value, when.isoformat())


def cancel_pending(
    db: Session, user_id: UUID, activity_id: UUID, types: list[NotificationType]
) -> int:
    """[service][write] notifications.cancel_pending: hủy các nhắc nhở CHƯA gửi.

    Đầu vào: db, user_id, activity_id, types.
    Đầu ra: số thông báo đã hủy.
    Cam kết: không động tới thông báo đã gửi.
    Lỗi: không có.
    Tác dụng: thật: DELETE notifications chưa gửi; stub: xóa khỏi FAKE_OUTBOX.
    """
    real = getattr(notifications_service, "cancel_pending", None)
    if callable(real):
        return int(real(db, user_id, activity_id, types))
    # TODO: Future update - M4 Notifications: replaced automatically by notifications.cancel_pending.
    keep: list[FakeNotification] = []
    removed = 0
    for n in FAKE_OUTBOX:
        if (
            n.user_id == user_id
            and n.activity_id == activity_id
            and n.type in types
            and not n.delivered
        ):
            removed += 1
        else:
            keep.append(n)
    FAKE_OUTBOX[:] = keep
    return removed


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


def remove_calendar_events(db: Session, user_id: UUID, activity_id: UUID) -> None:
    """[service][write] calendar.remove_activity_events; lỗi chỉ được log, không ném.

    Đầu vào: db, user_id, activity_id.
    Đầu ra: None.
    Cam kết: như reconcile_calendar_events.
    Lỗi: không có.
    Tác dụng: đánh dấu xóa trong hàng đợi của M7.
    """
    try:
        calendar_service.remove_activity_events(db, user_id, activity_id)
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
