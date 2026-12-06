"""Pure time helpers of the tracker (start/end of an activity or of the selected sessions).

Owner: M8 | Layer: L5 | Status: implemented
Private to this module: other modules must not import it. (The profile package has its own
copy of the session-time rule in profile/schedule.py: packages never import each other's
private files, IO-02.)
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.contracts.activity import ActivityDTO, SessionDTO

DEFAULT_SESSION_DURATION = timedelta(hours=2)


def as_utc(value: datetime) -> datetime:
    """[pure] datetime → aware UTC (naive coi là UTC).

    >>> as_utc(datetime(2026, 1, 1)).tzinfo is UTC
    True
    """
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def chosen_sessions(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None
) -> list[SessionDTO]:
    """[pure] Các buổi user đã chọn (không chọn → mọi buổi), theo thứ tự của activity.

    Đầu vào: activity, selected_session_ids.
    Đầu ra: list[SessionDTO].
    Cam kết: id không thuộc activity bị bỏ qua.
    Lỗi: không có.
    Tác dụng: không có.
    """
    chosen = set(selected_session_ids or [])
    sessions = [s for s in activity.sessions if s.id in chosen]
    return sessions or list(activity.sessions)


def attendance_start(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> datetime | None:
    """[pure] Mốc sớm nhất được phép đánh dấu "Đã tham gia".

    Đầu vào: activity, selected_session_ids.
    Đầu ra: giờ bắt đầu sớm nhất của buổi đã chọn (hoặc của hoạt động); None nếu chưa rõ ngày hoặc đang tạm hoãn.
    Cam kết: buổi chỉ có ngày → 00:00 giờ VN của ngày đó (cách lưu của M6, IO-33).
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return None
    starts = [
        as_utc(s.start_at) for s in chosen_sessions(activity, selected_session_ids) if s.start_at
    ]
    if starts:
        return min(starts)
    return as_utc(activity.start_at) if activity.start_at else None


def activity_end(activity: ActivityDTO) -> datetime | None:
    """[pure] Thời điểm hoạt động kết thúc (dùng để chặn lên kế hoạch lại, payload M4).

    Đầu vào: activity.
    Đầu ra: max(end_at, kết thúc các buổi); thiếu → bắt đầu + 2 giờ; None nếu chưa rõ ngày hoặc đang tạm hoãn.
    Cam kết: không đoán thêm.
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return None
    candidates: list[datetime] = []
    if activity.end_at:
        candidates.append(as_utc(activity.end_at))
    for s in activity.sessions:
        if s.end_at:
            candidates.append(as_utc(s.end_at))
        elif s.start_at:
            candidates.append(as_utc(s.start_at) + DEFAULT_SESSION_DURATION)
    if candidates:
        return max(candidates)
    if activity.start_at:
        return as_utc(activity.start_at) + DEFAULT_SESSION_DURATION
    return None


def timed_starts(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> list[tuple[UUID | None, datetime, str | None]]:
    """[pure] (session_id, giờ bắt đầu, nhãn buổi) của các buổi đã rõ GIỜ — dùng cho nhắc nhở.

    Đầu vào: activity, selected_session_ids.
    Đầu ra: danh sách; hoạt động không có buổi → (None, start_at, None) nếu rõ giờ; [] nếu đang tạm hoãn.
    Cam kết: buổi chỉ có ngày bị bỏ qua (không nhắc giờ đoán).
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return []
    if not activity.sessions:
        if activity.start_at and activity.start_has_time:
            return [(None, as_utc(activity.start_at), None)]
        return []
    return [
        (s.id, as_utc(s.start_at), s.label)
        for s in chosen_sessions(activity, selected_session_ids)
        if s.start_at and s.start_has_time
    ]
