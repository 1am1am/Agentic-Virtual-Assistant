"""Vietnamese texts for warnings (all codes) in one place.

Owner: M2 | Layer: L2
Private to this module: other modules must not import it.
Module doc: docs/modules/M02_AI_Extraction.md §4
"""

from app.contracts.common import FieldWarning
from app.contracts.enums import ActivityField, WarningCode

WARNING_MESSAGES_VI: dict[WarningCode, str] = {
    WarningCode.TITLE_MISSING: "Không tìm thấy tên hoạt động.",
    WarningCode.TOO_MANY_ACTIVITIES: "Thông báo có hơn 5 hoạt động; hệ thống chỉ lấy 5 hoạt động đầu.",
    WarningCode.TEXT_TRUNCATED: "Nội dung quá dài nên đã bị cắt bớt.",
    WarningCode.YEAR_INFERRED: "Năm được hệ thống suy đoán.",
    WarningCode.DATE_UNPARSEABLE: "Thông tin ngày giờ không rõ ràng.",
    WarningCode.CONTRADICTORY_VALUES: "Thông báo có thông tin mâu thuẫn.",
    WarningCode.END_SWAPPED: "Giờ bắt đầu và kết thúc bị ghi ngược nên đã được đổi lại.",
    WarningCode.END_DROPPED: "Thời điểm kết thúc trước thời điểm bắt đầu nên đã bị bỏ.",
    WarningCode.SESSION_OUTSIDE_RANGE: "Có buổi nằm ngoài thời gian chung nên thời gian chung đã được mở rộng.",
    WarningCode.DEADLINE_AFTER_START: "Hạn đăng ký sau thời điểm bắt đầu hoạt động.",
    WarningCode.POINTS_INVALID: "Số điểm rèn luyện không hợp lệ nên đã bị bỏ.",
    WarningCode.POINTS_OVER_CATEGORY_MAX: "Điểm vượt mức tối đa của tiêu chí.",
    WarningCode.CATEGORY_UNMAPPED: "Không rõ thuộc tiêu chí nào.",
    WarningCode.EXCERPT_NOT_FOUND: "Không tìm thấy đoạn trích trong thông báo gốc.",
    WarningCode.TAG_DROPPED: "Đã bỏ loại hoạt động không có trong danh sách.",
    WarningCode.CAMPUS_UNMAPPED: "Chưa xác định được cơ sở.",
    WarningCode.FACULTY_UNMAPPED: "Chưa xác định được khoa.",
    WarningCode.URL_INVALID: "Đường dẫn không hợp lệ nên đã bị bỏ.",
}


def warning(field: ActivityField | None, code: WarningCode) -> FieldWarning:
    """Build a FieldWarning with the standard Vietnamese message.

    >>> warning(ActivityField.START, WarningCode.YEAR_INFERRED).message_vi
    'Năm được hệ thống suy đoán.'
    """
    return FieldWarning(field=field, code=code, message_vi=WARNING_MESSAGES_VI[code])
