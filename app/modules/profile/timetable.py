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

import logging
import os
import re
import unicodedata
from datetime import time, timedelta
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import Session

from app.contracts.common import FrozenModel
from app.contracts.enums import BusySlotKind, BusySlotSource, LLMPurpose
from app.contracts.events import UserContextChanged
from app.contracts.profile import BusySlotCreate
from app.core import events, timeutil
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError, ValidationError
from app.llm.gateway import generate_structured, load_prompt
from app.llm.prompts import render_user
from app.models.profile import BusySlot
from app.modules.profile import schedule

logger = logging.getLogger(__name__)

PROMPT_VERSION = "timetable/v1"
MAX_TEXT_CHARS = 5000
MAX_SLOTS = 40
DEVELOPING_MSG_VI = (
    "Tính năng đọc thời khóa biểu bằng AI đang phát triển. "
    "Bản hiện tại chỉ nhận diện các dòng dạng “Thứ 2 07:30-09:30 Tên môn”; "
    "bạn có thể nhập tay ở bảng lịch bận."
)
PRIVACY_WARNING_VI = "Nội dung dán vào chỉ dùng để đọc lịch ngay lúc này và không được lưu lại."
AI_PRIVACY_WARNING_VI = (
    "Nội dung bạn dán sẽ được gửi cho dịch vụ AI (Google Gemini) để đọc lịch, chỉ dùng ngay lúc này "
    "và không được lưu lại. Đừng dán MSSV, họ tên, số điện thoại hay thông tin cá nhân khác."
)
NOT_RECOGNISED_VI = (
    "Không đọc được buổi học nào. Hãy kiểm tra lại nội dung hoặc nhập từng dòng theo mẫu."
)
RATE_LIMITED_VI = (
    "Bạn đã đọc thời khóa biểu nhiều lần. Hãy thử lại sau ít phút hoặc nhập từng dòng theo mẫu."
)
LLM_MAX_PER_WINDOW = 5
LLM_WINDOW = timedelta(minutes=10)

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


def privacy_warning() -> str:
    """[config] Cảnh báo quyền riêng tư: nói rõ "gửi cho AI" khi cờ bật.

    Đầu ra: AI_PRIVACY_WARNING_VI khi bật FEATURE_TIMETABLE_PARSE, ngược lại PRIVACY_WARNING_VI.
    """
    return AI_PRIVACY_WARNING_VI if feature_enabled() else PRIVACY_WARNING_VI


def developing_message() -> str | None:
    """[config] Câu "đang phát triển": None khi cờ bật, DEVELOPING_MSG_VI khi tắt."""
    return None if feature_enabled() else DEVELOPING_MSG_VI


def _not_recognised() -> ValidationError:
    return ValidationError(
        NOT_RECOGNISED_VI if feature_enabled() else DEVELOPING_MSG_VI,
        details={"text": "Không nhận diện được dòng nào."},
    )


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


_DELIMITER_TAG = re.compile(r"<(?=\s*/?\s*announcement\b)", re.IGNORECASE)


def wrap_untrusted(text: str) -> str:
    """[pure] Làm sạch và bọc text dán vào trong thẻ <announcement> (profile không được gọi quality).

    Bỏ ký tự điều khiển/ẩn, chuẩn hóa NFC, cắt MAX_TEXT_CHARS; thẻ announcement trong text bị vô hiệu.
    """
    kept = "".join(
        ch
        for ch in text.replace("\r\n", "\n").replace("\r", "\n")
        if ch in "\n\t" or unicodedata.category(ch) not in {"Cc", "Cf", "Co", "Cs"}
    )
    clean = unicodedata.normalize("NFC", kept).strip()[:MAX_TEXT_CHARS]
    return f"<announcement>\n{_DELIMITER_TAG.sub('&lt;', clean)}\n</announcement>"


class _LLMSlot(FrozenModel):
    """One weekly slot as the model returns it (before schedule.validate_slot)."""

    weekday: int
    start_time: str
    end_time: str
    label: str | None = None


class _LLMTimetable(FrozenModel):
    slots: list[_LLMSlot]


def _hhmm(value: str) -> time:
    """Parse "HH:MM" (also "H:MM"); raises ValueError on anything else."""
    hours, minutes = value.strip().split(":")
    return time(int(hours), int(minutes))


def parse_with_llm(text: str, user_id: UUID) -> list[BusySlotCreate]:
    """[service][read] Đọc thời khóa biểu bằng LLM (P1, sau cờ FEATURE_TIMETABLE_PARSE).

    Đầu vào: text đã qua kiểm tra độ dài; user_id (nhật ký LLM giữ user_id cho TIMETABLE).
    Đầu ra: list[BusySlotCreate] kind=weekly, bỏ trùng, tối đa MAX_SLOTS; dòng sai bị bỏ.
    Cam kết: chỉ đoạn text dán vào đi tới LLM (IO-57), bọc bằng wrap_untrusted, không cache;
             mỗi slot phải qua schedule.validate_slot (lỗi → bỏ slot đó).
    Lỗi: LLMUnavailableError / LLMOutputInvalidError từ gateway; ValidationError nếu không còn
         slot hợp lệ nào (caller dùng bản theo quy tắc).
    Tác dụng: một lần gọi LLM; không ghi DB.
    """
    template = load_prompt(LLMPurpose.TIMETABLE, PROMPT_VERSION)
    result = generate_structured(
        purpose=LLMPurpose.TIMETABLE,
        prompt_version=template.version,
        system_instruction=template.system,
        user_content=render_user(template, timetable_text=wrap_untrusted(text)),
        schema=_LLMTimetable,
        cacheable=False,
        user_id=user_id,
    )
    now = timeutil.now()
    slots: list[BusySlotCreate] = []
    for raw in result.value.slots:
        try:
            slot = schedule.validate_slot(
                BusySlotCreate(
                    kind=BusySlotKind.WEEKLY,
                    weekday=raw.weekday,
                    start_time=_hhmm(raw.start_time),
                    end_time=_hhmm(raw.end_time),
                    label=(raw.label or "").strip()[: schedule.MAX_LABEL_LENGTH] or None,
                ),
                now=now,
            )
        except (ValueError, ValidationError, PydanticValidationError):
            continue  # the model made up an unusable slot: drop it, keep the others
        if slot not in slots:
            slots.append(slot)
        if len(slots) >= MAX_SLOTS:
            break
    if not slots:
        raise _not_recognised()
    return slots


def parse_with_fallback(
    text: str, user_id: UUID, *, allow_llm: bool = True
) -> list[BusySlotCreate]:
    """[service][read] LLM khi bật cờ, tự rơi về bộ đọc theo quy tắc khi LLM lỗi/không dùng được.

    Lỗi: ValidationError (text rỗng/quá dài/không nhận diện được dòng nào).
    """
    _check_text(text)
    if allow_llm and feature_enabled():
        try:
            return parse_with_llm(text, user_id)
        except (LLMUnavailableError, LLMOutputInvalidError, ValidationError):
            logger.warning("timetable LLM parse failed; using the rule-based parser")
    return parse_text(text)


def _check_text(text: str) -> None:
    if not text or not text.strip():
        raise ValidationError("Hãy dán thời khóa biểu.", details={"text": "Chưa có nội dung."})
    if len(text) > MAX_TEXT_CHARS:
        raise ValidationError(
            "Nội dung quá dài.", details={"text": f"Tối đa {MAX_TEXT_CHARS} ký tự."}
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
    _check_text(text)
    slots: list[BusySlotCreate] = []
    for raw_line in text.splitlines():
        slot = parse_line(raw_line.strip())
        if slot is not None and slot not in slots:
            slots.append(slot)
        if len(slots) >= MAX_SLOTS:
            break
    if not slots:
        raise _not_recognised()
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
