"""Weekly slot expansion and busy-interval merge.

Owner: M8 | Layer: L4 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Every function here is pure (no DB, no clock, no file reads at call time, IO-18). The service
(`service.py`) loads rows and calls these helpers; `conflicts.py` reuses the timing rules.
Times: weekly slots are local wall-clock times (IO-35) and are converted with LOCAL_TZ;
everything returned is aware UTC (IO-31); intervals are half-open [start, end) (IO-34).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.common import Interval
from app.contracts.enums import BusySlotKind, IntervalKind
from app.contracts.profile import BusySlotCreate
from app.core.errors import ValidationError
from app.core.timeutil import LOCAL_TZ

# M08 §7 / spec §6.6.7: a session without an end is assumed to last 2 hours.
DEFAULT_SESSION_DURATION = timedelta(hours=2)
# ADR-12: Google busy blocks within ±5 min of the checked activity's own session are "itself".
SELF_CONFLICT_TOLERANCE = timedelta(minutes=5)
MAX_LABEL_LENGTH = 80


def invalid_kind_error() -> ValidationError:
    """[pure] Lỗi chuẩn cho loại lịch bận không hợp lệ (dùng chung form và validate_slot).

    Đầu vào: không có.
    Đầu ra: ValidationError (tiếng Việt, details theo trường "kind").
    Cam kết: cùng một thông báo ở route và ở service (bug #15).
    Lỗi: không có.
    Tác dụng: không có.

    >>> invalid_kind_error().details["kind"]
    'Chỉ chọn lịch hằng tuần hoặc lịch bận một lần.'
    """
    return ValidationError(
        "Loại lịch bận không hợp lệ.",
        details={"kind": "Chỉ chọn lịch hằng tuần hoặc lịch bận một lần."},
    )


@dataclass(frozen=True)
class TimedRange:
    """One timed piece of an activity (a session or the overall range). Internal value type."""

    session_id: UUID | None  # None = overall range of an activity without sessions
    start: datetime
    end: datetime
    end_assumed: bool  # True when the end was missing and start + 2 h was used


def as_utc(value: datetime) -> datetime:
    """[pure] Chuẩn hóa datetime về UTC aware (naive được coi là UTC, ví dụ SQLite trả về).

    Đầu vào: value.
    Đầu ra: datetime aware UTC.
    Cam kết: không đổi thời điểm của giá trị aware.
    Lỗi: không có.
    Tác dụng: không có.

    >>> as_utc(datetime(2026, 1, 1, 7, 0)).tzinfo is UTC
    True
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """[pure] Hai khoảng nửa mở [a_start, a_end) và [b_start, b_end) có giao nhau không.

    Đầu vào: bốn mốc thời gian aware.
    Đầu ra: bool; chạm mép (end == start) KHÔNG tính là trùng (IO-34).
    Cam kết: đối xứng.
    Lỗi: không có.
    Tác dụng: không có.

    >>> t = datetime(2026, 11, 21, tzinfo=UTC)
    >>> overlaps(t, t + timedelta(hours=1), t + timedelta(hours=1), t + timedelta(hours=2))
    False
    """
    return a_start < b_end and b_start < a_end


def validate_slot(slot: BusySlotCreate, *, now: datetime) -> BusySlotCreate:
    """[pure] Kiểm tra và chuẩn hóa một lịch bận trước khi lưu.

    Đầu vào: BusySlotCreate từ form hoặc từ timetable import; now = thời điểm hiện tại (aware,
             do người gọi truyền vào, hàm không đọc đồng hồ).
    Đầu ra: BusySlotCreate mới: nhãn đã trim (rỗng → None), start_at/end_at đổi về UTC.
    Cam kết: weekly có weekday 0–6 và start_time < end_time (không qua nửa đêm, M08 §8);
             one_off có start_at < end_at aware; hai dạng không trộn lẫn (CHECK kind_fields).
             one_off đã kết thúc (end_at <= now) bị từ chối; đang diễn ra hoặc ở tương lai thì nhận
             (#17); lịch hằng tuần không bị ảnh hưởng.
             Loại khác weekly/one_off bị từ chối với "Loại lịch bận không hợp lệ.".
    Lỗi: ValidationError với details theo tên trường (end_at khi lịch đã kết thúc).
    Tác dụng: không có.
    """
    label = (slot.label or "").strip() or None
    if label is not None and len(label) > MAX_LABEL_LENGTH:
        raise ValidationError(
            "Nhãn lịch bận quá dài.", details={"label": f"Tối đa {MAX_LABEL_LENGTH} ký tự."}
        )
    errors: dict[str, str] = {}
    if slot.kind == BusySlotKind.WEEKLY:
        if slot.weekday is None or not 0 <= slot.weekday <= 6:
            errors["weekday"] = "Hãy chọn thứ trong tuần."
        if slot.start_time is None:
            errors["start_time"] = "Hãy nhập giờ bắt đầu."
        if slot.end_time is None:
            errors["end_time"] = "Hãy nhập giờ kết thúc."
        if slot.start_at is not None or slot.end_at is not None:
            errors["kind"] = "Lịch hằng tuần không có ngày giờ cụ thể."
        if (
            not errors
            and slot.start_time is not None
            and slot.end_time is not None
            and slot.start_time >= slot.end_time
        ):
            errors["end_time"] = (
                "Giờ kết thúc phải sau giờ bắt đầu; lịch bận không được kéo qua nửa đêm."
            )
        if errors:
            raise ValidationError("Lịch bận hằng tuần chưa hợp lệ.", details=errors)
        return BusySlotCreate(
            kind=BusySlotKind.WEEKLY,
            weekday=slot.weekday,
            start_time=slot.start_time,
            end_time=slot.end_time,
            label=label,
        )
    if slot.kind != BusySlotKind.ONE_OFF:  # defensive: only weekly / one_off exist (#15)
        raise invalid_kind_error()
    if slot.start_at is None:
        errors["start_at"] = "Hãy nhập thời điểm bắt đầu."
    if slot.end_at is None:
        errors["end_at"] = "Hãy nhập thời điểm kết thúc."
    if slot.weekday is not None or slot.start_time is not None or slot.end_time is not None:
        errors["kind"] = "Lịch bận một lần không dùng thứ trong tuần."
    if errors or slot.start_at is None or slot.end_at is None:
        raise ValidationError("Lịch bận một lần chưa hợp lệ.", details=errors)
    if slot.start_at.tzinfo is None or slot.end_at.tzinfo is None:
        raise ValidationError(
            "Lịch bận một lần chưa hợp lệ.", details={"start_at": "Thiếu múi giờ."}
        )
    if slot.start_at >= slot.end_at:
        raise ValidationError(
            "Lịch bận một lần chưa hợp lệ.",
            details={"end_at": "Thời điểm kết thúc phải sau thời điểm bắt đầu."},
        )
    if slot.end_at <= now:
        raise ValidationError(
            "Lịch bận này đã kết thúc.",
            details={"end_at": "Chỉ nhập lịch bận chưa diễn ra hoặc đang diễn ra."},
        )
    return BusySlotCreate(
        kind=BusySlotKind.ONE_OFF,
        start_at=as_utc(slot.start_at),
        end_at=as_utc(slot.end_at),
        label=label,
    )


def expand_weekly(
    weekday: int,
    start_time: time,
    end_time: time,
    label: str | None,
    term_start: date,
    term_end: date,
    window_start: datetime,
    window_end: datetime,
) -> list[Interval]:
    """[pure] Bung một lịch học hằng tuần thành các khoảng bận theo từng ngày.

    Đầu vào: weekday (0 = Thứ Hai), giờ địa phương, ngày học kỳ, cửa sổ [window_start, window_end).
    Đầu ra: list[Interval] kind=class (UTC), chỉ những ngày nằm trong học kỳ VÀ giao cửa sổ.
    Cam kết: ngày ngoài học kỳ bị bỏ qua (M08 §8); mỗi ngày đúng weekday một khoảng.
    Lỗi: không có.
    Tác dụng: không có.

    >>> w0 = datetime(2026, 11, 16, tzinfo=UTC); w1 = w0 + timedelta(days=7)
    >>> [i.start.isoformat() for i in expand_weekly(0, time(7, 30), time(9, 30), "CTDL",
    ...     date(2026, 9, 1), date(2027, 1, 15), w0, w1)]
    ['2026-11-16T00:30:00+00:00']
    """
    first = max(window_start.astimezone(LOCAL_TZ).date(), term_start)
    last = min(window_end.astimezone(LOCAL_TZ).date(), term_end)
    result: list[Interval] = []
    day = first
    while day <= last:
        if day.weekday() == weekday:
            start = datetime.combine(day, start_time, LOCAL_TZ).astimezone(UTC)
            end = datetime.combine(day, end_time, LOCAL_TZ).astimezone(UTC)
            if overlaps(start, end, window_start, window_end):
                result.append(Interval(start=start, end=end, kind=IntervalKind.CLASS, label=label))
        day += timedelta(days=1)
    return result


def one_off_interval(start_at: datetime, end_at: datetime, label: str | None) -> Interval:
    """[pure] Lịch bận một lần → Interval kind=busy (UTC).

    Đầu vào: start_at < end_at, label.
    Đầu ra: Interval.
    Cam kết: giữ nguyên thời điểm, đổi về UTC.
    Lỗi: không có.
    Tác dụng: không có.
    """
    return Interval(start=as_utc(start_at), end=as_utc(end_at), kind=IntervalKind.BUSY, label=label)


def session_range(session: SessionDTO) -> TimedRange | None:
    """[pure] Khoảng thời gian của một buổi; None khi chưa rõ giờ bắt đầu.

    Đầu vào: SessionDTO.
    Đầu ra: TimedRange (thiếu giờ kết thúc → bắt đầu + 2 giờ, end_assumed=True) hoặc None.
    Cam kết: buổi chỉ có ngày (start_has_time=False) là "chưa rõ giờ" — không bao giờ đoán giờ.
    Lỗi: không có.
    Tác dụng: không có.
    """
    if session.start_at is None or not session.start_has_time:
        return None
    start = as_utc(session.start_at)
    if session.end_at is not None and as_utc(session.end_at) > start:
        return TimedRange(session.id, start, as_utc(session.end_at), False)
    return TimedRange(session.id, start, start + DEFAULT_SESSION_DURATION, True)


def overall_range(activity: ActivityDTO, *, allow_multi_day: bool) -> TimedRange | None:
    """[pure] Khoảng tổng thể của hoạt động không có buổi; None khi chưa rõ giờ.

    Đầu vào: activity; allow_multi_day (chỉ True khi phải tham dự liên tục, M08 §7 bước 5).
    Đầu ra: TimedRange hoặc None.
    Cam kết: khoảng nhiều ngày không chặn cả ngày, trừ khi allow_multi_day=True.
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.start_at is None or not activity.start_has_time:
        return None
    start = as_utc(activity.start_at)
    if activity.end_at is not None and as_utc(activity.end_at) > start:
        end = as_utc(activity.end_at)
        same_day = start.astimezone(LOCAL_TZ).date() == end.astimezone(LOCAL_TZ).date()
        if not same_day and not allow_multi_day:
            return None
        return TimedRange(None, start, end, False)
    return TimedRange(None, start, start + DEFAULT_SESSION_DURATION, True)


def activity_ranges(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> list[TimedRange]:
    """[pure] Các khoảng đã rõ giờ mà user sẽ bận nếu tham gia hoạt động.

    Đầu vào: activity, selected_session_ids (rỗng/None = mọi buổi).
    Đầu ra: list[TimedRange]; hoạt động không có buổi → khoảng tổng thể (nếu rõ giờ).
    Cam kết: buổi chưa rõ giờ bị bỏ qua (không bao giờ đoán giờ).
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return []
    if not activity.sessions:
        overall = overall_range(activity, allow_multi_day=True)
        return [overall] if overall else []
    chosen = set(selected_session_ids or [])
    sessions = [s for s in activity.sessions if not chosen or s.id in chosen]
    return [r for r in (session_range(s) for s in sessions) if r is not None]


def activity_busy_intervals(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> list[Interval]:
    """[pure] Hoạt động khác đã lên kế hoạch → Interval kind=activity, label = tên hoạt động.

    Đầu vào: activity, selected_session_ids.
    Đầu ra: list[Interval] (hiển thị "Hoạt động khác: <tên>").
    Cam kết: chỉ các khoảng đã rõ giờ.
    Lỗi: không có.
    Tác dụng: không có.
    """
    return [
        Interval(start=r.start, end=r.end, kind=IntervalKind.ACTIVITY, label=activity.title)
        for r in activity_ranges(activity, selected_session_ids)
    ]


def activity_window(activity: ActivityDTO) -> tuple[datetime, datetime] | None:
    """[pure] Khoảng bao [sớm nhất, muộn nhất) của mọi phần đã rõ giờ; None nếu chưa rõ giờ.

    Đầu vào: activity.
    Đầu ra: (start, end) UTC hoặc None (giá trị nội bộ của module, không qua biên module).
    Cam kết: dùng để giới hạn truy vấn lịch bận.
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return None
    ranges = [r for r in (session_range(s) for s in activity.sessions) if r is not None]
    overall = overall_range(activity, allow_multi_day=True)
    if overall is not None:
        ranges.append(overall)
    if not ranges:
        return None
    return min(r.start for r in ranges), max(r.end for r in ranges)


def drop_self_conflicts(google: list[Interval], activity: ActivityDTO) -> list[Interval]:
    """[pure] Bỏ khối bận Google chính là hoạt động đang xét (ADR-12, ±5 phút).

    Đầu vào: google (kind=google), activity đang kiểm tra trùng lịch.
    Đầu ra: danh sách đã lọc.
    Cam kết: chỉ bỏ khối có CẢ đầu và cuối lệch ≤ 5 phút so với một buổi của activity.
    Lỗi: không có.
    Tác dụng: không có.
    """
    own = [r for r in (session_range(s) for s in activity.sessions) if r is not None]
    overall = overall_range(activity, allow_multi_day=True)
    if overall is not None:
        own.append(overall)
    if not own:
        return list(google)

    def is_self(block: Interval) -> bool:
        return any(
            abs(block.start - r.start) <= SELF_CONFLICT_TOLERANCE
            and abs(block.end - r.end) <= SELF_CONFLICT_TOLERANCE
            for r in own
        )

    return [b for b in google if b.kind != IntervalKind.GOOGLE or not is_self(b)]
