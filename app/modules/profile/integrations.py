"""Black-box adapters from profile (M8) to calendar (M7) and catalog (M6), with safe stubs.

Owner: M8 | Layer: L4 | Status: implemented (stubs until M6/M7 land)
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Why this file exists: M6 and M7 are still skeletons. Every call to another module goes through
ONE function here. Each function first looks for the real public function in that module's
``service.py`` (IO-02) and calls it with the exact contract signature (docs/03 §4.4, §4.9). While
the real function does not exist yet, a contract-valid stub answers (IO-12, IO-58):

* calendar: no Google data (``[]``), unless a test/demo registered fake intervals, or loaded the
  ``tests/fixtures/contracts/Interval/<case>.json`` fixtures;
* catalog: activities registered in memory, else ``tests/fixtures/contracts/ActivityDTO/*.json``.

When M6/M7 implement their functions, nothing here needs to change; the TODO lines mark where the
stub branch can be deleted.
"""

import logging
from datetime import datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.common import Interval
from app.contracts.enums import ActivityStatus, CalendarStatus, IntervalKind
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
    NotFoundError,
)
from app.core.stubs import load_fixture
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service

logger = logging.getLogger(__name__)
_CONTRACT_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "contracts"


def list_fixture_names(model: type[BaseModel]) -> list[str]:
    """[file-read] Case names of tests/fixtures/contracts/<Model>/*.json ([] if none)."""
    folder = _CONTRACT_FIXTURES / model.__name__
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


# In-memory fakes used only while the real modules are missing (tests and local demos).
_FAKE_GOOGLE: dict[UUID, list[Interval]] = {}
_FAKE_ACTIVITIES: dict[UUID, ActivityDTO] = {}


# --- fake registry helpers (tests / demo only) --------------------------------------------------


def set_fake_google_intervals(user_id: UUID, intervals: list[Interval]) -> None:
    """[test helper] Giả lập "đã kết nối Google" với danh sách khoảng bận cho một user."""
    _FAKE_GOOGLE[user_id] = [i.model_copy(update={"kind": IntervalKind.GOOGLE}) for i in intervals]


def load_fake_google_fixture(user_id: UUID, names: list[str] | None = None) -> int:
    """[test helper] Nạp Interval từ tests/fixtures/contracts/Interval/<name>.json cho một user.

    Đầu vào: user_id; names (None = mọi file trong thư mục).
    Đầu ra: số khoảng bận đã nạp.
    Cam kết: chỉ dữ liệu tổng hợp (IO-60), kind luôn là google.
    Lỗi: FileNotFoundError nếu tên không tồn tại.
    Tác dụng: ghi registry trong bộ nhớ.
    """
    chosen = names if names is not None else list_fixture_names(Interval)
    intervals = [load_fixture(Interval, n) for n in chosen]
    set_fake_google_intervals(user_id, intervals)
    return len(intervals)


def register_fake_activity(activity: ActivityDTO) -> None:
    """[test helper] Đăng ký một ActivityDTO cho stub catalog."""
    _FAKE_ACTIVITIES[activity.id] = activity


def reset_fakes() -> None:
    """[test helper] Xóa mọi dữ liệu giả lập."""
    _FAKE_GOOGLE.clear()
    _FAKE_ACTIVITIES.clear()


def _fixture_activity(activity_id: UUID) -> ActivityDTO | None:
    for name in list_fixture_names(ActivityDTO):
        candidate = load_fixture(ActivityDTO, name)
        if candidate.id == activity_id:
            return candidate
    return None


# --- M7 calendar ------------------------------------------------------------------------------


def list_google_busy(db: Session, user_id: UUID, start: datetime, end: datetime) -> list[Interval]:
    """[service][read] Khoảng bận Google Calendar của user trong [start, end).

    Đầu vào: db, user_id, start/end aware UTC.
    Đầu ra: list[Interval] kind=google, label=None (docs/03 §4.9).
    Cam kết: chưa kết nối / hết hạn / lỗi Google → [] (chỉ dùng lịch thủ công, M08 §8).
    Lỗi: không ném lỗi Calendar*; lỗi khác để lan lên.
    Tác dụng: chỉ đọc (M7 tự đọc bảng của M7).
    """
    real = getattr(calendar_service, "list_busy_intervals", None)
    if callable(real):
        try:
            return list(real(db, user_id, start, end))
        except (CalendarAuthExpiredError, CalendarUnavailableError, CalendarNotConfiguredError):
            logger.info("google busy intervals unavailable; using manual slots only")
            return []
    # TODO: Future update - M7 Google Calendar: when app/modules/calendar/service.py defines
    # list_busy_intervals(db, user_id, start, end), delete the stub lines below.
    return [i for i in _FAKE_GOOGLE.get(user_id, []) if i.start < end and start < i.end]


def google_connected(db: Session, user_id: UUID) -> bool:
    """[service][read] User đã kết nối Google Calendar và kết nối còn hiệu lực chưa.

    Đầu vào: db, user_id.
    Đầu ra: True nếu CalendarConnectionDTO.status == active.
    Cam kết: không bao giờ ném lỗi do Google.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    real = getattr(calendar_service, "get_connection", None)
    if callable(real):
        try:
            connection = real(db, user_id)
        except (CalendarAuthExpiredError, CalendarUnavailableError, CalendarNotConfiguredError):
            return False
        return connection is not None and connection.status == CalendarStatus.ACTIVE
    # TODO: Future update - M7 Google Calendar: replaced automatically by calendar.get_connection.
    return user_id in _FAKE_GOOGLE


def calendar_configured() -> bool:
    """[pure] Nút "Kết nối Google Calendar" có dùng được không (calendar.is_configured).

    Đầu vào: không có.
    Đầu ra: bool.
    Cam kết: stub → False (nút hiển thị trạng thái "đang phát triển").
    Lỗi: không có.
    Tác dụng: không có.
    """
    real = getattr(calendar_service, "is_configured", None)
    if callable(real):
        return bool(real())
    # TODO: Future update - M7 Google Calendar: replaced automatically by calendar.is_configured().
    return False


# --- M6 catalog -------------------------------------------------------------------------------


def get_activity(db: Session, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    """[service][read] Một hoạt động (catalog.get_activity).

    Đầu vào: db, activity_id, viewer_user_id (pending chỉ người tạo thấy).
    Đầu ra: ActivityDTO.
    Cam kết: hợp đồng docs/03 §4.4.
    Lỗi: NotFoundError nếu không thấy / không được xem.
    Tác dụng: chỉ đọc.
    """
    real = getattr(catalog_service, "get_activity", None)
    if callable(real):
        return real(db, activity_id, viewer_user_id=viewer_user_id)
    # TODO: Future update - M6 Catalog: when app/modules/catalog/service.py defines get_activity,
    # delete the stub lines below (in-memory registry + ActivityDTO fixtures).
    activity = _FAKE_ACTIVITIES.get(activity_id) or _fixture_activity(activity_id)
    if activity is None or (
        activity.status == ActivityStatus.PENDING_CONFIRMATION
        and activity.created_by != viewer_user_id
    ):
        raise NotFoundError("Không tìm thấy hoạt động.")
    return activity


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
    real = getattr(catalog_service, "get_activities", None)
    if callable(real):
        return list(real(db, ids))
    # TODO: Future update - M6 Catalog: replaced automatically by catalog.get_activities.
    visible = (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED)
    found = [_FAKE_ACTIVITIES.get(i) or _fixture_activity(i) for i in ids]
    return [a for a in found if a is not None and a.status in visible]
