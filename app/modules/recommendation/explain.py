"""Pure Vietnamese explanations (2-4 reasons) and mandatory warnings (spec §6.6.7, REC-04).

Owner: M7 | Layer: L6 | Status: implemented (T7.3)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md §7
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.common import ConflictSource
from app.contracts.drl import EvaluationDTO, ScoreSummary, UsefulGain
from app.contracts.enums import (
    ActivityFormat,
    ConflictStatus,
    DRLBasis,
    EligibilityStatus,
    IntervalKind,
    OverallBasis,
)
from app.contracts.profile import ConflictResult, ProfileDTO
from app.contracts.recommendation import EligibilityResult, RankComponents
from app.core.timeutil import LOCAL_TZ, to_local
from app.modules.recommendation.config import RankingConfig
from app.modules.recommendation.ranking import effective_weights
from app.web.filters import campus_label, points, tag_label

_SECONDS_PER_DAY = 86400.0
_SOURCE_LABELS: dict[IntervalKind, str] = {
    IntervalKind.CLASS: "Lịch học",
    IntervalKind.BUSY: "Lịch bận",
    IntervalKind.GOOGLE: "Lịch Google",
    IntervalKind.ACTIVITY: "Hoạt động khác",
}


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _format_source(src: ConflictSource) -> str:
    base = _SOURCE_LABELS.get(src.kind, src.kind.value)
    if src.label and src.kind != IntervalKind.GOOGLE:
        return f"{base}: {src.label}"
    return base


def _feasible_session_phrase(sessions: list[SessionDTO], feasible_ids: list) -> str | None:
    by_id = {s.id: s for s in sessions}
    chosen = [by_id[sid] for sid in feasible_ids if sid in by_id]
    if not chosen:
        return None
    dates = [s.start_at.astimezone(LOCAL_TZ).date() for s in chosen if s.start_at is not None]
    repeated = {d for d in dates if dates.count(d) > 1}
    parts: list[str] = []
    for s in chosen[:2]:
        if s.start_at is not None:
            local = to_local(s.start_at)
            date_str = f"{local:%d/%m}"
            if local.date() in repeated and s.start_has_time:
                parts.append(f"buổi {date_str} ({local:%H:%M})")
            else:
                parts.append(f"buổi {date_str}")
        elif s.label:
            parts.append(f"buổi {s.label}")
    if not parts:
        return None
    return f"Bạn có thể tham gia {', '.join(parts)}."


def _drl_reason(summary: ScoreSummary, useful_gain: UsefulGain) -> str | None:
    if useful_gain.min <= 0.0 and useful_gain.max <= 0.0:
        return None
    cat_map = {cat.code: cat for cat in summary.categories}
    best_code: str | None = None
    best_score = -1.0
    for code, pr in useful_gain.by_category.items():
        if pr.min <= 0.0 and pr.max <= 0.0:
            continue
        score = pr.min if pr.min > 0 else pr.max * 0.5
        if score > best_score:
            best_score = score
            best_code = code
    if best_code is None:
        return f"Có thể giúp bạn thêm {points(useful_gain.min)} điểm rèn luyện."
    pr = useful_gain.by_category[best_code]
    cat = cat_map.get(best_code)
    cat_label = f"{cat.code} ({cat.name})" if cat is not None else best_code
    if cat is not None:
        target_cap = cat.target if cat.target is not None else cat.max_points
        remaining = max(0.0, min(cat.max_points, target_cap) - cat.potential_min)
        if remaining <= 0.0:
            remaining = max(0.0, cat.max_points - cat.potential_min)
    else:
        remaining = max(useful_gain.min, pr.min)
    gain_text = points(pr.min) if pr.min == pr.max else f"{points(pr.min)}–{points(pr.max)}"
    return (
        f"Có thể giúp bạn thêm {gain_text} điểm ở {cat_label}, "
        f"nơi bạn còn thiếu {points(remaining)} điểm."
    )


def _preference_reason(activity: ActivityDTO, profile: ProfileDTO) -> str | None:
    matched = [tag for tag in activity.tags if tag in profile.interest_tags]
    if matched:
        labels = ", ".join(tag_label(tag) for tag in matched[:3])
        return f"Phù hợp sở thích: {labels}."
    if activity.format is not None and activity.format in profile.preferred_formats:
        return "Phù hợp hình thức tham gia bạn đã chọn."
    return None


def _location_reason(activity: ActivityDTO, profile: ProfileDTO) -> str | None:
    if activity.format == ActivityFormat.ONLINE or activity.campus_code == "online":
        return "Tham gia trực tuyến, linh hoạt địa điểm."
    if activity.campus_code and activity.campus_code in profile.preferred_campus_codes:
        return f"Diễn ra tại {campus_label(activity.campus_code)} — cơ sở bạn đã chọn."
    return None


def _urgency_reason(activity: ActivityDTO, now: datetime) -> str | None:
    if activity.registration_deadline is None:
        return None
    seconds_left = (_as_utc(activity.registration_deadline) - _as_utc(now)).total_seconds()
    if seconds_left < 0:
        return None
    days_left = math.ceil(seconds_left / _SECONDS_PER_DAY)
    if days_left <= 1:
        return "Hạn đăng ký sắp đóng trong 1 ngày tới."
    return f"Hạn đăng ký còn {days_left} ngày."


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def reasons(
    activity: ActivityDTO,
    profile: ProfileDTO,
    summary: ScoreSummary,
    evaluation: EvaluationDTO | None,
    useful_gain: UsefulGain,
    conflict: ConflictResult,
    eligibility: EligibilityResult,
    components: RankComponents,
    *,
    target_reached: bool,
    now: datetime,
    is_reported: bool = False,
    config: RankingConfig | None = None,
) -> tuple[list[str], list[str]]:
    """[pure] Return (2-4 ranked Vietnamese reasons, all mandatory Vietnamese warnings)."""
    weights = effective_weights(target_reached=target_reached, config=config)
    candidates: list[tuple[float, str]] = []

    if target_reached:
        candidates.append(
            (
                weights["preference"] * components.preference + 0.01,
                "Bạn đã đạt mục tiêu ĐRL học kỳ nên ưu tiên theo sở thích và lịch rảnh.",
            )
        )

    if drl_msg := _drl_reason(summary, useful_gain):
        candidates.append((weights["drl"] * components.drl, drl_msg))

    if conflict.status == ConflictStatus.NO_CONFLICT:
        candidates.append(
            (weights["schedule"] * components.schedule, "Không trùng lịch học và Google Calendar.")
        )
    elif conflict.status == ConflictStatus.PARTIAL:
        feasible_msg = _feasible_session_phrase(activity.sessions, conflict.feasible_session_ids)
        if feasible_msg is not None:
            candidates.append((weights["schedule"] * components.schedule + 0.05, feasible_msg))

    if pref_msg := _preference_reason(activity, profile):
        candidates.append((weights["preference"] * components.preference, pref_msg))

    if urg_msg := _urgency_reason(activity, now):
        candidates.append((weights["urgency"] * components.urgency, urg_msg))

    if loc_msg := _location_reason(activity, profile):
        candidates.append((weights["location"] * components.location, loc_msg))

    if components.certainty >= 0.99:
        candidates.append(
            (
                weights["certainty"] * components.certainty,
                "Thông tin điểm ĐRL được ghi rõ trong thông báo.",
            )
        )

    if eligibility.status == EligibilityStatus.ELIGIBLE and eligibility.reasons_vi:
        candidates.append((0.02, eligibility.reasons_vi[0]))

    candidates.sort(key=lambda pair: -pair[0])
    reasons_vi = _dedupe([msg for _, msg in candidates])[:4]

    fallbacks = [
        "Hoạt động đang mở đăng ký trong kỳ hiện tại.",
        f"Đơn vị tổ chức: {activity.organizer}." if activity.organizer else "",
        "Bạn có thể xem chi tiết và theo dõi hoạt động này trong mục Theo dõi.",
    ]
    for fb in fallbacks:
        if len(reasons_vi) >= 2:
            break
        if fb and fb not in reasons_vi:
            reasons_vi.append(fb)

    warnings_vi: list[str] = []

    # 1. Full category warning (S5)
    if useful_gain.full_categories and evaluation is not None:
        eval_cats = [
            opt.category_code
            for opt in evaluation.options
            if opt.category_code is not None and opt.basis != DRLBasis.UNKNOWN
        ]
        matched_full = [c for c in dict.fromkeys(eval_cats) if c in useful_gain.full_categories]
        if matched_full and useful_gain.min <= 0.0:
            warnings_vi.append(
                f"{matched_full[0]} của bạn đã đạt tối đa nên hoạt động này không giúp tăng điểm."
            )
        elif matched_full:
            warnings_vi.append(
                f"Tiêu chí {', '.join(matched_full)} đã đạt tối đa nên phần điểm ở tiêu chí này không tăng thêm."
            )

    # 2. Schedule conflicts (REC-02 / S3 / S9)
    source_texts = [_format_source(src) for src in conflict.conflicts_with]
    source_summary = ", ".join(dict.fromkeys(source_texts))
    if conflict.status == ConflictStatus.CONFLICT:
        if source_summary:
            warnings_vi.append(f"Trùng lịch với {source_summary}.")
        else:
            warnings_vi.append(conflict.message_vi)
    elif conflict.status == ConflictStatus.PARTIAL:
        if source_summary:
            warnings_vi.append(f"Trùng một phần lịch với {source_summary}; hãy chọn buổi phù hợp.")
        else:
            warnings_vi.append(conflict.message_vi)

    # 3. Unknown eligibility (REC-01)
    if eligibility.status == EligibilityStatus.UNKNOWN:
        detail = " ".join(eligibility.reasons_vi)
        warnings_vi.append(f"Chưa xác định chắc chắn điều kiện tham gia: {detail}")

    # 4. ĐRL unknown / estimated
    if (
        evaluation is None
        or not evaluation.options
        or all(opt.basis == DRLBasis.UNKNOWN for opt in evaluation.options)
        or activity.overall_basis in (None, OverallBasis.UNKNOWN)
    ):
        warnings_vi.append("Chưa có đánh giá ĐRL.")
    elif any(
        opt.basis == DRLBasis.ESTIMATED for opt in evaluation.options
    ) or activity.overall_basis in (OverallBasis.ESTIMATED, OverallBasis.MIXED):
        warnings_vi.append("Điểm ĐRL là ước tính từ quy định, chưa phải xác nhận chính thức.")
    elif useful_gain.uncertain:
        warnings_vi.append("Mức điểm ĐRL có biên độ chưa cố định, cần kiểm tra lại thông báo.")

    # 5. Unknown time
    if conflict.status == ConflictStatus.UNKNOWN or activity.start_at is None:
        warnings_vi.append("Chưa rõ thời gian nên chưa kiểm tra được trùng lịch.")
    elif not activity.start_has_time:
        warnings_vi.append(
            "Chưa rõ giờ cụ thể nên chưa thể kiểm tra trùng lịch chính xác theo giờ."
        )

    # 6. Year inferred
    if activity.year_inferred:
        warnings_vi.append("Năm tổ chức được suy đoán từ thông báo; hãy kiểm tra lại ngày diễn ra.")

    # 7. Reported as possibly wrong
    if is_reported:
        warnings_vi.append(
            "Có người báo thông tin chưa chính xác; hãy kiểm tra kỹ trước khi tham gia."
        )

    return reasons_vi, _dedupe(warnings_vi)
