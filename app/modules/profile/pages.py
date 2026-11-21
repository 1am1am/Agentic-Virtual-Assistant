"""Read helpers used only by this module's pages (web.py): term picker, 7-day busy preview.

Owner: M8 | Layer: L4 | Status: implemented
Private to this module: other modules must not import it. Kept out of service.py so the public
entry file matches the frozen contract (docs/03 §4.8, tests/contract/signatures.txt) exactly.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md
"""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.common import Interval
from app.contracts.profile import TermDTO
from app.core import timeutil
from app.models.profile import Term
from app.modules.profile import service


def list_terms(db: Session) -> list[TermDTO]:
    """[service][read] Mọi học kỳ (mới nhất trước) cho ô chọn học kỳ trên form hồ sơ.

    Đầu vào: db.
    Đầu ra: list[TermDTO].
    Cam kết: luôn có ít nhất học kỳ hiện tại.
    Lỗi: không có.
    Tác dụng: như service.get_current_term nếu bảng rỗng.
    """
    current = service.get_current_term(db)
    rows = db.scalars(select(Term).order_by(Term.start_date.desc())).all()
    return [
        TermDTO(
            id=t.id,
            code=t.code,
            name=t.name,
            start_date=t.start_date,
            end_date=t.end_date,
            is_current=t.is_current,
        )
        for t in rows
    ] or [current]


def preview_busy_week(db: Session, user_id: UUID) -> list[Interval]:
    """[service][read] Khoảng bận 7 ngày tới (xem trước ở onboarding bước 3 và /profile).

    Đầu vào: db, user_id.
    Đầu ra: list[Interval] từ hôm nay 00:00 (giờ VN) đến +7 ngày.
    Cam kết: như service.get_busy_intervals.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    today = timeutil.to_local(timeutil.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    return service.get_busy_intervals(db, user_id, today, today + timedelta(days=7))
