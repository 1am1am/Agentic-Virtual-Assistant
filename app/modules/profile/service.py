"""Profile, terms (resolve_term), busy slots, busy intervals, conflict detection.

Owner: M8 | Layer: L4 | Status: implemented (Google/catalog calls go through integrations.py)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.8
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Transactions: no function here commits (IO-06); the route / job owns the transaction. Writes are
flushed so the caller sees ids. Side effects on other modules go through
``UserContextChanged`` (published, dispatched after commit).
Privacy: nothing here ever calls the LLM; the only LLM input M8 may build is the P1 pasted
timetable text (timetable.py), never profiles, slots or calendar data (IO-57).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import yaml
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.activity import ActivityDTO
from app.contracts.common import Interval
from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    BusySlotKind,
    BusySlotSource,
    ConflictStatus,
    ParticipationStatus,
)
from app.contracts.events import UserContextChanged
from app.contracts.profile import (
    BusySlotCreate,
    BusySlotDTO,
    ConflictResult,
    ProfileDTO,
    ProfileUpdate,
    TermDTO,
)
from app.core import events, timeutil
from app.core.accounts import take_attempt
from app.core.errors import NotFoundError, ValidationError
from app.models.profile import BusySlot, StudentProfile, Term
from app.models.tracker import Participation
from app.modules.profile import conflicts, integrations, schedule, timetable

_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "vocab"


def _load_codes(name: str) -> frozenset[str]:
    path = _DATA_DIR / f"{name}.yaml"
    if not path.is_file():
        return frozenset()
    return frozenset((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).keys())


# Vocabularies are loaded once at import (IO-66: never hard-coded).
FACULTY_CODES = _load_codes("faculties")
CAMPUS_CODES = _load_codes("campuses")
MAX_COHORT_LENGTH = 20
# Statuses whose sessions count as "busy" for the student (spec §6.6.7).
BUSY_PARTICIPATION_STATUSES = (ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED)


# --- conversions (ORM -> DTO, only inside this module) ------------------------------------------


def _term_dto(term: Term) -> TermDTO:
    return TermDTO(
        id=term.id,
        code=term.code,
        name=term.name,
        start_date=term.start_date,
        end_date=term.end_date,
        is_current=term.is_current,
    )


def _profile_dto(row: StudentProfile) -> ProfileDTO:
    formats = [ActivityFormat(v) for v in row.preferred_formats or [] if v in ActivityFormat]
    tags = [ActivityTag(v) for v in row.interest_tags or [] if v in ActivityTag]
    return ProfileDTO(
        user_id=row.user_id,
        faculty_code=row.faculty_code,
        cohort=row.cohort,
        preferred_campus_codes=list(row.preferred_campus_codes or []),
        preferred_formats=formats,
        interest_tags=tags,
        current_term_id=row.current_term_id,
        onboarding_completed=bool(row.onboarding_completed),
    )


def _slot_dto(row: BusySlot) -> BusySlotDTO:
    return BusySlotDTO(
        id=row.id,
        term_id=row.term_id,
        kind=BusySlotKind(row.kind),
        weekday=row.weekday,
        start_time=row.start_time,
        end_time=row.end_time,
        start_at=schedule.as_utc(row.start_at) if row.start_at else None,
        end_at=schedule.as_utc(row.end_at) if row.end_at else None,
        label=row.label,
        source=BusySlotSource(row.source),
    )


# --- terms -------------------------------------------------------------------------------------


def _default_term_for(day: date) -> tuple[str, str, date, date]:
    """HCMUS-style default term covering ``day`` (used only when no term was seeded).

    HK1 = 01/09 – 15/01, HK2 = 16/01 – 30/06, HK3 (hè) = 01/07 – 31/08.
    """
    y = day.year
    if day >= date(y, 9, 1):
        return (
            f"{y}-{y + 1}-HK1",
            f"Học kỳ 1, năm học {y}–{y + 1}",
            date(y, 9, 1),
            date(y + 1, 1, 15),
        )
    if day <= date(y, 1, 15):
        return (
            f"{y - 1}-{y}-HK1",
            f"Học kỳ 1, năm học {y - 1}–{y}",
            date(y - 1, 9, 1),
            date(y, 1, 15),
        )
    if day <= date(y, 6, 30):
        return f"{y - 1}-{y}-HK2", f"Học kỳ 2, năm học {y - 1}–{y}", date(y, 1, 16), date(y, 6, 30)
    return f"{y - 1}-{y}-HK3", f"Học kỳ 3, năm học {y - 1}–{y}", date(y, 7, 1), date(y, 8, 31)


def _term_covering(db: Session, day: date) -> Term | None:
    stmt = (
        select(Term)
        .where(Term.start_date <= day, Term.end_date >= day)
        .order_by(Term.start_date.desc())
        .limit(1)
    )
    return db.scalars(stmt).first()


def get_current_term(db: Session) -> TermDTO:
    """[service][read/write] Học kỳ hiện tại.

    Đầu vào: db.
    Đầu ra: TermDTO của dòng is_current; nếu chưa đánh dấu thì học kỳ chứa ngày hôm nay.
    Cam kết: luôn trả về một TermDTO. Khi bảng terms chưa được seed (scripts/seed_demo.py),
             tự tạo học kỳ mặc định theo lịch HCMUS và đánh dấu is_current (chỉ một dòng).
    Lỗi: không có.
    Tác dụng: có thể INSERT một dòng terms (flush, không commit).
    """
    current = db.scalars(select(Term).where(Term.is_current.is_(True)).limit(1)).first()
    if current is not None:
        return _term_dto(current)
    today = timeutil.to_local(timeutil.now()).date()
    covering = _term_covering(db, today)
    if covering is not None:
        return _term_dto(covering)
    code, name, start, end = _default_term_for(today)
    existing = db.scalars(select(Term).where(Term.code == code)).first()
    if existing is not None:
        return _term_dto(existing)
    term = Term(code=code, name=name, start_date=start, end_date=end, is_current=True)
    db.add(term)
    db.flush()
    return _term_dto(term)


def get_term_for(db: Session, when: datetime | None) -> TermDTO:
    """[service][read] Học kỳ chứa thời điểm ``when`` (theo ngày giờ Việt Nam).

    Đầu vào: db, when (None = hiện tại).
    Đầu ra: TermDTO; ngoài mọi học kỳ đã biết → học kỳ hiện tại.
    Cam kết: không bao giờ trả None.
    Lỗi: không có.
    Tác dụng: như get_current_term khi phải dùng học kỳ hiện tại.
    """
    if when is None:
        return get_current_term(db)
    term = _term_covering(db, timeutil.to_local(when).date())
    return _term_dto(term) if term is not None else get_current_term(db)


_TERM_CODE_RE = re.compile(r"^(\d{4})-(\d{4})-(HK[123])$")
_ACADEMIC_YEAR_RE = re.compile(r"^(\d{4})-(\d{4})$")


def parse_term_code(code: str, fallback_day: date | None = None) -> tuple[str, str]:
    """Read the semester and academic year, including terms with a custom code."""
    match = _TERM_CODE_RE.fullmatch(code.strip())
    if not match:
        day = fallback_day or timeutil.to_local(timeutil.now()).date()
        code = _default_term_for(day)[0]
    year, semester = code.rsplit("-", 1)
    return semester, year


def get_term_by_id(db: Session, term_id: UUID) -> TermDTO | None:
    """Return ``TermDTO`` for ``term_id`` or ``None`` if absent."""
    row = db.get(Term, term_id)
    return _term_dto(row) if row is not None else None


def _period_day(semester: str, academic_year: str) -> date:
    """Validate the period and return a date within the standard HCMUS semester."""
    sem = semester.strip().upper()
    if sem not in {"HK1", "HK2", "HK3"}:
        raise ValidationError(
            message_vi="Học kỳ không hợp lệ (chọn HK1, HK2 hoặc HK3).",
            details={"semester": semester},
        )
    ym = _ACADEMIC_YEAR_RE.match(academic_year.strip())
    if not ym:
        raise ValidationError(
            message_vi="Năm học không hợp lệ (định dạng YYYY-YYYY).",
            details={"academic_year": academic_year},
        )
    start_year, end_year = int(ym.group(1)), int(ym.group(2))
    if end_year != start_year + 1 or start_year < 2000 or start_year > 2100:
        raise ValidationError(
            message_vi="Năm học phải là hai năm liên tiếp (ví dụ 2026-2027).",
            details={"academic_year": academic_year},
        )

    return {
        "HK1": date(start_year, 10, 1),
        "HK2": date(end_year, 3, 1),
        "HK3": date(end_year, 8, 1),
    }[sem]


def find_term_by_period(db: Session, semester: str, academic_year: str) -> TermDTO | None:
    """Look up existing semesters, including imported terms with custom codes."""
    day = _period_day(semester, academic_year)
    code = _default_term_for(day)[0]
    existing = db.scalars(select(Term).where(Term.code == code)).first()
    if existing:
        return _term_dto(existing)
    covering = _term_covering(db, day)
    if covering and parse_term_code(covering.code, covering.start_date) == parse_term_code(code):
        return _term_dto(covering)
    return None


def get_or_create_term_by_period(db: Session, semester: str, academic_year: str) -> TermDTO:
    """Reuse a ledger period or create a non-current semester after an explicit selection."""
    existing = find_term_by_period(db, semester, academic_year)
    if existing:
        return existing
    code, name, start, end = _default_term_for(_period_day(semester, academic_year))
    # Concurrent selections share a period without changing anyone's current semester.
    db.execute(
        insert(Term)
        .values(code=code, name=name, start_date=start, end_date=end, is_current=False)
        .on_conflict_do_nothing(index_elements=[Term.code])
    )
    return _term_dto(db.scalars(select(Term).where(Term.code == code)).one())


def _admission_year(cohort: str | None) -> int | None:
    """Read a year-based intake (2024, K24, Khóa 2024), ignoring unrelated profile text."""
    match = re.fullmatch(
        r"(?:(?:khóa|khoá|khoa)\s*)?(?:k\s*)?([0-9]{2}|20[0-9]{2})",
        (cohort or "").strip(),
        re.IGNORECASE,
    )
    if not match:
        return None
    digits = match[1]
    return int(digits) + (2000 if len(digits) == 2 else 0)


def list_academic_years(
    db: Session,
    joined: date,
    today: date,
    saved_term_ids: list[UUID],
    *,
    user_id: UUID | None = None,
) -> list[str]:
    """Start at intake or account creation, keeping saved history and next school year."""

    def school_year(day: date) -> int:
        return int(_default_term_for(day)[0].split("-", 1)[0])

    current = school_year(today)
    cohort = (
        db.scalar(select(StudentProfile.cohort).where(StudentProfile.user_id == user_id))
        if user_id is not None
        else None
    )
    start = min(_admission_year(cohort) or school_year(joined), current)
    years = {f"{y}-{y + 1}" for y in range(start, current + 2)}
    if saved_term_ids:
        for term in db.scalars(select(Term).where(Term.id.in_(saved_term_ids))):
            years.add(parse_term_code(term.code, term.start_date)[1])
    return sorted(years)


def resolve_term(db: Session, user_id: UUID) -> TermDTO:
    """[service][read] Học kỳ dùng cho user này ở MỌI module (CR-12).

    Đầu vào: db, user_id.
    Đầu ra: profile.current_term_id nếu đã chọn và còn tồn tại, ngược lại get_current_term().
    Cam kết: không tạo profile; không bao giờ trả None.
    Lỗi: không có.
    Tác dụng: như get_current_term.
    """
    term_id = db.scalar(
        select(StudentProfile.current_term_id).where(StudentProfile.user_id == user_id)
    )
    if term_id is not None:
        term = db.get(Term, term_id)
        if term is not None:
            return _term_dto(term)
    return get_current_term(db)


# --- profile ------------------------------------------------------------------------------------


def _profile_row(db: Session, user_id: UUID) -> StudentProfile:
    row = db.get(StudentProfile, user_id)
    if row is None:
        row = StudentProfile(
            user_id=user_id,
            preferred_campus_codes=[],
            preferred_formats=[],
            interest_tags=[],
            onboarding_completed=False,
        )
        db.add(row)
        db.flush()
    return row


def get_profile(db: Session, user_id: UUID) -> ProfileDTO:
    """[service][read/write] Hồ sơ của chính user; tạo hồ sơ rỗng nếu chưa có.

    Đầu vào: db, user_id (người đang đăng nhập).
    Đầu ra: ProfileDTO (mặc định trung tính: danh sách rỗng, chưa onboarding, PRO-01).
    Cam kết: chỉ đọc/ghi dòng của user_id (IO-07).
    Lỗi: không có.
    Tác dụng: có thể INSERT student_profiles (flush, không commit).
    """
    return _profile_dto(_profile_row(db, user_id))


def update_profile(db: Session, user_id: UUID, update: ProfileUpdate) -> ProfileDTO:
    """[service][write] Cập nhật hồ sơ; chỉ áp dụng các trường có trong model_fields_set.

    Đầu vào: db, user_id, ProfileUpdate (partial, IO-29: đặt None = xóa giá trị).
    Đầu ra: ProfileDTO sau khi cập nhật.
    Cam kết: mã khoa/cơ sở kiểm tra theo data/vocab; danh sách None → []; publish
             UserContextChanged(reason="profile").
    Lỗi: ValidationError (details theo tên trường) khi mã không hợp lệ hoặc học kỳ không tồn tại.
    Tác dụng: UPDATE student_profiles (flush), xếp hàng event.
    """
    row = _profile_row(db, user_id)
    fields = update.model_fields_set
    errors: dict[str, str] = {}
    if "faculty_code" in fields:
        code = (update.faculty_code or "").strip() or None
        if code is not None and FACULTY_CODES and code not in FACULTY_CODES:
            errors["faculty_code"] = "Khoa không có trong danh sách."
        row.faculty_code = code
    if "cohort" in fields:
        cohort = (update.cohort or "").strip() or None
        if cohort is not None and len(cohort) > MAX_COHORT_LENGTH:
            errors["cohort"] = f"Khóa tối đa {MAX_COHORT_LENGTH} ký tự."
        row.cohort = cohort
    if "preferred_campus_codes" in fields:
        campuses = list(dict.fromkeys(update.preferred_campus_codes or []))
        unknown = [c for c in campuses if CAMPUS_CODES and c not in CAMPUS_CODES]
        if unknown:
            errors["preferred_campus_codes"] = "Cơ sở không có trong danh sách."
        row.preferred_campus_codes = campuses
    if "preferred_formats" in fields:
        row.preferred_formats = [f.value for f in dict.fromkeys(update.preferred_formats or [])]
    if "interest_tags" in fields:
        row.interest_tags = [t.value for t in dict.fromkeys(update.interest_tags or [])]
    if "current_term_id" in fields:
        if update.current_term_id is not None and db.get(Term, update.current_term_id) is None:
            errors["current_term_id"] = "Học kỳ không tồn tại."
        row.current_term_id = update.current_term_id
    if errors:
        raise ValidationError("Hồ sơ chưa hợp lệ. Vui lòng kiểm tra lại.", details=errors)
    row.updated_at = timeutil.now()
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="profile"))
    return _profile_dto(row)


def complete_onboarding(db: Session, user_id: UUID) -> ProfileDTO:
    """[service][write] Đánh dấu user đã hoàn tất (hoặc bỏ qua) onboarding.

    Đầu vào: db, user_id (người đang đăng nhập hoặc tài khoản demo do script seed).
    Đầu ra: ProfileDTO với onboarding_completed=True.
    Cam kết: idempotent; tạo hồ sơ rỗng nếu chưa có (giá trị trung tính, PRO-01); chỉ khi đổi
             từ False sang True mới publish UserContextChanged (gọi lần 2 không phát lại).
    Lỗi: không có.
    Tác dụng: UPDATE student_profiles (flush, không commit), xếp hàng event reason="profile".
    """
    row = _profile_row(db, user_id)
    if not row.onboarding_completed:
        row.onboarding_completed = True
        row.updated_at = timeutil.now()
        db.flush()
        events.publish(db, UserContextChanged(user_id=user_id, reason="profile"))
    return _profile_dto(row)


# --- busy slots ---------------------------------------------------------------------------------


def list_busy_slots(db: Session, user_id: UUID, term_id: UUID) -> list[BusySlotDTO]:
    """[service][read] Lịch bận thủ công của user trong một học kỳ.

    Đầu vào: db, user_id, term_id.
    Đầu ra: list[BusySlotDTO]: hằng tuần (theo thứ, giờ) trước, rồi một lần (theo thời điểm).
    Cam kết: chỉ dòng của user_id.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    rows = db.scalars(
        select(BusySlot).where(BusySlot.user_id == user_id, BusySlot.term_id == term_id)
    ).all()
    weekly = sorted(
        (r for r in rows if r.kind == BusySlotKind.WEEKLY),
        key=lambda r: (r.weekday or 0, r.start_time),
    )
    one_off = sorted(
        (r for r in rows if r.kind == BusySlotKind.ONE_OFF),
        key=lambda r: (
            schedule.as_utc(r.start_at) if r.start_at else datetime.min.replace(tzinfo=UTC)
        ),
    )
    return [_slot_dto(r) for r in (*weekly, *one_off)]


def add_busy_slot(db: Session, user_id: UUID, term_id: UUID, slot: BusySlotCreate) -> BusySlotDTO:
    """[service][write] Thêm một lịch bận thủ công (hằng tuần hoặc một lần).

    Đầu vào: db, user_id, term_id, BusySlotCreate.
    Đầu ra: BusySlotDTO vừa tạo (source=manual).
    Cam kết: kiểm tra bằng schedule.validate_slot (lịch qua đêm và lịch một lần đã kết thúc bị
             từ chối); publish
             UserContextChanged(reason="busy_slots"). Dữ liệu này không bao giờ gửi cho LLM.
    Lỗi: ValidationError (dữ liệu sai / học kỳ không tồn tại).
    Tác dụng: INSERT busy_slots (flush), xếp hàng event.
    """
    if db.get(Term, term_id) is None:
        raise ValidationError("Học kỳ không tồn tại.", details={"term_id": "Học kỳ không tồn tại."})
    clean = schedule.validate_slot(slot, now=timeutil.now())
    row = BusySlot(
        user_id=user_id,
        term_id=term_id,
        kind=clean.kind.value,
        weekday=clean.weekday,
        start_time=clean.start_time,
        end_time=clean.end_time,
        start_at=clean.start_at,
        end_at=clean.end_at,
        label=clean.label,
        source=BusySlotSource.MANUAL.value,
    )
    db.add(row)
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="busy_slots"))
    return _slot_dto(row)


def delete_busy_slot(db: Session, user_id: UUID, slot_id: UUID) -> None:
    """[service][write] Xóa một lịch bận của chính user.

    Đầu vào: db, user_id, slot_id.
    Đầu ra: None.
    Cam kết: lịch của người khác → NotFoundError (không lộ sự tồn tại, IO-54).
    Lỗi: NotFoundError.
    Tác dụng: DELETE busy_slots (flush), publish UserContextChanged(reason="busy_slots").
    """
    row = db.get(BusySlot, slot_id)
    if row is None or row.user_id != user_id:
        raise NotFoundError("Không tìm thấy lịch bận.")
    db.delete(row)
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="busy_slots"))


# --- busy intervals and conflicts ---------------------------------------------------------------


def get_busy_intervals(
    db: Session,
    user_id: UUID,
    start: datetime,
    end: datetime,
    exclude_activity: ActivityDTO | None = None,
) -> list[Interval]:
    """[service][read] Mọi khoảng bận của user trong [start, end), đã gộp và sắp xếp.

    Đầu vào: db, user_id, start/end aware UTC, exclude_activity (hoạt động đang được kiểm tra).
    Đầu ra: list[Interval]: lịch học hằng tuần (kind=class, bung theo ngày ∩ học kỳ), lịch bận
            một lần (busy), Google (google, label=None), buổi của hoạt động planned/registered
            khác (activity, label=tên hoạt động).
    Cam kết: bỏ chính exclude_activity khỏi phần "hoạt động khác"; bỏ khối Google trùng buổi
             của exclude_activity ±5 phút (ADR-12); hoạt động đã hủy không tính là bận.
    Lỗi: không ném lỗi Google (chưa kết nối/hết hạn → chỉ lịch thủ công).
    Tác dụng: chỉ đọc (bảng busy_slots, terms, participations của M8; M7/M6 qua service).
    """
    start, end = schedule.as_utc(start), schedule.as_utc(end)
    if end <= start:
        return []
    intervals: list[Interval] = []
    rows = db.execute(
        select(BusySlot, Term.start_date, Term.end_date)
        .join(Term, Term.id == BusySlot.term_id)
        .where(BusySlot.user_id == user_id)
    ).all()
    for slot, term_start, term_end in rows:
        if slot.kind == BusySlotKind.WEEKLY:
            if slot.weekday is None or slot.start_time is None or slot.end_time is None:
                continue
            intervals.extend(
                schedule.expand_weekly(
                    slot.weekday,
                    slot.start_time,
                    slot.end_time,
                    slot.label,
                    term_start,
                    term_end,
                    start,
                    end,
                )
            )
        elif slot.start_at is not None and slot.end_at is not None:
            interval = schedule.one_off_interval(slot.start_at, slot.end_at, slot.label)
            if schedule.overlaps(interval.start, interval.end, start, end):
                intervals.append(interval)

    google = integrations.list_google_busy(db, user_id, start, end)
    if exclude_activity is not None:
        google = schedule.drop_self_conflicts(google, exclude_activity)
    intervals.extend(google)

    stmt = select(Participation.activity_id, Participation.selected_session_ids).where(
        Participation.user_id == user_id,
        Participation.status.in_([s.value for s in BUSY_PARTICIPATION_STATUSES]),
    )
    if exclude_activity is not None:
        stmt = stmt.where(Participation.activity_id != exclude_activity.id)
    selections = {aid: list(sel or []) for aid, sel in db.execute(stmt).all()}
    for activity in integrations.get_activities(db, list(selections)):
        if activity.status == ActivityStatus.CANCELLED:
            continue
        for interval in schedule.activity_busy_intervals(activity, selections.get(activity.id)):
            if schedule.overlaps(interval.start, interval.end, start, end):
                intervals.append(interval)

    return sorted(intervals, key=lambda i: (i.start, i.end, i.kind.value))


def detect_conflict(
    busy: list[Interval], activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> ConflictResult:
    """[pure] Bắt trùng lịch (spec §6.6.7) — xem thuật toán ở conflicts.py.

    Đầu vào: busy, activity, selected_session_ids.
    Đầu ra: ConflictResult.
    Cam kết: không bao giờ "conflict" khi chưa rõ giờ; tất định.
    Lỗi: không có.
    Tác dụng: không có.
    """
    return conflicts.detect_conflict(busy, activity, selected_session_ids)


def check_conflict(
    db: Session,
    user_id: UUID,
    activity: ActivityDTO,
    selected_session_ids: list[UUID] | None = None,
) -> ConflictResult:
    """[service][read] Trùng lịch của một hoạt động với toàn bộ lịch bận của user.

    Đầu vào: db, user_id, activity, selected_session_ids.
    Đầu ra: ConflictResult; chưa kết nối Google → message_vi thêm "(chưa có lịch Google)".
    Cam kết: hoạt động chưa rõ giờ → unknown mà không cần đọc DB.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    window = schedule.activity_window(activity)
    if window is None:
        return conflicts.detect_conflict([], activity, selected_session_ids)
    busy = get_busy_intervals(db, user_id, window[0], window[1], exclude_activity=activity)
    result = conflicts.detect_conflict(busy, activity, selected_session_ids)
    if result.status != ConflictStatus.UNKNOWN and not integrations.google_connected(db, user_id):
        result = result.model_copy(
            update={"message_vi": result.message_vi + conflicts.NO_GOOGLE_SUFFIX}
        )
    return result


# --- P1 timetable ------------------------------------------------------------------------------


def parse_timetable_text(db: Session, user_id: UUID, text: str) -> list[BusySlotCreate]:
    """[service][read] P1: đọc thời khóa biểu dán dạng text → các lịch bận hằng tuần (chưa lưu).

    Đầu vào: db, user_id, text (chỉ dùng trong lần gọi này, KHÔNG lưu, IO-57).
    Đầu ra: list[BusySlotCreate] kind=weekly để user xem lại rồi xác nhận.
    Cam kết: khi FEATURE_TIMETABLE_PARSE bật thì dùng LLM (chỉ đoạn text dán, IO-57), lỗi LLM thì
             rơi về bộ nhận diện theo quy tắc; tắt cờ thì chỉ dùng bộ theo quy tắc; xem timetable.py.
    Lỗi: ValidationError khi text rỗng/quá dài hoặc không nhận diện được dòng nào.
    Tác dụng: khi cờ bật ghi 1 dòng đếm lượt vào auth_rate_limits (tối đa 5 lần/10 phút/người
             dùng, vượt thì chỉ dùng bộ theo quy tắc); không lưu text.
    """
    allow_llm = True
    if timetable.feature_enabled():
        allow_llm = take_attempt(
            db,
            get_settings().secret_key,
            f"timetable:{user_id}",
            timetable.LLM_MAX_PER_WINDOW,
            timetable.LLM_WINDOW,
        )
        db.commit()  # keep the count even when a later step fails
    try:
        return timetable.parse_with_fallback(text, user_id, allow_llm=allow_llm)
    except ValidationError as exc:
        if not allow_llm and (exc.details or {}).get("text") == "Không nhận diện được dòng nào.":
            raise ValidationError(timetable.RATE_LIMITED_VI, details=exc.details) from exc
        raise
