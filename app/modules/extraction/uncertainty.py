"""uncertain_fields with Vietnamese reasons, and needs_user_confirmation (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry will be
`service.uncertainty(NormalizedActivity)` in T2.5, built on these functions).
Module doc: docs/modules/M02_AI_Extraction.md §4 (warning -> uncertain field table); spec §6.6.3.

An uncertain field is shown highlighted on the confirmation screen (M9) and must be confirmed
or corrected by the submitter before the activity is published.
"""

from app.contracts.common import FieldWarning, UncertainField
from app.contracts.enums import ActivityField, ConfidenceLevel, UncertaintyCode, WarningCode
from app.modules.extraction.confidence import ActivityFacts

MSG_YEAR_INFERRED = "Năm được hệ thống suy đoán"
MSG_NO_START_DATE = "Không tìm thấy ngày diễn ra"
MSG_NO_START_TIME = "Không tìm thấy giờ bắt đầu"
MSG_NO_LOCATION = "Không tìm thấy địa điểm"
MSG_NO_FORMAT = "Chưa rõ trực tiếp hay trực tuyến"
MSG_UNCLEAR_DATE = "Thông tin ngày giờ không rõ ràng"
MSG_END_BEFORE_START = "Giờ kết thúc trước giờ bắt đầu"
MSG_EXCERPT_NOT_FOUND = "Không tìm thấy đoạn trích trong thông báo gốc"
MSG_POINTS_OVER_MAX = "Điểm vượt mức tối đa của tiêu chí"
MSG_CATEGORY_UNMAPPED = "Không rõ thuộc tiêu chí nào"
MSG_CAMPUS_UNMAPPED = "Chưa xác định được cơ sở"

# Warnings that make their field uncertain (M02 §4). Others stay warnings only:
# session_outside_range, deadline_after_start, points_invalid, tag_dropped, faculty_unmapped,
# url_invalid, text_truncated, too_many_activities, title_missing.
_FROM_WARNING: dict[WarningCode, tuple[UncertaintyCode, str]] = {
    WarningCode.YEAR_INFERRED: (UncertaintyCode.YEAR_INFERRED, MSG_YEAR_INFERRED),
    WarningCode.DATE_UNPARSEABLE: (UncertaintyCode.DATE_UNPARSEABLE, MSG_UNCLEAR_DATE),
    WarningCode.CONTRADICTORY_VALUES: (UncertaintyCode.CONTRADICTORY_VALUES, MSG_UNCLEAR_DATE),
    WarningCode.END_SWAPPED: (UncertaintyCode.END_BEFORE_START, MSG_END_BEFORE_START),
    WarningCode.END_DROPPED: (UncertaintyCode.END_BEFORE_START, MSG_END_BEFORE_START),
    WarningCode.EXCERPT_NOT_FOUND: (UncertaintyCode.EXCERPT_NOT_FOUND, MSG_EXCERPT_NOT_FOUND),
    WarningCode.POINTS_OVER_CATEGORY_MAX: (
        UncertaintyCode.POINTS_OVER_CATEGORY_MAX,
        MSG_POINTS_OVER_MAX,
    ),
    WarningCode.CATEGORY_UNMAPPED: (UncertaintyCode.CATEGORY_UNMAPPED, MSG_CATEGORY_UNMAPPED),
    WarningCode.CAMPUS_UNMAPPED: (UncertaintyCode.CAMPUS_UNMAPPED, MSG_CAMPUS_UNMAPPED),
}
_FIELD_ORDER = {f: i for i, f in enumerate(ActivityField)}
_CONTRADICTION_MESSAGES = {
    ActivityField.TITLE: "Chưa xác định chắc chắn tên hoạt động. Vui lòng kiểm tra.",
    ActivityField.ORGANIZER: "Chưa xác định chắc chắn đơn vị tổ chức. Vui lòng kiểm tra.",
    ActivityField.LOCATION: "Chưa xác định chắc chắn địa điểm. Vui lòng kiểm tra.",
    ActivityField.REGISTRATION_DEADLINE: "Chưa rõ mốc hạn đăng ký. Vui lòng kiểm tra.",
    ActivityField.REGISTRATION_URL: "Thông báo có chỉ dẫn đáng ngờ. Vui lòng kiểm tra đường dẫn đăng ký.",
    ActivityField.ATTENDANCE: "Chưa rõ yêu cầu tham dự các buổi. Vui lòng kiểm tra điều kiện chuyên cần.",
    ActivityField.EXPLICIT_DRL: "Thông báo nêu quyền lợi điểm rèn luyện chưa rõ. Vui lòng xác nhận.",
    ActivityField.STATUS: "Thông tin hủy, hoãn hoặc lịch thay thế chưa rõ. Vui lòng xác nhận.",
}


def uncertain_fields(
    facts: ActivityFacts, warnings: list[FieldWarning], extra: list[UncertainField] | None = None
) -> list[UncertainField]:
    """Every uncertain field with its reason, ordered by `ActivityField`, without duplicates.

    `extra` takes the result of `drl.regulation.check_explicit_claims` (M4) for explicit ĐRL.

    >>> from app.contracts.enums import ActivityFormat
    >>> facts = ActivityFacts(True, True, False, ActivityFormat.OFFLINE, True, True)
    >>> from app.modules.extraction.messages import warning
    >>> [(u.field.value, u.message_vi) for u in uncertain_fields(
    ...     facts, [warning(ActivityField.START, WarningCode.YEAR_INFERRED)])]
    [('start', 'Năm được hệ thống suy đoán'), ('start', 'Không tìm thấy giờ bắt đầu')]
    """
    found: list[UncertainField] = []
    start_unclear = any(
        w.field == ActivityField.START
        and w.code in (WarningCode.DATE_UNPARSEABLE, WarningCode.CONTRADICTORY_VALUES)
        for w in warnings
    )
    for w in warnings:
        if w.code not in _FROM_WARNING or w.field is None:
            continue
        code, message = _FROM_WARNING[w.code]
        if code == UncertaintyCode.CONTRADICTORY_VALUES:
            message = _CONTRADICTION_MESSAGES.get(w.field, message)
        found.append(UncertainField(field=w.field, code=code, message_vi=message))

    if not facts.start_date_known and not start_unclear:
        found.append(
            UncertainField(
                field=ActivityField.START,
                code=UncertaintyCode.MISSING,
                message_vi=MSG_NO_START_DATE,
            )
        )
    if facts.start_date_known and not facts.start_has_time:
        found.append(
            UncertainField(
                field=ActivityField.START,
                code=UncertaintyCode.MISSING,
                message_vi=MSG_NO_START_TIME,
            )
        )
    if facts.location_needed and not facts.location_known:
        found.append(
            UncertainField(
                field=ActivityField.LOCATION,
                code=UncertaintyCode.MISSING,
                message_vi=MSG_NO_LOCATION,
            )
        )
    if facts.format is None:
        found.append(
            UncertainField(
                field=ActivityField.FORMAT, code=UncertaintyCode.MISSING, message_vi=MSG_NO_FORMAT
            )
        )
    found.extend(extra or [])

    unique = list(dict.fromkeys(found))
    return sorted(unique, key=lambda u: _FIELD_ORDER[u.field])


def needs_user_confirmation(confidence: ConfidenceLevel, uncertain: list[UncertainField]) -> bool:
    """Spec §6.6.3 (extraction part): confirm unless confidence is high and nothing is uncertain.

    The duplicate part (`possible`) is added later by the catalog (M6).

    >>> needs_user_confirmation(ConfidenceLevel.HIGH, [])
    False
    >>> needs_user_confirmation(ConfidenceLevel.MEDIUM, [])
    True
    """
    return confidence != ConfidenceLevel.HIGH or bool(uncertain)
