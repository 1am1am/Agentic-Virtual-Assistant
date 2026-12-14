"""detect_conflict (pure, spec §6.6.7).

Owner: M8 | Layer: L4 | Status: implemented
Private to this module: other modules must not import it (they call profile.service).
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Algorithm (M08 §7 "Conflict detection"):
1. Build attendance OPTIONS. An option is the set of sessions the student must attend:
   all_sessions -> one option with every session (no sessions: the overall range, may span days);
   any_one_session -> one option per session; specific_sessions -> the selected sessions as one
   option, else one option per session; unknown -> one option per session (result capped at
   `partial`). A selection also narrows any_one/unknown to the chosen sessions.
   No sessions at all -> the overall range is the only option (multi-day only for all_sessions).
2. An option is TIMED when every session in it has a start time; a missing end = start + 2 h.
3. No timed option -> `unknown` ("Chưa rõ thời gian nên chưa kiểm tra được trùng lịch").
   HARD RULE: the result is never `conflict` while a needed time is unknown.
4. Half-open overlap. All options conflict -> `conflict`; some -> `partial` (feasible sessions
   listed); none -> `no_conflict`. `conflicts_with` lists the busy sources (deduplicated).
"""

from dataclasses import dataclass
from uuid import UUID

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.common import ConflictSource, Interval
from app.contracts.enums import AttendanceRequirement, ConflictStatus, IntervalKind
from app.contracts.profile import ConflictResult
from app.core.timeutil import LOCAL_TZ
from app.modules.profile.schedule import TimedRange, overall_range, overlaps, session_range

MSG_UNKNOWN = "Chưa rõ thời gian nên chưa kiểm tra được trùng lịch"
MSG_POSTPONED = "Chưa thể kiểm tra trùng lịch vì hoạt động đang tạm hoãn."
MSG_NO_CONFLICT = "Không trùng lịch"
MSG_END_ASSUMED = " Một số buổi chưa có giờ kết thúc nên tạm tính 2 giờ."
NO_GOOGLE_SUFFIX = " (chưa có lịch Google)"

_SOURCE_LABELS: dict[IntervalKind, str] = {
    IntervalKind.CLASS: "Lịch học",
    IntervalKind.BUSY: "Lịch bận",
    IntervalKind.GOOGLE: "Lịch Google",
    IntervalKind.ACTIVITY: "Hoạt động khác",
}


@dataclass(frozen=True)
class _Option:
    sessions: tuple[SessionDTO, ...]  # empty = the overall range of an activity without sessions
    ranges: tuple[TimedRange, ...] | None  # None = option is not timed


def source_label(source: ConflictSource) -> str:
    """[pure] Nhãn hiển thị của một nguồn trùng lịch (Frontend doc §5).

    Đầu vào: ConflictSource.
    Đầu ra: "Lịch học: CTDL", "Lịch bận", "Lịch Google", "Hoạt động khác: Ngày hội X"...
    Cam kết: Lịch Google không bao giờ kèm chi tiết (chỉ lưu khoảng bận, INV-13).
    Lỗi: không có.
    Tác dụng: không có.

    >>> source_label(ConflictSource(kind=IntervalKind.CLASS, label="CTDL"))
    'Lịch học: CTDL'
    """
    base = _SOURCE_LABELS[source.kind]
    if source.label and source.kind != IntervalKind.GOOGLE:
        return f"{base}: {source.label}"
    return base


def _session_text(session: SessionDTO, same_day_twice: bool) -> str:
    if session.start_at is None:
        return f"buổi {session.label}" if session.label else "một buổi"
    local = session.start_at.astimezone(LOCAL_TZ)
    text = f"buổi {local:%d/%m}"
    return f"{text} {local:%H:%M}" if same_day_twice and session.start_has_time else text


def _feasible_text(sessions: list[SessionDTO]) -> str:
    days = [s.start_at.astimezone(LOCAL_TZ).date() for s in sessions if s.start_at is not None]
    repeated = {d for d in days if days.count(d) > 1}
    parts = []
    for s in sessions:
        twice = s.start_at is not None and s.start_at.astimezone(LOCAL_TZ).date() in repeated
        parts.append(_session_text(s, twice))
    return ", ".join(parts)


def _build_options(activity: ActivityDTO, selected_session_ids: list[UUID] | None) -> list[_Option]:
    requirement = activity.attendance_requirement
    if not activity.sessions:
        overall = overall_range(
            activity, allow_multi_day=requirement == AttendanceRequirement.ALL_SESSIONS
        )
        return [_Option((), (overall,) if overall else None)]
    by_id = {s.id: s for s in activity.sessions}
    selected = [by_id[i] for i in (selected_session_ids or []) if i in by_id]
    if requirement == AttendanceRequirement.ALL_SESSIONS:
        groups = [list(activity.sessions)]
    elif requirement == AttendanceRequirement.SPECIFIC_SESSIONS and selected:
        groups = [selected]
    else:  # any_one_session, unknown, specific_sessions without a selection
        groups = [[s] for s in (selected or activity.sessions)]
    options = []
    for group in groups:
        ranges = [session_range(s) for s in group]
        timed = None if any(r is None for r in ranges) else tuple(r for r in ranges if r)
        options.append(_Option(tuple(group), timed))
    return options


def _dedupe_sources(blocks: list[Interval]) -> list[ConflictSource]:
    seen: list[ConflictSource] = []
    for block in blocks:
        label = None if block.kind == IntervalKind.GOOGLE else block.label
        source = ConflictSource(kind=block.kind, label=label)
        if source not in seen:
            seen.append(source)
    return seen


def detect_conflict(
    busy: list[Interval], activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> ConflictResult:
    """[pure] Bắt trùng lịch giữa một hoạt động và danh sách khoảng bận.

    Đầu vào: busy (Interval đã gộp từ get_busy_intervals), activity, selected_session_ids.
    Đầu ra: ConflictResult(status, feasible_session_ids, conflicting_session_ids,
            conflicts_with, message_vi).
    Cam kết: KHÔNG BAO GIỜ trả về "conflict" khi chưa rõ giờ (REC-02); nửa mở [start, end);
             tất định, không đọc đồng hồ/DB/file.
    Lỗi: không có.
    Tác dụng: không có.
    """
    if activity.schedule_postponed:
        return ConflictResult(
            status=ConflictStatus.UNKNOWN,
            feasible_session_ids=[],
            conflicting_session_ids=[],
            conflicts_with=[],
            message_vi=MSG_POSTPONED,
        )
    options = _build_options(activity, selected_session_ids)
    timed = [o for o in options if o.ranges is not None]
    has_untimed = len(timed) < len(options)
    if not timed:
        return ConflictResult(
            status=ConflictStatus.UNKNOWN,
            feasible_session_ids=[],
            conflicting_session_ids=[],
            conflicts_with=[],
            message_vi=MSG_UNKNOWN,
        )

    hit_blocks: list[Interval] = []
    conflicting_ids: list[UUID] = []
    free_options: list[_Option] = []
    end_assumed = False
    for option in timed:
        option_hit = False
        for r in option.ranges or ():
            end_assumed = end_assumed or r.end_assumed
            blocks = [b for b in busy if overlaps(r.start, r.end, b.start, b.end)]
            if blocks:
                option_hit = True
                hit_blocks.extend(blocks)
                if r.session_id is not None and r.session_id not in conflicting_ids:
                    conflicting_ids.append(r.session_id)
        if not option_hit:
            free_options.append(option)

    feasible_sessions: list[SessionDTO] = []
    for option in free_options:
        for s in option.sessions:
            if s not in feasible_sessions:
                feasible_sessions.append(s)
    sources = _dedupe_sources(hit_blocks)
    labels = ", ".join(source_label(s) for s in sources)
    note = MSG_END_ASSUMED if end_assumed else ""

    if not hit_blocks:
        status, message = ConflictStatus.NO_CONFLICT, MSG_NO_CONFLICT
    elif free_options:
        status = ConflictStatus.PARTIAL
        message = f"Trùng một phần ({labels})."
        if feasible_sessions:
            message += f" Bạn có thể tham gia {_feasible_text(feasible_sessions)}."
    elif has_untimed:
        # Every timed option conflicts, but some option has no time yet: never say "conflict".
        status = ConflictStatus.UNKNOWN
        message = (
            "Các buổi đã rõ giờ đều trùng lịch "
            f"({labels}); một số buổi chưa rõ thời gian nên chưa kết luận được."
        )
    elif activity.attendance_requirement == AttendanceRequirement.UNKNOWN and len(timed) > 1:
        # Unknown requirement: we do not know that every session is needed -> capped at partial.
        status = ConflictStatus.PARTIAL
        message = (
            f"Trùng một phần ({labels}). Mọi buổi đều trùng lịch nhưng chưa rõ "
            "có cần tham dự tất cả hay không."
        )
    else:
        status, message = ConflictStatus.CONFLICT, f"Trùng lịch: {labels}."

    return ConflictResult(
        status=status,
        feasible_session_ids=[s.id for s in feasible_sessions],
        conflicting_session_ids=conflicting_ids,
        conflicts_with=sources,
        message_vi=message + note,
    )
