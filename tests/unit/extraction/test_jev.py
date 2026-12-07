"""Exercise Jev extraction through M2 with scripted TypeSafe answers."""

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from app.config import get_settings
from app.contracts.enums import (
    ExtractionStatus,
    FetchStatus,
    InputType,
    LLMPurpose,
    NoticeKind,
    RawStatus,
)
from app.contracts.ingestion import RawAnnouncementDTO
from app.llm import gateway
from app.llm.fake import FakeLLM, FakeRequest
from app.modules.drl import regulation
from app.modules.extraction.dates import LOCAL_TZ
from app.modules.extraction.service import extract

_ROOT = Path(__file__).resolve().parents[3]
_FIXTURE = _ROOT / "tests/fixtures/llm/extraction/t2-7-inputs.json"


@pytest.fixture(autouse=True)
def jev_gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setenv("EXTRACTION_PROVIDER", "jev")
    monkeypatch.setenv("JEV_GEMINI_ASSIST", "false")
    get_settings.cache_clear()
    gateway.install_memory_stores()
    FakeLLM.clear()
    monkeypatch.setattr(regulation, "get_active_regulation", lambda db: None)
    try:
        yield
    finally:
        FakeLLM.clear()
        gateway.reset_gateway()
        get_settings.cache_clear()


def _run(text: str, reference_date: date, *, private_id: UUID | None = None):
    session = Mock()
    raw = RawAnnouncementDTO(
        id=uuid4(),
        input_type=InputType.TEXT,
        submitted_by=private_id,
        url=None,
        raw_text=text,
        content_hash=None,
        reference_date=reference_date,
        fetch_status=FetchStatus.NOT_APPLICABLE,
        status=RawStatus.PROCESSING,
    )
    return extract(session, raw)


def _reply(
    request: FakeRequest,
    *,
    reject_titles_containing: str | None = None,
    non_activity: bool = False,
    main_schedule: bool = False,
    notice: NoticeKind = NoticeKind.NONE,
) -> dict[str, Any]:
    """Script the semantic decisions so these tests exercise transport and assembly."""
    payload = json.loads(request.user_content)
    candidates = payload["state"]["candidates"]
    answers: dict[str, dict[str, Any]] = {}
    for key, question in payload["questions"].items():
        if question["type"] == "noul":
            yes = not non_activity
            if key.removeprefix("title_") in candidates and reject_titles_containing:
                text = candidates[key.removeprefix("title_")]["text"]
                yes = reject_titles_containing not in text
            if key.endswith("_is_recap"):
                yes = False
            answers[key] = {"type": "noul", "noul": float(yes)}
            continue
        labels = list(question["criteria"])
        choice = labels[0]
        if key.endswith("_notice_kind"):
            choice = notice.value
        elif key.endswith("_attendance"):
            choice = "unknown"
        elif key.endswith("_format"):
            choice = "offline"
        elif key.endswith("_schedule") and main_schedule:
            preferred = next(
                (label for label in labels if candidates[label]["role"] == "agenda"), None
            )
            choice = preferred or next(
                (label for label in reversed(labels) if candidates[label]["role"] == "event"),
                choice,
            )
        answers[key] = {
            "type": "choice",
            "choice": choice,
            "confidence": 1.0,
            "probabilities": {label: float(label == choice) for label in labels},
        }
    return {
        "model": payload["model"],
        "answers": answers,
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }


def _register(**decisions: Any) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, lambda request: _reply(request, **decisions))


def test_jev_extracts_g024_with_clocks_attached_to_their_own_activities() -> None:
    item = json.loads((_ROOT / "data/golden/items/G024.json").read_text(encoding="utf-8"))
    _register(reject_titles_containing="NGÀY TRUYỀN THỐNG KHOA SH-CNSH", main_schedule=True)
    result = _run(item["text"], date.fromisoformat(item["reference_date"]))

    assert result.status == ExtractionStatus.OK
    assert result.prompt_version == "extraction/v23"
    assert len(result.activities) == 3
    assert [
        (a.start_at.astimezone(LOCAL_TZ).isoformat(timespec="minutes"), a.start_has_time)
        for a in result.activities
    ] == [
        ("2025-07-05T08:00+07:00", True),
        ("2025-06-21T00:00+07:00", False),
        ("2025-07-05T07:30+07:00", True),
    ]


def test_failed_jev_is_distinct_from_a_non_activity() -> None:
    text = "Hướng dẫn cập nhật số thẻ sinh viên tại phòng đào tạo."
    failed = _run(text, date(2026, 11, 12))
    assert failed.status == ExtractionStatus.FAILED

    _register(non_activity=True)
    result = _run(text, date(2026, 11, 12))
    assert result.status == ExtractionStatus.NOT_ACTIVITY
