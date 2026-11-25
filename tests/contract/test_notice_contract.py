"""Contracts 1.3.1: cancel/postpone notice (LLMNotice, ActivityNotice, NormalizedActivity.notice).

Owner: M1 | Layer: test
Covers the shared sample cases (ordinary, cancelled, postponed with and without a new date,
legacy flag, two activities in one batch), the legacy read rule, the flag/kind invariant, the
Gemini schema and the JSON round trip. No database, network or secrets.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from app.contracts.enums import NoticeKind, PipelineOutcomeKind
from app.contracts.extraction import (
    ActivityNotice,
    ExtractionOutputLLM,
    LLMActivity,
    LLMNotice,
    NormalizedActivity,
)
from app.contracts.ingestion import PipelineOutcome
from app.llm.schema import to_gemini_schema

OLD_START = datetime(2026, 11, 21, 1, 0, tzinfo=UTC)  # 08:00 Asia/Ho_Chi_Minh
NEW_START = datetime(2026, 11, 28, 1, 0, tzinfo=UTC)


def normalized(**overrides: Any) -> dict[str, Any]:
    """A complete NormalizedActivity dict (no ``notice`` key = pre-1.3.1 shape)."""
    base: dict[str, Any] = {
        "title": "Hội thảo AI", "summary": None, "organizer": None, "format": None,
        "location_text": None, "campus_code": None, "online_platform": None,
        "start_at": NEW_START, "start_has_time": True, "end_at": None, "sessions": [],
        "attendance_requirement": "unknown", "registration_url": None,
        "registration_deadline": None, "eligibility": {}, "roles_offered": [],
        "required_evidence": None, "tags": [], "explicit_drl": [], "is_past_event": False,
        "is_cancellation_notice": False, "year_inferred": False, "confidence_level": "high",
        "missing_fields": [], "warnings": [], "uncertain_fields": [],
        "needs_user_confirmation": False, "field_evidence": {},
    }  # fmt: skip
    base.update(overrides)
    return base


def llm_activity(**overrides: Any) -> dict[str, Any]:
    """A complete LLMActivity dict WITHOUT ``notice`` (an extraction/v3-style output)."""
    base: dict[str, Any] = {
        "title": "Hội thảo AI", "summary": None, "organizer": None, "format": None,
        "location_text": None, "campus_hint": None, "online_platform": None,
        "overall_start": None, "overall_end": None, "sessions": [],
        "attendance_requirement": "unknown", "registration_url": None,
        "registration_deadline": None,
        "eligibility": {"open_to_all_students": None, "faculties": [], "cohorts": [],
                        "other_conditions": None},
        "roles_offered": [], "required_evidence": None, "explicit_drl": [],
        "activity_tags": [], "is_past_event": False, "is_cancellation_notice": False,
        "ambiguities": [],
        "field_evidence": {"title": None, "overall_start": None, "location_text": None},
    }  # fmt: skip
    base.update(overrides)
    return base


# --- The shared sample cases ---------------------------------------------------------------------

CASES: dict[str, dict[str, Any]] = {
    "ordinary": normalized(),
    "cancelled": normalized(
        is_cancellation_notice=True,
        notice={"kind": "cancelled", "original_start_at": OLD_START,
                "original_start_has_time": True, "evidence": "hội thảo ngày 21/11 bị hủy"},
    ),
    "postponed_with_new_date": normalized(
        is_cancellation_notice=True,
        notice={"kind": "postponed", "original_start_at": OLD_START,
                "original_start_has_time": True, "evidence": "dời sang 28/11"},
    ),
    "postponed_no_new_date": normalized(
        start_at=None, start_has_time=False, is_cancellation_notice=True,
        notice={"kind": "postponed", "original_start_at": OLD_START,
                "original_start_has_time": True, "evidence": "tạm hoãn, chưa có lịch mới"},
    ),
    "legacy_flag_true": normalized(is_cancellation_notice=True),  # no notice key at all
    "unclear_without_original": normalized(
        is_cancellation_notice=True, notice={"kind": "unclear", "evidence": "có thay đổi"}
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_case_validates_and_round_trips(name: str) -> None:
    activity = NormalizedActivity.model_validate(CASES[name])
    data = activity.model_dump(mode="json")
    json.dumps(data)
    assert NormalizedActivity.model_validate(data) == activity


@pytest.mark.parametrize("name", sorted(CASES))
def test_strict_revalidation_of_a_dumped_activity_keeps_the_notice(name: str) -> None:
    """M6 re-validates a detached dump with strict=True (catalog upsert); the notice must survive."""
    activity = NormalizedActivity.model_validate(CASES[name])
    again = NormalizedActivity.model_validate(activity.model_dump(), strict=True)
    assert again == activity


def test_batch_of_two_activities_keeps_notices_independent() -> None:
    seminar = NormalizedActivity.model_validate(CASES["ordinary"])
    contest = NormalizedActivity.model_validate(CASES["cancelled"])
    assert [a.notice.kind for a in (seminar, contest)] == [NoticeKind.NONE, NoticeKind.CANCELLED]


# --- Legacy read rule ---------------------------------------------------------------------------


def test_missing_notice_with_false_flag_reads_as_none() -> None:
    activity = NormalizedActivity.model_validate(normalized())
    assert activity.notice == ActivityNotice()
    assert activity.is_cancellation_notice is False


def test_missing_notice_with_true_flag_reads_as_unclear() -> None:
    activity = NormalizedActivity.model_validate(CASES["legacy_flag_true"])
    assert activity.notice.kind == NoticeKind.UNCLEAR
    assert activity.notice.original_start_at is None


def test_constructor_kwargs_without_notice_use_the_legacy_rule() -> None:
    activity = NormalizedActivity(**normalized(is_cancellation_notice=True))
    assert activity.notice.kind == NoticeKind.UNCLEAR


# --- Invariants ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"is_cancellation_notice": False, "notice": {"kind": "cancelled"}},
        {"is_cancellation_notice": True, "notice": {"kind": "none"}},
        {"is_cancellation_notice": False, "notice": {"kind": "postponed"}},
    ],
)
def test_flag_and_kind_must_agree_when_notice_is_present(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NormalizedActivity.model_validate(normalized(**overrides))


def test_kind_none_carries_no_original_schedule_or_evidence() -> None:
    with pytest.raises(ValidationError):
        ActivityNotice(kind=NoticeKind.NONE, original_start_at=OLD_START)
    with pytest.raises(ValidationError):
        ActivityNotice(kind=NoticeKind.NONE, evidence="x")


def test_original_start_has_time_needs_original_start() -> None:
    with pytest.raises(ValidationError):
        ActivityNotice(kind=NoticeKind.CANCELLED, original_start_has_time=True)


def test_notice_is_frozen_and_forbids_extra_fields() -> None:
    notice = ActivityNotice(kind=NoticeKind.CANCELLED)
    with pytest.raises(ValidationError):
        notice.kind = NoticeKind.NONE
    with pytest.raises(ValidationError):
        ActivityNotice(kind="cancelled", unknown=1)
    with pytest.raises(ValidationError):
        ActivityNotice(kind="deleted")


# --- LLM schema ---------------------------------------------------------------------------------


def test_llm_output_without_notice_key_defaults_to_none() -> None:
    output = ExtractionOutputLLM.model_validate(
        {"is_activity": True, "detection_reason": "x", "activities": [llm_activity()]}
    )
    assert output.activities[0].notice == LLMNotice(
        kind=NoticeKind.NONE, original_start=None, original_end=None, evidence=None
    )


def test_llm_output_with_notice_parses() -> None:
    notice = {"kind": "postponed", "original_start": "XXXX-11-21T08:00",
              "original_end": None, "evidence": "dời sang 28/11"}  # fmt: skip
    activity = LLMActivity.model_validate(llm_activity(notice=notice, is_cancellation_notice=True))
    assert activity.notice.kind == NoticeKind.POSTPONED
    assert activity.notice.original_start == "XXXX-11-21T08:00"


def test_gemini_schema_still_requires_notice_and_has_no_default() -> None:
    schema = to_gemini_schema(ExtractionOutputLLM)
    items = schema["properties"]["activities"]["items"]
    assert "notice" in items["required"]
    notice = items["properties"]["notice"]
    assert "default" not in notice
    assert sorted(notice["required"]) == sorted(notice["properties"])
    assert set(notice["properties"]["kind"]["enum"]) == {k.value for k in NoticeKind}


# --- Pipeline outcome ---------------------------------------------------------------------------


def test_notice_target_not_found_outcome_has_no_activity() -> None:
    outcome = PipelineOutcome(
        kind=PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND,
        message_vi="Không tìm thấy hoạt động được nhắc tới.",
    )
    assert outcome.activity_id is None
    assert PipelineOutcome.model_validate(outcome.model_dump(mode="json")) == outcome
