"""Black-box adapters from profile (M8) to calendar (M7) and catalog (M6).

Owner: M8 | Layer: L4 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Every call to another module goes through ONE function here, so the rest of profile never
imports calendar or catalog directly (IO-02). The functions call the real ``service.py`` of
M7/M6 with the exact contract signature (docs/03 §4.4, §4.9). The M8 unit tests, which run on
SQLite, replace these functions with the doubles of ``tests/m8_fakes.py``.
"""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.common import Interval
from app.contracts.enums import CalendarStatus
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
)
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service

logger = logging.getLogger(__name__)


# --- M7 calendar ------------------------------------------------------------------------------


def list_google_busy(db: Session, user_id: UUID, start: datetime, end: datetime) -> list[Interval]:
    """[service][read] Khoảng bận Google Calendar của user trong [start, end).

    Đầu vào: db, user_id, start/end aware UTC.
    Đầu ra: list[Interval] kind=google, label=None (docs/03 §4.9).
    Cam kết: chưa kết nối / hết hạn / lỗi Google → [] (chỉ dùng lịch thủ công, M08 §8).
    Lỗi: không ném lỗi Calendar*; lỗi khác để lan lên.
    Tác dụng: chỉ đọc (M7 tự đọc bảng của M7).
    """
    try:
        return list(calendar_service.list_busy_intervals(db, user_id, start, end))
    except (CalendarAuthExpiredError, CalendarUnavailableError, CalendarNotConfiguredError):
        logger.info("google busy intervals unavailable; using manual slots only")
        return []


def google_connected(db: Session, user_id: UUID) -> bool:
    """[service][read] User đã kết nối Google Calendar và kết nối còn hiệu lực chưa.

    Đầu vào: db, user_id.
    Đầu ra: True nếu CalendarConnectionDTO.status == active.
    Cam kết: không bao giờ ném lỗi do Google.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    try:
        connection = calendar_service.get_connection(db, user_id)
    except (CalendarAuthExpiredError, CalendarUnavailableError, CalendarNotConfiguredError):
        return False
    return connection is not None and connection.status == CalendarStatus.ACTIVE


def calendar_configured() -> bool:
    """[pure] Nút "Kết nối Google Calendar" có dùng được không (calendar.is_configured).

    Đầu vào: không có.
    Đầu ra: bool.
    Cam kết: chỉ đọc cấu hình.
    Lỗi: không có.
    Tác dụng: không có.
    """
    return bool(calendar_service.is_configured())


# --- M6 catalog -------------------------------------------------------------------------------


def get_activity(db: Session, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    """[service][read] Một hoạt động (catalog.get_activity).

    Đầu vào: db, activity_id, viewer_user_id (pending chỉ người tạo thấy).
    Đầu ra: ActivityDTO.
    Cam kết: hợp đồng docs/03 §4.4.
    Lỗi: NotFoundError nếu không thấy / không được xem.
    Tác dụng: chỉ đọc.
    """
    return catalog_service.get_activity(db, activity_id, viewer_user_id=viewer_user_id)


def get_activities(db: Session, ids: list[UUID]) -> list[ActivityDTO]:
    """[service][read] Nhiều hoạt động đã công bố / đã hủy; id không có thì bỏ qua.

    Đầu vào: db, ids.
    Đầu ra: list[ActivityDTO] (thứ tự không đảm bảo).
    Cam kết: hợp đồng catalog.get_activities.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    if not ids:
        return []
    return list(catalog_service.get_activities(db, ids))
