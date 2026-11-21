"""Onboarding wizard steps.

Owner: M8 | Layer: L4 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Three skippable steps (Frontend doc §3):
1. "Hồ sơ" — faculty, cohort, campuses, formats, interests (this module's form).
2. "Điểm rèn luyện" — embeds M5's score form partial (`/partials/score-form`).
3. "Lịch bận" — M7's "Kết nối Google Calendar" button + preview of busy time, and/or manual
   weekly slots (this module).
Finishing (or skipping) step 3 sets `onboarding_completed`; the home route (M7) stops
redirecting to /onboarding (IO-16).
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.events import UserContextChanged
from app.contracts.profile import ProfileDTO
from app.core import events
from app.models.profile import StudentProfile
from app.modules.profile import service


@dataclass(frozen=True)
class Step:
    number: int
    title_vi: str


STEPS: tuple[Step, ...] = (
    Step(1, "Hồ sơ"),
    Step(2, "Điểm rèn luyện hiện có"),
    Step(3, "Lịch bận"),
)
LAST_STEP = STEPS[-1].number


def clamp_step(step: int | None) -> int:
    """[pure] Đưa số bước về khoảng hợp lệ 1..3.

    Đầu vào: step (có thể None hoặc ngoài khoảng).
    Đầu ra: int trong 1..LAST_STEP.
    Cam kết: không bao giờ ném lỗi.
    Lỗi: không có.
    Tác dụng: không có.

    >>> clamp_step(9), clamp_step(None)
    (3, 1)
    """
    if step is None:
        return 1
    return max(1, min(LAST_STEP, step))


def next_step(step: int) -> int | None:
    """[pure] Bước tiếp theo; None khi đã là bước cuối.

    Đầu vào: step hiện tại.
    Đầu ra: int hoặc None.
    Cam kết: thứ tự cố định 1 → 2 → 3.
    Lỗi: không có.
    Tác dụng: không có.

    >>> next_step(1), next_step(3)
    (2, None)
    """
    step = clamp_step(step)
    return step + 1 if step < LAST_STEP else None


def complete_onboarding(db: Session, user_id: UUID) -> ProfileDTO:
    """[service][write] Đánh dấu user đã hoàn tất (hoặc bỏ qua) onboarding.

    Đầu vào: db, user_id.
    Đầu ra: ProfileDTO với onboarding_completed=True.
    Cam kết: idempotent; tạo hồ sơ rỗng nếu chưa có (giá trị trung tính, PRO-01).
    Lỗi: không có.
    Tác dụng: UPDATE student_profiles (flush), publish UserContextChanged(reason="profile").
    """
    service.get_profile(db, user_id)  # creates the row if missing
    row = db.get(StudentProfile, user_id)
    if row is not None and not row.onboarding_completed:
        row.onboarding_completed = True
        db.flush()
        events.publish(db, UserContextChanged(user_id=user_id, reason="profile"))
    return service.get_profile(db, user_id)
