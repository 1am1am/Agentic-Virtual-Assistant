"""Evidence note/link and file upload.

Owner: M8 | Layer: L5 | Status: implemented (note/link P0; file upload P1 behind FEATURE_EVIDENCE_UPLOAD)
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Evidence is personal data: it is only shown to its owner and never reaches the LLM (IO-57).
"Evidence is a flag, not a status" (spec §6.6.9): saving evidence sets
``participations.has_evidence`` and never changes the participation status.
New evidence is accepted only for an "attended" participation of an activity that is neither
cancelled nor postponed (Plan 9); evidence saved earlier stays in the database.

Files (spec §6.6.12): JPEG/PNG/WebP/PDF, at most ``EVIDENCE_MAX_BYTES``, type decided by the
content (magic bytes, never by the client's name or header), stored under a random name in
``storage_dir()`` (outside the web root), downloadable only by the owner, never sent to the LLM.
Account deletion would have to delete these files too (the DB rows go with ``ON DELETE CASCADE``).
"""

import hashlib
import os
import re
import secrets
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO
from app.contracts.enums import ActivityStatus, EvidenceKind, ParticipationStatus
from app.core.errors import NotFoundError, ValidationError
from app.models.tracker import EVIDENCE_MAX_BYTES, Evidence, Participation

MAX_NOTE_CHARS = 2000
MAX_URL_CHARS = 2000
NOT_ATTENDED_VI = "Bạn chỉ thêm được minh chứng khi đã đánh dấu “Đã tham gia” hoạt động này."
ACTIVITY_INACTIVE_VI = "Hoạt động đã hủy hoặc tạm hoãn nên chưa thêm được minh chứng."
LINK_HINT_VI = (
    "Dán đường dẫn đầy đủ bắt đầu bằng https:// (hoặc http://), ví dụ "
    "https://drive.google.com/file/d/…/view. Không có dấu cách, tối đa 2000 ký tự. "
    "Nhớ mở quyền xem nếu là link Google Drive/Facebook."
)
UPLOAD_DEVELOPING_VI = (
    "Tính năng tải tệp minh chứng (ảnh/PDF) đang phát triển. "
    "Hiện bạn có thể lưu ghi chú hoặc đường dẫn tới minh chứng."
)
MAX_FILES_PER_PARTICIPATION = 5
EMPTY_FILE_VI = "Tệp trống. Hãy chọn một tệp ảnh hoặc PDF."
TOO_BIG_VI = "Tệp quá lớn (tối đa 5 MB)."
BAD_TYPE_VI = "Chỉ nhận ảnh JPEG, PNG, WebP hoặc PDF."
TOO_MANY_VI = "Mỗi hoạt động chỉ lưu tối đa 5 tệp minh chứng."
_EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
}
_MIME_BY_EXT = {ext: mime for mime, ext in _EXT_BY_MIME.items()}
_STORAGE_KEY = re.compile(r"^[0-9a-f]{32}\.(jpg|png|webp|pdf)$")


class EvidenceItem(NamedTuple):
    """Một minh chứng để hiển thị (chỉ dùng trong tracker)."""

    id: UUID
    kind: str
    value: str
    mime_type: str | None
    size_bytes: int | None


def upload_enabled() -> bool:
    """[config] FEATURE_EVIDENCE_UPLOAD (mặc định false).

    Đầu vào: biến môi trường.
    Đầu ra: bool.
    Cam kết: chỉ đọc cờ.
    Lỗi: không có.
    Tác dụng: không có.
    """
    # TODO: Future update - M1 Settings: read get_settings().feature_evidence_upload instead.
    return os.getenv("FEATURE_EVIDENCE_UPLOAD", "false").strip().lower() in {"1", "true", "yes"}


def ensure_can_add(participation: Participation, activity: ActivityDTO | None) -> None:
    """[pure] Chỉ cho thêm minh chứng khi đã tham gia và hoạt động không hủy/hoãn.

    Đầu vào: participation, activity (của participation; None = không còn đọc được).
    Đầu ra: None.
    Cam kết: không đổi gì.
    Lỗi: ValidationError(NOT_ATTENDED_VI) nếu status != attended;
         ValidationError(ACTIVITY_INACTIVE_VI) nếu activity None, cancelled hoặc tạm hoãn.
    Tác dụng: không có.
    """
    if participation.status != ParticipationStatus.ATTENDED:
        raise ValidationError(NOT_ATTENDED_VI)
    if (
        activity is None
        or activity.status == ActivityStatus.CANCELLED
        or activity.schedule_postponed
    ):
        raise ValidationError(ACTIVITY_INACTIVE_VI)


def clean_note(text: str) -> str:
    """[pure] Kiểm tra ghi chú minh chứng.

    Đầu vào: text.
    Đầu ra: text đã trim.
    Cam kết: 1..2000 ký tự.
    Lỗi: ValidationError(details={"text": ...}).
    Tác dụng: không có.

    >>> clean_note("  Đã nộp ảnh cho lớp trưởng ")
    'Đã nộp ảnh cho lớp trưởng'
    """
    value = (text or "").strip()
    if not value:
        raise ValidationError("Hãy nhập ghi chú minh chứng.", details={"text": "Chưa có nội dung."})
    if len(value) > MAX_NOTE_CHARS:
        raise ValidationError(
            "Ghi chú quá dài.", details={"text": f"Tối đa {MAX_NOTE_CHARS} ký tự."}
        )
    return value


def clean_link(text: str) -> str:
    """[pure] Kiểm tra đường dẫn minh chứng (chỉ http/https).

    Đầu vào: text.
    Đầu ra: URL đã trim.
    Cam kết: scheme http(s), tên miền có dấu chấm, không có khoảng trắng; ≤ 2000 ký tự.
    Lỗi: ValidationError(details={"text": LINK_HINT_VI}).
    Tác dụng: không có.

    >>> clean_link("https://drive.google.com/x")
    'https://drive.google.com/x'
    """
    value = (text or "").strip()
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:  # e.g. an unclosed IPv6 bracket
        parts, host = None, ""
    if (
        parts is None
        or parts.scheme not in ("http", "https")
        or "." not in host
        or any(ch.isspace() for ch in value)
        or len(value) > MAX_URL_CHARS
    ):
        raise ValidationError("Đường dẫn minh chứng chưa hợp lệ.", details={"text": LINK_HINT_VI})
    return value


def save_note_or_link(
    db: Session, participation: Participation, owner_id: UUID, kind: EvidenceKind, text: str
) -> None:
    """[service][write] Lưu một minh chứng dạng ghi chú hoặc đường dẫn.

    Đầu vào: db, participation (đã kiểm tra chủ sở hữu), owner_id, kind (note|link), text.
    Đầu ra: None.
    Cam kết: has_evidence = True; trạng thái participation không đổi.
    Lỗi: ValidationError (kind sai hoặc nội dung không hợp lệ).
    Tác dụng: INSERT evidence, UPDATE participations (flush, không commit).
    """
    if kind == EvidenceKind.NOTE:
        value = clean_note(text)
    elif kind == EvidenceKind.LINK:
        value = clean_link(text)
    else:
        raise ValidationError(
            UPLOAD_DEVELOPING_VI, details={"kind": "Chỉ hỗ trợ ghi chú hoặc đường dẫn."}
        )
    db.add(
        Evidence(
            participation_id=participation.id,
            owner_id=owner_id,
            kind=kind.value,
            text_or_url=value,
        )
    )
    participation.has_evidence = True
    db.flush()


def storage_dir() -> Path:
    """[config] Thư mục lưu tệp minh chứng (EVIDENCE_STORAGE_DIR, mặc định var/evidence).

    Đầu vào: biến môi trường.
    Đầu ra: Path (chưa tạo).
    Cam kết: không nằm trong app/web/static (không phục vụ công khai).
    Lỗi: không có.
    Tác dụng: không có.
    """
    # TODO: Future update - M1 Settings: read get_settings().evidence_storage_dir instead.
    return Path(os.getenv("EVIDENCE_STORAGE_DIR") or "var/evidence")


def sniff_mime(data: bytes) -> str | None:
    """[pure] Nhận loại tệp theo nội dung (magic bytes).

    Đầu vào: data.
    Đầu ra: "image/jpeg" | "image/png" | "image/webp" | "application/pdf" | None.
    Cam kết: không tin tên tệp hay header của client.
    Lỗi: không có.
    Tác dụng: không có.

    >>> sniff_mime(b"%PDF-1.7 rest")
    'application/pdf'
    >>> sniff_mime(b"MZ\\x90")
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def save_file(db: Session, participation: Participation, owner_id: UUID, data: bytes) -> None:
    """[service][write] Lưu một tệp minh chứng (ảnh/PDF).

    Đầu vào: db, participation (đã kiểm tra chủ sở hữu), owner_id, data (bytes tệp).
    Đầu ra: None.
    Cam kết: cờ tắt → không lưu gì; tên ngẫu nhiên; has_evidence = True; trạng thái không đổi;
             lỗi DB → tệp vừa ghi bị xóa; tối đa 5 tệp mỗi participation.
    Lỗi: ValidationError (cờ tắt, tệp trống, quá 5 MB, sai loại, quá 5 tệp).
    Tác dụng: ghi tệp vào storage_dir(), INSERT evidence, UPDATE participations (flush).
    """
    if not upload_enabled():
        raise ValidationError(UPLOAD_DEVELOPING_VI, details={"file": "Tính năng đang phát triển."})
    if participation.user_id != owner_id:
        raise NotFoundError("Không tìm thấy hoạt động đang theo dõi.")
    if not data:
        raise ValidationError(EMPTY_FILE_VI, details={"file": "Tệp trống."})
    if len(data) > EVIDENCE_MAX_BYTES:
        raise ValidationError(TOO_BIG_VI, details={"file": "Tối đa 5 MB."})
    mime = sniff_mime(data)
    if mime is None:
        raise ValidationError(BAD_TYPE_VI, details={"file": "Sai loại tệp."})
    count = db.scalar(
        select(func.count())
        .select_from(Evidence)
        .where(
            Evidence.participation_id == participation.id,
            Evidence.owner_id == owner_id,
            Evidence.kind == EvidenceKind.FILE.value,
        )
    )
    if (count or 0) >= MAX_FILES_PER_PARTICIPATION:
        raise ValidationError(TOO_MANY_VI, details={"file": "Quá số tệp cho phép."})

    key = f"{secrets.token_hex(16)}.{_EXT_BY_MIME[mime]}"
    folder = storage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / key
    temp = folder / f".{key}.tmp"
    try:
        temp.write_bytes(data)
        os.replace(temp, target)
        db.add(
            Evidence(
                participation_id=participation.id,
                owner_id=owner_id,
                kind=EvidenceKind.FILE.value,
                storage_key=key,
                mime_type=mime,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        )
        participation.has_evidence = True
        db.flush()
    except Exception:
        temp.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise


def open_file(db: Session, owner_id: UUID, evidence_id: UUID) -> tuple[Path, str]:
    """[service][read] Đường dẫn tệp minh chứng để tải về — chỉ chủ sở hữu.

    Đầu vào: db, owner_id, evidence_id.
    Đầu ra: (Path của tệp, mime_type).
    Cam kết: chỉ dòng kind=file của owner_id; storage_key phải đúng dạng
             ``<32 hex>.(jpg|png|webp|pdf)`` nên không thể thoát khỏi storage_dir().
    Lỗi: NotFoundError (không phải chủ, không phải tệp, khóa lạ, tệp mất).
    Tác dụng: chỉ đọc.
    """
    row = db.scalar(
        select(Evidence).where(
            Evidence.id == evidence_id,
            Evidence.owner_id == owner_id,
            Evidence.kind == EvidenceKind.FILE.value,
        )
    )
    missing = NotFoundError("Không tìm thấy tệp minh chứng.")
    if row is None or not row.storage_key or not _STORAGE_KEY.fullmatch(row.storage_key):
        raise missing
    path = storage_dir() / row.storage_key
    if not path.is_file():
        raise missing
    return path, _MIME_BY_EXT[row.storage_key.rsplit(".", 1)[1]]


def list_evidence(db: Session, owner_id: UUID, participation_id: UUID) -> list[EvidenceItem]:
    """[service][read] Các minh chứng của chính user — chỉ dùng trong tracker.

    Đầu vào: db, owner_id, participation_id.
    Đầu ra: list EvidenceItem(id, kind, value, mime_type, size_bytes) theo thời gian tạo.
    Cam kết: chỉ dòng của owner_id; tệp không lộ storage_key.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    rows = db.execute(
        select(
            Evidence.id,
            Evidence.kind,
            Evidence.text_or_url,
            Evidence.mime_type,
            Evidence.size_bytes,
        )
        .where(Evidence.owner_id == owner_id, Evidence.participation_id == participation_id)
        .order_by(Evidence.created_at)
    ).all()
    return [EvidenceItem(i, k, v or "", m, n) for i, k, v, m, n in rows]
