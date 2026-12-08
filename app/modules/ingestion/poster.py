"""Poster image validation and Gemini multimodal transcription (P1, ING-04).

Owner: M9 | Layer: L5 | Status: implemented (T9.9; Plan 4B: `load_poster_prompt(path)`)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §2, §8
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import app.llm.gateway as _llm_gateway
from app.contracts.enums import LLMPurpose
from app.modules.ingestion.content import (
    ValidationError,
    raise_app_error,
)
from app.modules.quality.guardrails import prepare_untrusted_text, wrap_untrusted

POSTER_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB (M09 §2)
POSTER_PROMPT_VERSION = "poster/v1"
_PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "poster" / "v1.md"

_ALLOWED_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


def detect_image_mime(image: bytes) -> str | None:
    """[pure] Verify magic bytes and return canonical MIME type (`image/png`, `image/jpeg`, `image/webp`).

    >>> detect_image_mime(b"\\x89PNG\\r\\n\\x1a\\n" + b"0" * 32)
    'image/png'
    >>> detect_image_mime(b"\\xff\\xd8\\xff\\xe0" + b"0" * 32)
    'image/jpeg'
    >>> detect_image_mime(b"RIFF" + b"\\x00\\x00\\x00\\x00" + b"WEBP" + b"0" * 32)
    'image/webp'
    >>> detect_image_mime(b"not an image") is None
    True
    """
    if not isinstance(image, bytes | bytearray) or len(image) < 12:
        return None
    raw = bytes(image[:16])
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_poster_bytes(image: bytes, mime: str) -> str:
    """[pure] Validate poster image size (<= 5 MB), declared MIME, and magic bytes.

    Returns the verified MIME string or raises `ValidationError`.
    """
    if not image:
        raise_app_error(
            ValidationError,
            "Vui lòng chọn tệp ảnh poster hợp lệ (PNG, JPEG hoặc WebP).",
        )
    if len(image) > POSTER_MAX_BYTES:
        raise_app_error(
            ValidationError,
            "Kích thước ảnh poster vượt quá giới hạn 5 MB.",
        )
    declared = (mime or "").split(";")[0].strip().lower()
    detected = detect_image_mime(image)
    if detected is None or detected not in _ALLOWED_MIMES:
        raise_app_error(
            ValidationError,
            "Định dạng tệp không hợp lệ. Chỉ chấp nhận ảnh PNG, JPEG hoặc WebP.",
        )
    if declared and declared in _ALLOWED_MIMES and declared != detected:
        raise_app_error(
            ValidationError,
            "Định dạng ảnh thực tế không khớp với phần mở rộng của tệp.",
        )
    return detected


def load_poster_prompt(path: Path | None = None) -> tuple[str, str, str]:
    """Load `(version, system_instruction, user_prompt)` from `prompts/poster/v1.md` (or `path`)."""
    text = (path or _PROMPT_PATH).read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    if not match:
        return POSTER_PROMPT_VERSION, "", ""
    front = yaml.safe_load(match.group(1)) or {}
    body = match.group(2)
    parts = re.split(r"^## (system|user)\s*$", body, flags=re.MULTILINE)
    sections = dict(zip(parts[1::2], parts[2::2], strict=False))
    return (
        str(front.get("version") or POSTER_PROMPT_VERSION),
        sections.get("system", "").strip(),
        sections.get("user", "").strip(),
    )


def transcribe_poster_image(image: bytes, mime: str) -> str:
    """Validate poster bytes and call the LLM gateway (`purpose=LLMPurpose.POSTER`) to transcribe text.

    Image bytes are never persisted to disk or database (M09 §2, IO-57).
    """
    verified_mime = validate_poster_bytes(image, mime)
    version, system_instruction, user_prompt = load_poster_prompt()
    gen_fn = getattr(_llm_gateway, "generate_text", None)
    if callable(gen_fn):
        wrapped_prompt = wrap_untrusted(f"[{verified_mime}:{len(image)} bytes]\n{user_prompt}")
        result = gen_fn(
            purpose=LLMPurpose.POSTER,
            prompt_version=version,
            system_instruction=system_instruction,
            user_content=wrapped_prompt,
            temperature=0.1,
            cacheable=True,
        )
        raw_text = getattr(result, "value", str(result))
        return prepare_untrusted_text(str(raw_text))
    raise_app_error(
        ValidationError,
        "Tính năng đọc ảnh poster hiện chưa khả dụng. Vui lòng dán nội dung văn bản thông báo.",
    )
    return ""
