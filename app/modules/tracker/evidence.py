"""Evidence note/link (file upload is P1).

Owner: M8 | Layer: L5 | Status: implemented (note/link, P0); file upload = fallback stub (P1)
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Evidence is personal data: it is only shown to its owner and never reaches the LLM (IO-57).
"Evidence is a flag, not a status" (spec §6.6.9): saving evidence sets
``participations.has_evidence`` and never changes the participation status.
"""

import os
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.enums import EvidenceKind
from app.core.errors import ValidationError
from app.models.tracker import Evidence, Participation

MAX_NOTE_CHARS = 2000
MAX_URL_CHARS = 2000
UPLOAD_DEVELOPING_VI = (
    "Tính năng tải tệp minh chứng (ảnh/PDF) đang phát triển. "
    "Hiện bạn có thể lưu ghi chú hoặc đường dẫn tới minh chứng."
)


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
    Cam kết: có scheme http(s) và tên miền; ≤ 2000 ký tự.
    Lỗi: ValidationError(details={"text": ...}).
    Tác dụng: không có.

    >>> clean_link("https://drive.google.com/x")
    'https://drive.google.com/x'
    """
    value = (text or "").strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(value) > MAX_URL_CHARS:
        raise ValidationError(
            "Đường dẫn minh chứng chưa hợp lệ.",
            details={"text": "Cần một đường dẫn bắt đầu bằng https://"},
        )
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


def save_file(db: Session, participation: Participation, owner_id: UUID, data: bytes) -> None:
    """[service][write] P1: lưu tệp minh chứng — HIỆN LÀ STUB, luôn báo "đang phát triển".

    Đầu vào: db, participation, owner_id, data (bytes tệp).
    Đầu ra: None.
    Cam kết: chưa lưu gì cho tới khi P1 được làm.
    Lỗi: ValidationError(UPLOAD_DEVELOPING_VI).
    Tác dụng: không có.
    """
    # TODO: Future update - P1 evidence upload (PRO-05, spec §6.6.12), this function: check
    # upload_enabled(); accept JPEG/PNG/WebP/PDF <= EVIDENCE_MAX_BYTES (app/models/tracker.py)
    # checked by content (magic bytes); store under a random name outside the web root; save
    # storage_key/mime_type/size_bytes/sha256 in `evidence`; owner-only download route in web.py.
    del db, participation, owner_id, data
    raise ValidationError(UPLOAD_DEVELOPING_VI, details={"file": "Tính năng đang phát triển."})


def list_evidence(db: Session, owner_id: UUID, participation_id: UUID) -> list[tuple[str, str]]:
    """[service][read] (kind, nội dung) các minh chứng của chính user — chỉ dùng trong tracker.

    Đầu vào: db, owner_id, participation_id.
    Đầu ra: list (kind, text_or_url) theo thời gian tạo; giá trị nội bộ của module.
    Cam kết: chỉ dòng của owner_id.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    rows = db.execute(
        select(Evidence.kind, Evidence.text_or_url)
        .where(Evidence.owner_id == owner_id, Evidence.participation_id == participation_id)
        .order_by(Evidence.created_at)
    ).all()
    return [(k, v or "") for k, v in rows]
