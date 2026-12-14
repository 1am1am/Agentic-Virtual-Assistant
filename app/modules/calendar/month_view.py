"""Pure month-grid calendar helpers and DTOs (no cross-module imports).

Owner: M7 | Layer: L2 | Status: implemented (Plan 5)
Private to this module: other modules must not import it.
Allowed imports: stdlib, app.contracts.*, app.core.* only (IO-05 / test_layering.py).
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from app.contracts.activity import ActivityDTO, ActivitySummaryDTO, SessionDTO
from app.contracts.common import Interval
from app.contracts.drl import EvaluationDTO
from app.contracts.enums import (
    ActivityStatus,
    DRLBasis,
    IntervalKind,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.recommendation import RecommendationItem
from app.contracts.tracker import ParticipationDTO
from app.core import timeutil
from app.core.errors import NotFoundError

LAYER_ORDER: tuple[str, ...] = ("tracked", "recommended", "busy", "all")
DEFAULT_LAYERS: frozenset[str] = frozenset({"tracked", "recommended", "busy"})
_VALID_LAYERS: frozenset[str] = frozenset(LAYER_ORDER)

LAYER_LABELS_VI: dict[str, str] = {
    "tracked": "Đang theo dõi",
    "recommended": "Được gợi ý",
    "busy": "Lịch bận",
    "all": "Hoạt động khác",
}

PARTICIPATION_STATUS_LABELS: dict[ParticipationStatus, str] = {
    ParticipationStatus.INTERESTED: "Quan tâm",
    ParticipationStatus.PLANNED: "Dự định tham gia",
    ParticipationStatus.REGISTERED: "Đã đăng ký",
    ParticipationStatus.ATTENDED: "Đã tham gia",
    ParticipationStatus.CONFIRMED: "Đã xác nhận",
    ParticipationStatus.NOT_AWARDED: "Không được cộng điểm",
    ParticipationStatus.MISSED: "Vắng mặt",
    ParticipationStatus.WITHDRAWN: "Rút lui",
}

WEEKDAY_SHORT_VI: tuple[str, ...] = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")
WEEKDAY_FULL_VI: tuple[str, ...] = (
    "Thứ Hai",
    "Thứ Ba",
    "Thứ Tư",
    "Thứ Năm",
    "Thứ Sáu",
    "Thứ Bảy",
    "Chủ Nhật",
)

_CELL_PRIORITY: dict[str, int] = {
    "tracked": 0,
    "busy": 1,
    "recommended": 2,
    "all": 3,
}
_BUSY_INTERVAL_KINDS: frozenset[IntervalKind] = frozenset(
    {IntervalKind.CLASS, IntervalKind.BUSY, IntervalKind.GOOGLE}
)
_MONTH_RE = re.compile(r"(\d{4})-(\d{2})")
_DAY_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MIN_YEAR = 1900
_MAX_YEAR = 2100


@dataclass(frozen=True)
class MonthGridBounds:
    """Boundaries and navigation metadata for a Monday-first Vietnamese month grid."""

    year: int
    month: int
    month_start: date
    month_end: date
    grid_start: date
    grid_end: date
    range_start_utc: datetime
    range_end_utc: datetime
    prev_month: str
    next_month: str
    current_month: str
    month_label_vi: str


@dataclass(frozen=True)
class BusyRange:
    """One busy time range inside the merged "Bận" pill of a day."""

    time_range_label: str
    detail_text: str


@dataclass(frozen=True)
class CalendarPill:
    """A single day-cell item: an activity session, or all busy time of one day."""

    layer: str
    kind: str
    title: str
    local_date: date
    start_at: datetime | None
    end_at: datetime | None
    has_time: bool
    time_label: str
    time_range_label: str
    activity_id: UUID | None = None
    session_id: UUID | None = None
    session_label: str | None = None
    participation_id: UUID | None = None
    participation_status: ParticipationStatus | None = None
    category_code: str | None = None
    color_class: str = "cq-cal-pill--tracked"
    modal_url: str | None = None
    detail_text: str | None = None
    tooltip: str = ""
    layer_label: str = ""
    cancelled: bool = False
    postponed: bool = False
    busy_ranges: tuple[BusyRange, ...] = ()


@dataclass(frozen=True)
class DayCellPills:
    """Prioritized and capped pills for a single day cell."""

    visible: list[CalendarPill]
    overflow_count: int
    compact_overflow_count: int
    total_count: int


@dataclass(frozen=True)
class WeekSpanBar:
    """A multi-day activity bar spanning 2..7 consecutive days within one grid week."""

    pill: CalendarPill
    start_col: int
    span: int
    lane: int
    continues_prev: bool = False
    continues_next: bool = False


@dataclass(frozen=True)
class DayCell:
    """Rendered cell state for one date in the month grid."""

    date: date
    day_iso: str
    day_num: int
    in_month: bool
    is_today: bool
    weekday_full_vi: str
    pills: DayCellPills
    day_url: str
    spanned_keys: frozenset[tuple[UUID | None, UUID | None, str]] = frozenset()
    span_lanes: int = 0


@dataclass(frozen=True)
class MonthGrid:
    """Complete month grid ready for template rendering."""

    bounds: MonthGridBounds
    today: date
    active_layers: frozenset[str]
    weeks: list[list[DayCell]]
    total_pills: int
    has_any_events: bool
    week_spans: list[list[WeekSpanBar]] = field(default_factory=list)
    week_span_lanes: list[int] = field(default_factory=list)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_month(raw: str | None, today: date) -> tuple[int, int]:
    """Parse ``YYYY-MM`` into ``(year, month)``, falling back safely to ``today``'s month."""
    if raw is None:
        return today.year, today.month
    match = _MONTH_RE.fullmatch(raw.strip())
    if not match:
        return today.year, today.month
    year = int(match.group(1))
    month = int(match.group(2))
    if not (_MIN_YEAR <= year <= _MAX_YEAR and 1 <= month <= 12):
        return today.year, today.month
    return year, month


def parse_day_iso(raw: str) -> date:
    """Parse strict ``YYYY-MM-DD``; anything else is a page that does not exist."""
    text = raw.strip()
    if not _DAY_RE.fullmatch(text):
        raise NotFoundError("Không tìm thấy ngày này trên lịch.")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise NotFoundError("Không tìm thấy ngày này trên lịch.") from exc
    if not (_MIN_YEAR <= parsed.year <= _MAX_YEAR):
        raise NotFoundError("Không tìm thấy ngày này trên lịch.")
    return parsed


def parse_layers(raw_values: list[str] | None, *, submitted: bool = False) -> frozenset[str]:
    """Parse repeated or comma-separated layer parameters with safe defaults."""
    if not raw_values:
        return frozenset() if submitted else DEFAULT_LAYERS
    # An explicit empty value (``?layers=``) turns every layer off.
    if not any(raw.strip() for raw in raw_values):
        return frozenset()
    parsed: set[str] = set()
    for raw in raw_values:
        for token in raw.split(","):
            cleaned = token.strip().lower()
            if cleaned in _VALID_LAYERS:
                parsed.add(cleaned)
    if not parsed and not submitted:
        return DEFAULT_LAYERS
    return frozenset(parsed)


def build_calendar_url(month: str, layers: frozenset[str]) -> str:
    """Build canonical ``/calendar?...`` URL preserving selected layers."""
    ordered = [layer for layer in LAYER_ORDER if layer in layers]
    if ordered:
        return f"/calendar?month={month}&layers={','.join(ordered)}"
    return f"/calendar?month={month}&layers_submitted=true"


def build_day_url(day_iso: str, layers: frozenset[str]) -> str:
    """Build ``/calendar/day/{day_iso}?...`` URL preserving selected layers."""
    ordered = [layer for layer in LAYER_ORDER if layer in layers]
    if ordered:
        return f"/calendar/day/{day_iso}?layers={','.join(ordered)}"
    return f"/calendar/day/{day_iso}?layers_submitted=true"


def day_utc_bounds(day: date) -> tuple[datetime, datetime]:
    """Return half-open UTC bounds ``[day_start_utc, day_end_utc)`` for a VN calendar day."""
    start_utc = datetime.combine(day, time.min, tzinfo=timeutil.LOCAL_TZ).astimezone(UTC)
    end_utc = datetime.combine(
        day + timedelta(days=1), time.min, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)
    return start_utc, end_utc


def month_grid_bounds(year: int, month: int) -> MonthGridBounds:
    """Compute Monday-first grid bounds and UTC range for ``year`` and ``month`` in VN time."""
    last_day = calendar.monthrange(year, month)[1]
    month_start = date(year, month, 1)
    month_end = date(year, month, last_day)
    grid_start = month_start - timedelta(days=month_start.weekday())
    grid_end = month_end + timedelta(days=6 - month_end.weekday())

    range_start_utc = datetime.combine(grid_start, time.min, tzinfo=timeutil.LOCAL_TZ).astimezone(
        UTC
    )
    range_end_utc = datetime.combine(
        grid_end + timedelta(days=1), time.min, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)

    prev_year, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_year, next_m = (year + 1, 1) if month == 12 else (year, month + 1)

    return MonthGridBounds(
        year=year,
        month=month,
        month_start=month_start,
        month_end=month_end,
        grid_start=grid_start,
        grid_end=grid_end,
        range_start_utc=range_start_utc,
        range_end_utc=range_end_utc,
        prev_month=f"{prev_year:04d}-{prev_m:02d}",
        next_month=f"{next_year:04d}-{next_m:02d}",
        current_month=f"{year:04d}-{month:02d}",
        month_label_vi=f"Tháng {month:02d} / {year:04d}",
    )


def primary_drl_category(evaluation: EvaluationDTO | None) -> str | None:
    """Pick the primary ĐRL category code (e.g. ``C1``–``C5``) from an evaluation."""
    if evaluation is None or not evaluation.options:
        return None
    candidates = [
        opt for opt in evaluation.options if opt.category_code and opt.basis != DRLBasis.UNKNOWN
    ]
    if not candidates:
        candidates = [opt for opt in evaluation.options if opt.category_code]
    if not candidates:
        return None

    def _opt_key(opt: object) -> tuple[int, int, float, str]:
        basis_rank = 0 if getattr(opt, "basis", None) == DRLBasis.EXPLICIT else 1
        role = getattr(opt, "role_condition", None)
        role_rank = 0 if role in (None, ParticipantRole.PARTICIPANT) else 1
        pmax = getattr(opt, "points_max", None)
        pmin = getattr(opt, "points_min", None)
        points_val = float(pmax if pmax is not None else (pmin if pmin is not None else 0.0))
        code = str(getattr(opt, "category_code", "")).strip().upper()
        return (basis_rank, role_rank, -points_val, code)

    best = min(candidates, key=_opt_key)
    code = (best.category_code or "").strip().upper()
    return code or None


def _format_day_times(
    day: date,
    start_at: datetime,
    end_at: datetime | None,
    *,
    has_time: bool,
) -> tuple[str, str]:
    """Return ``(compact_pill_time, detailed_range_time)`` for ``day`` in ``Asia/Ho_Chi_Minh``."""
    if not has_time:
        return "", "Cả ngày"
    start_local = timeutil.to_local(_as_utc(start_at))
    end_local = timeutil.to_local(_as_utc(end_at)) if end_at is not None else None
    start_date = start_local.date()

    if end_local is not None and end_local > start_local:
        end_date = (end_local - timedelta(microseconds=1)).date()
    else:
        end_date = start_date

    if start_date == end_date == day:
        compact = f"{start_local:%H:%M}"
        if end_local is not None and end_local > start_local:
            return compact, f"{start_local:%H:%M}–{end_local:%H:%M}"
        return compact, compact
    if day == start_date:
        compact = f"{start_local:%H:%M}"
        return compact, f"Từ {start_local:%H:%M}"
    if day == end_date and end_local is not None:
        return "00:00", f"Đến {end_local:%H:%M}"
    return "", "Cả ngày"


def _local_day_span(
    start_at: datetime, end_at: datetime | None, range_start: date, range_end: date
) -> list[date]:
    start_local = timeutil.to_local(_as_utc(start_at))
    start_day = start_local.date()
    if end_at is not None:
        end_local = timeutil.to_local(_as_utc(end_at))
        if end_local > start_local:
            end_day = (end_local - timedelta(microseconds=1)).date()
        else:
            end_day = start_day
    else:
        end_day = start_day
    first = max(start_day, range_start)
    last = min(end_day, range_end)
    if last < first:
        return []
    days: list[date] = []
    cur = first
    while cur <= last:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _activity_slices(
    activity: ActivitySummaryDTO | ActivityDTO,
    selected_session_ids: Sequence[UUID] | None = None,
) -> list[tuple[SessionDTO | None, datetime, datetime | None, bool]]:
    """Expand an activity into dated slices (per session, or overall range if no sessions)."""
    if isinstance(activity, ActivityDTO) and activity.sessions:
        selected = set(selected_session_ids or ())
        sessions = (
            [s for s in activity.sessions if s.id in selected] if selected else activity.sessions
        )
        if not sessions:
            sessions = activity.sessions
        slices: list[tuple[SessionDTO | None, datetime, datetime | None, bool]] = []
        for sess in sessions:
            if sess.start_at is None:
                continue
            slices.append((sess, sess.start_at, sess.end_at, sess.start_has_time))
        return slices
    if activity.start_at is None:
        return []
    return [(None, activity.start_at, activity.end_at, activity.start_has_time)]


def _activity_modal_url(activity_id: UUID, session_id: UUID | None) -> str:
    if session_id is not None:
        return f"/calendar/modal/activity/{activity_id}?session_id={session_id}"
    return f"/calendar/modal/activity/{activity_id}"


def _busy_detail(interval: Interval) -> str:
    """Describe a busy interval; a Google event label is never exposed."""
    if interval.kind == IntervalKind.GOOGLE:
        return "Lịch Google"
    base = "Lịch học" if interval.kind == IntervalKind.CLASS else "Lịch bận"
    label = (interval.label or "").strip()
    return f"{base}: {label}" if label else base


def _merged_busy_pills(
    intervals: Sequence[Interval], range_start: date, range_end: date
) -> list[CalendarPill]:
    """Merge busy intervals into one "Bận" pill per local day, split at VN midnight."""
    ranges_by_day: dict[date, list[BusyRange]] = {}
    for interval in sorted(intervals, key=lambda i: (_as_utc(i.start), _as_utc(i.end))):
        if interval.kind not in _BUSY_INTERVAL_KINDS:
            continue
        start_utc = _as_utc(interval.start)
        end_utc = _as_utc(interval.end)
        if end_utc <= start_utc:
            continue
        for local_day in _local_day_span(start_utc, end_utc, range_start, range_end):
            _, range_time = _format_day_times(local_day, start_utc, end_utc, has_time=True)
            ranges_by_day.setdefault(local_day, []).append(
                BusyRange(time_range_label=range_time, detail_text=_busy_detail(interval))
            )

    pills: list[CalendarPill] = []
    for local_day, ranges in ranges_by_day.items():
        single = ranges[0] if len(ranges) == 1 else None
        pills.append(
            CalendarPill(
                layer="busy",
                kind="busy",
                title="Bận",
                local_date=local_day,
                start_at=None,
                end_at=None,
                has_time=False,
                time_label="",
                time_range_label=single.time_range_label if single else "Nhiều khung giờ",
                color_class="cq-cal-pill--busy",
                modal_url=f"/calendar/busy/{local_day.isoformat()}",
                tooltip="; ".join(f"{r.time_range_label} · {r.detail_text}" for r in ranges),
                layer_label=LAYER_LABELS_VI["busy"],
                busy_ranges=tuple(ranges),
            )
        )
    return pills


def _collect_pills_for_range(
    *,
    range_start: date,
    range_end: date,
    active_layers: frozenset[str],
    participations: Sequence[ParticipationDTO],
    recommendations: Sequence[RecommendationItem],
    catalog_activities: Sequence[ActivitySummaryDTO | ActivityDTO],
    activities_by_id: Mapping[UUID, ActivityDTO] | None,
    evaluations_by_id: Mapping[UUID, EvaluationDTO] | None,
    busy_intervals: Sequence[Interval],
) -> dict[date, list[CalendarPill]]:
    """Build deduplicated pills bucketed by local date inside ``[range_start, range_end]``."""
    resolved_activities = activities_by_id or {}
    resolved_evals = evaluations_by_id or {}

    deduped_activity_pills: dict[tuple[UUID, UUID | None, date], CalendarPill] = {}
    # Layers are added from highest to lowest priority; the first one keeps the activity.
    layer_of_activity: dict[UUID, str] = {}

    def _add_activity_layer(
        layer: str,
        summary_or_dto: ActivitySummaryDTO | ActivityDTO,
        *,
        participation: ParticipationDTO | None = None,
    ) -> None:
        activity = resolved_activities.get(summary_or_dto.id, summary_or_dto)
        # A cancelled activity stays visible only to someone already following it.
        cancelled = activity.status == ActivityStatus.CANCELLED
        postponed = bool(getattr(activity, "schedule_postponed", False)) and not cancelled
        if activity.status != ActivityStatus.PUBLISHED and not (cancelled and layer == "tracked"):
            return
        if layer_of_activity.setdefault(activity.id, layer) != layer:
            return
        cat_code = primary_drl_category(resolved_evals.get(activity.id))
        color_cls = f"cq-cal-pill--{layer}"
        selected_ids = participation.selected_session_ids if participation else None

        for sess, start_at, end_at, has_time in _activity_slices(activity, selected_ids):
            session_id = sess.id if sess is not None else None
            session_label = sess.label.strip() if (sess and sess.label) else None
            for local_day in _local_day_span(start_at, end_at, range_start, range_end):
                key = (activity.id, session_id, local_day)
                if key in deduped_activity_pills:
                    continue
                if postponed:
                    compact_time = "Tạm hoãn"
                    range_time = "Tạm hoãn · Chưa có lịch mới"
                else:
                    compact_time, range_time = _format_day_times(
                        local_day, start_at, end_at, has_time=has_time
                    )
                tooltip_parts = [range_time, activity.title]
                if session_label:
                    tooltip_parts.append(session_label)
                tooltip_parts.append(LAYER_LABELS_VI[layer])
                if cancelled:
                    tooltip_parts.append("Đã hủy")
                deduped_activity_pills[key] = CalendarPill(
                    layer=layer,
                    kind="activity",
                    title=activity.title,
                    local_date=local_day,
                    start_at=_as_utc(start_at),
                    end_at=_as_utc(end_at) if end_at is not None else None,
                    has_time=False if postponed else has_time,
                    time_label=compact_time,
                    time_range_label=range_time,
                    activity_id=activity.id,
                    session_id=session_id,
                    session_label=session_label,
                    participation_id=participation.id if participation else None,
                    participation_status=participation.status if participation else None,
                    category_code=cat_code,
                    color_class=color_cls,
                    modal_url=_activity_modal_url(activity.id, session_id),
                    tooltip=" · ".join(part for part in tooltip_parts if part),
                    layer_label=LAYER_LABELS_VI[layer],
                    cancelled=cancelled,
                    postponed=postponed,
                )

    if "tracked" in active_layers:
        for participation in participations:
            _add_activity_layer("tracked", participation.activity, participation=participation)

    if "recommended" in active_layers:
        for rec in recommendations:
            _add_activity_layer("recommended", rec.activity)

    if "all" in active_layers:
        for act in catalog_activities:
            _add_activity_layer("all", act)

    by_day: dict[date, list[CalendarPill]] = {}
    for pill in deduped_activity_pills.values():
        by_day.setdefault(pill.local_date, []).append(pill)

    if "busy" in active_layers:
        for pill in _merged_busy_pills(busy_intervals, range_start, range_end):
            by_day.setdefault(pill.local_date, []).append(pill)

    return by_day


def _pill_sort_key(pill: CalendarPill) -> tuple[int, int, int, int, int, str, str, str]:
    priority = _CELL_PRIORITY.get(pill.layer, 99)
    # Within a layer, all-day items come before timed ones.
    time_group = 0
    hour, minute, second = 0, 0, 0
    if pill.has_time and pill.start_at is not None:
        time_group = 1
        start_local = timeutil.to_local(_as_utc(pill.start_at))
        # A timed item carried over from an earlier day counts as 00:00.
        if start_local.date() == pill.local_date:
            hour, minute, second = start_local.hour, start_local.minute, start_local.second
    return (
        priority,
        time_group,
        hour,
        minute,
        second,
        pill.title.casefold(),
        str(pill.activity_id or ""),
        str(pill.session_id or ""),
    )


def select_day_pills(pills: Sequence[CalendarPill], max_visible: int = 3) -> DayCellPills:
    """Sort day pills by strict priority and cap visible items with overflow counts."""
    ordered = sorted(pills, key=_pill_sort_key)
    cap = max(0, max_visible)
    visible = ordered[:cap]
    total = len(ordered)
    overflow_count = max(0, total - len(visible))
    compact_cap = min(2, cap)
    compact_overflow_count = max(0, total - compact_cap)
    return DayCellPills(
        visible=visible,
        overflow_count=overflow_count,
        compact_overflow_count=compact_overflow_count,
        total_count=total,
    )


def _span_key(pill: CalendarPill) -> tuple[UUID | None, UUID | None, str]:
    return (pill.activity_id, pill.session_id, pill.layer)


def _pack_week_spans(
    week: list[DayCell],
    by_day: Mapping[date, list[CalendarPill]],
    max_visible: int,
) -> tuple[list[WeekSpanBar], list[DayCell], int]:
    """Group multi-day activity pills (>=2 consecutive days in a week) into span bars."""
    # Map each (activity_id, session_id, layer) to the columns (0..6) where it is visible.
    cols_by_key: dict[tuple[UUID | None, UUID | None, str], list[tuple[int, CalendarPill]]] = {}
    for col, cell in enumerate(week):
        for pill in cell.pills.visible:
            if pill.kind != "activity" or pill.activity_id is None:
                continue
            cols_by_key.setdefault(_span_key(pill), []).append((col, pill))

    candidates: list[tuple[int, int, CalendarPill, bool, bool]] = []
    for key, col_pills in cols_by_key.items():
        # Split into maximal consecutive runs of columns (length >= 2).
        run_start_idx = 0
        for idx in range(1, len(col_pills) + 1):
            is_break = idx == len(col_pills) or col_pills[idx][0] != col_pills[idx - 1][0] + 1
            if not is_break:
                continue
            run = col_pills[run_start_idx:idx]
            run_start_idx = idx
            if len(run) < 2:
                continue
            first_col, first_pill = run[0]
            last_col, _ = run[-1]
            prev_day = week[first_col].date - timedelta(days=1)
            next_day = week[last_col].date + timedelta(days=1)
            cont_prev = any(
                p.kind == "activity" and _span_key(p) == key for p in by_day.get(prev_day, ())
            )
            cont_next = any(
                p.kind == "activity" and _span_key(p) == key for p in by_day.get(next_day, ())
            )
            candidates.append((first_col + 1, len(run), first_pill, cont_prev, cont_next))

    # Sort by priority/layer, start column, then longer span first for clean packing.
    candidates.sort(
        key=lambda item: (
            _CELL_PRIORITY.get(item[2].layer, 99),
            item[0],
            -item[1],
            item[2].title.casefold(),
        )
    )

    lane_occupied: list[set[int]] = []
    bars: list[WeekSpanBar] = []
    for start_col, span_len, rep_pill, cont_prev, cont_next in candidates:
        cols = set(range(start_col, start_col + span_len))
        chosen_lane: int | None = None
        for lane_idx, used in enumerate(lane_occupied):
            if not (used & cols):
                chosen_lane = lane_idx
                used.update(cols)
                break
        if chosen_lane is None:
            chosen_lane = len(lane_occupied)
            lane_occupied.append(set(cols))
        if chosen_lane < max(0, max_visible):
            bars.append(
                WeekSpanBar(
                    pill=rep_pill,
                    start_col=start_col,
                    span=span_len,
                    lane=chosen_lane,
                    continues_prev=cont_prev,
                    continues_next=cont_next,
                )
            )

    spanned_by_col: list[set[tuple[UUID | None, UUID | None, str]]] = [set() for _ in range(7)]
    max_lane_by_col: list[int] = [0 for _ in range(7)]
    for bar in bars:
        key = _span_key(bar.pill)
        for col_one in range(bar.start_col, bar.start_col + bar.span):
            c = col_one - 1
            spanned_by_col[c].add(key)
            max_lane_by_col[c] = max(max_lane_by_col[c], bar.lane + 1)

    updated_week = [
        DayCell(
            date=cell.date,
            day_iso=cell.day_iso,
            day_num=cell.day_num,
            in_month=cell.in_month,
            is_today=cell.is_today,
            weekday_full_vi=cell.weekday_full_vi,
            pills=cell.pills,
            day_url=cell.day_url,
            spanned_keys=frozenset(spanned_by_col[col]),
            span_lanes=max_lane_by_col[col],
        )
        for col, cell in enumerate(week)
    ]
    week_lanes = max(max_lane_by_col, default=0)
    return bars, updated_week, week_lanes


def build_month_grid(
    *,
    bounds: MonthGridBounds,
    today: date,
    active_layers: frozenset[str],
    participations: Sequence[ParticipationDTO] = (),
    recommendations: Sequence[RecommendationItem] = (),
    catalog_activities: Sequence[ActivitySummaryDTO | ActivityDTO] = (),
    activities_by_id: Mapping[UUID, ActivityDTO] | None = None,
    evaluations_by_id: Mapping[UUID, EvaluationDTO] | None = None,
    busy_intervals: Sequence[Interval] = (),
    max_visible: int = 3,
) -> MonthGrid:
    """Assemble the full Monday-first month grid with prioritized day cells."""
    by_day = _collect_pills_for_range(
        range_start=bounds.grid_start,
        range_end=bounds.grid_end,
        active_layers=active_layers,
        participations=participations,
        recommendations=recommendations,
        catalog_activities=catalog_activities,
        activities_by_id=activities_by_id,
        evaluations_by_id=evaluations_by_id,
        busy_intervals=busy_intervals,
    )

    weeks: list[list[DayCell]] = []
    week_spans: list[list[WeekSpanBar]] = []
    week_span_lanes: list[int] = []
    total_pills = 0
    cur = bounds.grid_start
    while cur <= bounds.grid_end:
        week: list[DayCell] = []
        for _ in range(7):
            day_pills = by_day.get(cur, [])
            total_pills += len(day_pills)
            selected = select_day_pills(day_pills, max_visible=max_visible)
            day_iso = cur.isoformat()
            week.append(
                DayCell(
                    date=cur,
                    day_iso=day_iso,
                    day_num=cur.day,
                    in_month=(cur.month == bounds.month and cur.year == bounds.year),
                    is_today=(cur == today),
                    weekday_full_vi=WEEKDAY_FULL_VI[cur.weekday()],
                    pills=selected,
                    day_url=build_day_url(day_iso, active_layers),
                )
            )
            cur += timedelta(days=1)
        bars, updated_week, w_lanes = _pack_week_spans(week, by_day, max_visible=max_visible)
        weeks.append(updated_week)
        week_spans.append(bars)
        week_span_lanes.append(w_lanes)

    return MonthGrid(
        bounds=bounds,
        today=today,
        active_layers=active_layers,
        weeks=weeks,
        total_pills=total_pills,
        has_any_events=(total_pills > 0),
        week_spans=week_spans,
        week_span_lanes=week_span_lanes,
    )


def build_day_pills(
    *,
    day: date,
    active_layers: frozenset[str],
    participations: Sequence[ParticipationDTO] = (),
    recommendations: Sequence[RecommendationItem] = (),
    catalog_activities: Sequence[ActivitySummaryDTO | ActivityDTO] = (),
    activities_by_id: Mapping[UUID, ActivityDTO] | None = None,
    evaluations_by_id: Mapping[UUID, EvaluationDTO] | None = None,
    busy_intervals: Sequence[Interval] = (),
) -> list[CalendarPill]:
    """Build all prioritized pills for a single local calendar day without truncation."""
    by_day = _collect_pills_for_range(
        range_start=day,
        range_end=day,
        active_layers=active_layers,
        participations=participations,
        recommendations=recommendations,
        catalog_activities=catalog_activities,
        activities_by_id=activities_by_id,
        evaluations_by_id=evaluations_by_id,
        busy_intervals=busy_intervals,
    )
    day_pills = by_day.get(day, [])
    return select_day_pills(day_pills, max_visible=len(day_pills)).visible
