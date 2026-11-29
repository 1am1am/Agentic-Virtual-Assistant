"""P1 timetable import from pasted text (PRO-06) — temporary rule-based fallback, no LLM yet.

Owner: M8 | Layer: L4 | Status: fallback (P1). The real feature uses Gemini behind
FEATURE_TIMETABLE_PARSE (prompt prompts/timetable/v1.md); until then a deterministic line parser
recognises simple lines such as:

    Thứ 2  07:30-09:30  Cấu trúc dữ liệu
    T4, 13h00 – 16h30, Mạng máy tính
    Chủ nhật 8g - 11g Tiếng Anh

Privacy (IO-57): the pasted text is used only inside this call and is never stored or logged.
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md
"""

import os
import re
from datetime import time
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.enums import BusySlotKind, BusySlotSource
from app.contracts.events import UserContextChanged
from app.contracts.profile import BusySlotCreate
from app.core import events, timeutil
from app.core.errors import ValidationError
from app.models.profile import BusySlot
from app.modules.profile import schedule

MAX_TEXT_CHARS = 5000
MAX_SLOTS = 40
DEVELOPING_MSG_VI = (
    "Tính năng đọc thời khóa biểu bằng AI đang phát triển. "
    "Bản hiện tại chỉ nhận diện các dòng dạng “Thứ 2 07:30-09:30 Tên môn”; "
    "bạn có thể nhập tay ở bảng lịch bận."
)
PRIVACY_WARNING_VI = "Nội dung dán vào chỉ dùng để đọc lịch ngay lúc này và không được lưu lại."

_WEEKDAY_WORDS = {
    "hai": 0,
    "ba": 1,
    "tư": 2,
    "tu": 2,
    "năm": 3,
    "nam": 3,
    "sáu": 4,
    "sau": 4,
    "bảy": 5,
    "bay": 5,
}
_WEEKDAY_RE = re.compile(
    r"(?P<cn>chủ\s*nhật|chu\s*nhat|\bcn\b)"
    r"|(?:thứ|thu|\bt)\s*(?P<num>[2-7])\b"
    r"|(?:thứ|thu)\s+(?P<word>hai|ba|tư|tu|năm|nam|sáu|sau|bảy|bay)\b",
    re.IGNORECASE,
)
_TIME = r"(?P<{n}h>[01]?\d|2[0-3])\s*(?:[:hg]\s*(?P<{n}m>[0-5]\d)?)?"
_RANGE_RE = re.compile(
    _TIME.format(n="a") + r"\s*(?:-|–|—|đến|den|to)\s*" + _TIME.format(n="b"), re.IGNORECASE
)


def feature_enabled() -> bool:
    """[config] FEATURE_TIMETABLE_PARSE (mặc định false, .env.example).

    Đầu vào: biến môi trường.
    Đầu ra: bool.
    Cam kết: chỉ đọc cờ, không đổi hành vi bản fallback.
    Lỗi: không có.
    Tác dụng: không có.
    """
    # TODO: Future update - M1 Settings: move this flag into app/config.py (Settings) and read
    # get_settings().feature_timetable_parse here.
    return os.getenv("FEATURE_TIMETABLE_PARSE", "false").strip().lower() in {"1", "true", "yes"}


def _weekday(line: str) -> tuple[int, tuple[int, int]] | None:
    match = _WEEKDAY_RE.search(line)
    if match is None:
        return None
    if match.group("cn"):
        return 6, match.span()
    if match.group("num"):
        return int(match.group("num")) - 2, match.span()
    return _WEEKDAY_WORDS[match.group("word").lower()], match.span()


def parse_line(line: str) -> BusySlotCreate | None:
    """[pure] Nhận diện một dòng thời khóa biểu; None nếu không đọc được.

    Đầu vào: một dòng text.
    Đầu ra: BusySlotCreate weekly (label = phần còn lại của dòng) hoặc None.
    Cam kết: không đoán: thiếu thứ hoặc thiếu khoảng giờ → None.
    Lỗi: không có.
    Tác dụng: không có.

    >>> s = parse_line("Thứ 2  07:30-09:30  Cấu trúc dữ liệu")
    >>> (s.weekday, s.start_time.isoformat(), s.end_time.isoformat(), s.label)
    (0, '07:30:00', '09:30:00', 'Cấu trúc dữ liệu')
    """
    found = _weekday(line)
    times = _RANGE_RE.search(line)
    if found is None or times is None:
        return None
    weekday, wd_span = found
    start = time(int(times.group("ah")), int(times.group("am") or 0))
    end = time(int(times.group("bh")), int(times.group("bm") or 0))
    if start >= end:
        return None
    (a0, a1), (b0, b1) = sorted([wd_span, times.span()])
    if b0 < a1:  # overlapping matches: not a timetable line we understand
        return None
    rest = f"{line[:a0]} {line[a1:b0]} {line[b1:]}"
    label = re.sub(r"[\s,;:|·\-–]+", " ", rest).strip() or None
    if label is not None:
        label = label[: schedule.MAX_LABEL_LENGTH]
    return BusySlotCreate(
        kind=BusySlotKind.WEEKLY, weekday=weekday, start_time=start, end_time=end, label=label
    )


def parse_text(text: str) -> list[BusySlotCreate]:
    """[pure] Đọc cả đoạn thời khóa biểu (bản fallback theo quy tắc, không dùng LLM).

    Đầu vào: text người dùng dán (không lưu).
    Đầu ra: list[BusySlotCreate] đã bỏ trùng, tối đa MAX_SLOTS.
    Cam kết: không gọi LLM, không lưu text.
    Lỗi: ValidationError khi rỗng / quá dài / không nhận diện được dòng nào
         (message_vi = "Tính năng ... đang phát triển ..." hướng dẫn nhập tay).
    Tác dụng: không có.
    """
    if not text or not text.strip():
        raise ValidationError("Hãy dán thời khóa biểu.", details={"text": "Chưa có nội dung."})
    if len(text) > MAX_TEXT_CHARS:
        raise ValidationError(
            "Nội dung quá dài.", details={"text": f"Tối đa {MAX_TEXT_CHARS} ký tự."}
        )
    # TODO: Future update - P1 AI timetable parsing (FEATURE_TIMETABLE_PARSE): when
    # app/llm/gateway.py is ready, call generate_structured(purpose=LLMPurpose.TIMETABLE,
    # prompt_version="timetable/v1", user_content=wrap_untrusted(prepare_untrusted_text(text)),
    # cacheable=False, user_id=user_id) HERE, validate the output with Pydantic and keep this
    # rule-based parser as the fallback when the LLM is unavailable (IO-57: only this text).
    slots: list[BusySlotCreate] = []
    for raw_line in text.splitlines():
        slot = parse_line(raw_line.strip())
        if slot is not None and slot not in slots:
            slots.append(slot)
        if len(slots) >= MAX_SLOTS:
            break
    if not slots:
        raise ValidationError(DEVELOPING_MSG_VI, details={"text": "Không nhận diện được dòng nào."})
    return slots


def save_imported_slots(
    db: Session, user_id: UUID, term_id: UUID, slots: list[BusySlotCreate]
) -> int:
    """[service][write] Lưu các lịch bận user đã xác nhận từ thời khóa biểu (source=timetable_import).

    Đầu vào: db, user_id, term_id (đã kiểm tra tồn tại ở route), slots đã xác nhận.
    Đầu ra: số dòng đã thêm.
    Cam kết: mỗi slot qua schedule.validate_slot; publish UserContextChanged(reason="busy_slots").
    Lỗi: ValidationError nếu một slot không hợp lệ (không lưu dòng nào — caller rollback).
    Tác dụng: INSERT busy_slots (flush, không commit).
    """
    now = timeutil.now()
    clean = [schedule.validate_slot(s, now=now) for s in slots]
    for slot in clean:
        db.add(
            BusySlot(
                user_id=user_id,
                term_id=term_id,
                kind=slot.kind.value,
                weekday=slot.weekday,
                start_time=slot.start_time,
                end_time=slot.end_time,
                start_at=slot.start_at,
                end_at=slot.end_at,
                label=slot.label,
                source=BusySlotSource.TIMETABLE_IMPORT.value,
            )
        )
    db.flush()
    if clean:
        events.publish(db, UserContextChanged(user_id=user_id, reason="busy_slots"))
    return len(clean)
