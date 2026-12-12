"""Reminder scheduling rules (data/config/reminders.yaml).

Owner: M8 | Layer: L5 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Rules (spec §6.6.11, TRK-03, M08 §7):
* registration deadline − 24 h, for interested / planned;
* each selected session start − 24 h and − 2 h, for planned / registered
  (no session selected → every session; no sessions → the overall start);
* time unknown → one ``time_unknown`` note 3 days after planning (planned only);
* future reminders by default; reconciliation also includes reminders already due so M4 can
  retain pending deliveries eligible for catch-up.
  M4 creates or restores only future reminders and owns the dedupe key. The payload carries
  ``activity_end_at`` for catch-up and the link to the activity page.
The notification texts (Vietnamese templates) live here, in the creating module (IO §14.4).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import yaml

from app.contracts.activity import ActivityDTO
from app.contracts.enums import NotificationType, ParticipationStatus
from app.contracts.events import ActivityChanged
from app.contracts.notifications import NotificationPayload
from app.core.timeutil import to_local
from app.modules.notifications.service import ReminderSpec as PlannedReminder
from app.modules.tracker import timing

CONFIG_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "reminders.yaml"
REMINDER_TYPES: list[NotificationType] = [
    NotificationType.REMINDER_DEADLINE,
    NotificationType.REMINDER_START,
    NotificationType.TIME_UNKNOWN,
]
CALENDAR_HINT_VI = "Hãy cập nhật sự kiện trong Google Calendar của bạn nếu đã thêm."
CALENDAR_AUTO_HINT_VI = (
    "Sự kiện trong lịch CampusQuest trên Google Calendar của bạn sẽ tự cập nhật."
)
CANCEL_AUTO_HINT_VI = (
    "Nếu sự kiện đã có trong lịch CampusQuest, hệ thống sẽ đánh dấu “Đã hủy” và tắt nhắc "
    "khi đồng bộ với Google Calendar."
)
PS = ParticipationStatus


@dataclass(frozen=True)
class ReminderConfig:
    deadline_before_hours: tuple[int, ...]
    start_before_hours: tuple[int, ...]
    time_unknown_after_days: int


def load_config(path: Path = CONFIG_PATH) -> ReminderConfig:
    """[config] Đọc data/config/reminders.yaml (một lần khi import).

    Đầu vào: path.
    Đầu ra: ReminderConfig.
    Cam kết: thiếu file → giá trị mặc định của spec (24 | 24, 2 | 3 ngày).
    Lỗi: yaml.YAMLError nếu file hỏng.
    Tác dụng: đọc file.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data = data or {}
    return ReminderConfig(
        deadline_before_hours=tuple(int(h) for h in data.get("deadline_before_hours", [24])),
        start_before_hours=tuple(int(h) for h in data.get("start_before_hours", [24, 2])),
        time_unknown_after_days=int(data.get("time_unknown_after_days", 3)),
    )


CONFIG = load_config()

_FIELDS_PATH = Path(__file__).resolve().parents[3] / "data" / "vocab" / "activity_fields.yaml"
# Vietnamese ActivityField labels (owner M1, IO-27), loaded once at import.
FIELD_LABELS: dict[str, str] = (
    yaml.safe_load(_FIELDS_PATH.read_text(encoding="utf-8")) or {} if _FIELDS_PATH.is_file() else {}
)


def _local(dt: datetime) -> str:
    return f"{to_local(dt):%H:%M %d/%m/%Y}"


def _payload(activity: ActivityDTO, session_id: UUID | None = None) -> NotificationPayload:
    return NotificationPayload(
        link=f"/activities/{activity.id}",
        session_id=session_id,
        activity_end_at=timing.activity_end(activity),
    )


def plan_reminders(
    activity: ActivityDTO,
    status: ParticipationStatus,
    selected_session_ids: list[UUID] | None,
    planned_at: datetime | None,
    now: datetime,
    config: ReminderConfig = CONFIG,
    *,
    include_due: bool = False,
) -> list[PlannedReminder]:
    """[pure] Danh sách nhắc nhở cần có cho một participation ở trạng thái ``status``.

    Đầu vào: activity, status, buổi đã chọn, planned_at (lần vào "planned" gần nhất), now, config.
    Đầu ra: list[PlannedReminder], mặc định chỉ gồm due_at > now. include_due=True gồm cả mốc
            đã đến hạn để M4 xét giao bù.
    Cam kết: đúng bảng spec §6.6.11; trạng thái khác interested/planned/registered → [].
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return []
    reminders: list[PlannedReminder] = []
    title = activity.title
    if status in (PS.INTERESTED, PS.PLANNED) and activity.registration_deadline:
        deadline = timing.as_utc(activity.registration_deadline)
        for hours in config.deadline_before_hours:
            due = deadline - timedelta(hours=hours)
            reminders.append(
                PlannedReminder(
                    NotificationType.REMINDER_DEADLINE,
                    due,
                    f"Sắp hết hạn đăng ký: {title}",
                    f"Hạn đăng ký là {_local(deadline)}. Đừng quên đăng ký nếu bạn muốn tham gia.",
                    _payload(activity),
                )
            )
    if status in (PS.PLANNED, PS.REGISTERED):
        starts = timing.timed_starts(activity, selected_session_ids)
        for session_id, start, label in starts:
            what = f"Buổi “{label}”" if label else "Hoạt động"
            for hours in config.start_before_hours:
                due = start - timedelta(hours=hours)
                reminders.append(
                    PlannedReminder(
                        NotificationType.REMINDER_START,
                        due,
                        f"Sắp diễn ra: {title}",
                        f"{what} bắt đầu lúc {_local(start)} (còn khoảng {hours} giờ).",
                        _payload(activity, session_id),
                    )
                )
        if status == PS.PLANNED and not starts and planned_at is not None:
            due = planned_at + timedelta(days=config.time_unknown_after_days)
            reminders.append(
                PlannedReminder(
                    NotificationType.TIME_UNKNOWN,
                    due,
                    f"Thời gian chưa rõ: {title}",
                    "Hoạt động bạn dự định tham gia vẫn chưa có thời gian cụ thể. "
                    "Hãy xem lại trang hoạt động.",
                    _payload(activity),
                )
            )
    return (
        reminders if include_due else [reminder for reminder in reminders if reminder.due_at > now]
    )


def change_notice(
    activity: ActivityDTO, event: ActivityChanged, *, auto_sync: bool = False
) -> tuple[str, str]:
    """[pure] Tiêu đề + nội dung thông báo "hoạt động đã thay đổi" (TRK-04).

    Đầu vào: activity (giá trị mới), event (summary_vi, changes old → new do M6 cung cấp).
    Đầu ra: (title_vi, message_vi) — giá trị nội bộ của module.
    Cam kết: luôn kèm gợi ý cập nhật Google Calendar; old → new đi trong payload.changes.
    Lỗi: không có.
    Tác dụng: không có.
    """
    summary = event.summary_vi or "Đã thay đổi: " + ", ".join(
        str(FIELD_LABELS.get(f.value, f.value)) for f in event.changed_fields
    )
    hint = CALENDAR_AUTO_HINT_VI if auto_sync else CALENDAR_HINT_VI
    return f"Hoạt động đã thay đổi: {activity.title}", f"{summary}. {hint}"


def cancel_notice(activity: ActivityDTO, *, auto_sync: bool = False) -> tuple[str, str]:
    """[pure] Tiêu đề + nội dung thông báo hoạt động bị hủy.

    Đầu vào: activity.
    Đầu ra: (title_vi, message_vi).
    Cam kết: nhắc user tự chuyển sang "Rút lui" (participation không bị đổi tự động).
    Lỗi: không có.
    Tác dụng: không có.
    """
    tail = (
        f"trang Theo dõi. {CANCEL_AUTO_HINT_VI}"
        if auto_sync
        else "trang Theo dõi và xóa sự kiện trong Google Calendar nếu đã thêm."
    )
    return (
        f"Hoạt động đã bị hủy: {activity.title}",
        f"Ban tổ chức đã hủy hoạt động này. Hãy chuyển trạng thái sang “Rút lui” trong {tail}",
    )
