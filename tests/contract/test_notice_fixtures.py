"""The shared notice fixtures (contracts 1.3.1) say what the docs say.

Owner: M1 | Layer: test
`test_fixtures.py` already checks that every fixture validates; this file pins the meaning of the
notice cases so M2, M6 and M9 can build their stubs and tests on them.
"""

import json
from pathlib import Path

from app.contracts.activity import UpsertOutcome
from app.contracts.enums import NoticeAction, NoticeKind, PipelineOutcomeKind
from app.contracts.extraction import ExtractionResult, NormalizedActivity
from app.contracts.ingestion import PipelineOutcome
from app.contracts.verification import (
    ConfirmationAnswer,
    VerificationPayload,
    VerificationTaskDTO,
)
from app.core.stubs import load_fixture

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"


def test_normalized_activity_cases_have_the_expected_kinds() -> None:
    kinds = {
        name: load_fixture(NormalizedActivity, name).notice.kind
        for name in (
            "ordinary", "cancelled", "postponed_with_new_date", "postponed_no_new_date",
            "legacy_flag_true", "unclear_without_original",
        )
    }  # fmt: skip
    assert kinds == {
        "ordinary": NoticeKind.NONE,
        "cancelled": NoticeKind.CANCELLED,
        "postponed_with_new_date": NoticeKind.POSTPONED,
        "postponed_no_new_date": NoticeKind.POSTPONED,
        "legacy_flag_true": NoticeKind.UNCLEAR,
        "unclear_without_original": NoticeKind.UNCLEAR,
    }


def test_the_legacy_fixture_really_has_no_notice_key() -> None:
    raw = json.loads(
        (FIXTURES / "NormalizedActivity" / "legacy_flag_true.json").read_text(encoding="utf-8")
    )
    assert "notice" not in raw
    assert raw["is_cancellation_notice"] is True


def test_postponed_with_and_without_a_new_date() -> None:
    with_date = load_fixture(NormalizedActivity, "postponed_with_new_date")
    without = load_fixture(NormalizedActivity, "postponed_no_new_date")
    assert with_date.start_at is not None
    assert with_date.notice.original_start_at is not None
    assert without.start_at is None  # M6 keeps the current schedule
    assert without.notice.original_start_at is not None  # but still finds the target


def test_two_activities_one_link_is_a_batch_of_two() -> None:
    result = load_fixture(ExtractionResult, "two_activities_one_link")
    assert len(result.activities) == 2
    assert len({a.title for a in result.activities}) == 2


def test_payload_cases() -> None:
    assert load_fixture(VerificationPayload, "notice_cancelled").notice_target_ids != []
    edit = load_fixture(VerificationPayload, "notice_postponed_with_edit").notice_edit
    assert edit is not None
    assert edit.model_fields_set == {"start_at", "start_has_time"}
    assert load_fixture(VerificationPayload, "notice_postponed_no_date").notice_edit is None
    legacy = load_fixture(VerificationPayload, "legacy_cancellation_true")
    assert legacy.notice_kind == NoticeKind.UNCLEAR


def test_task_answer_and_outcome_cases() -> None:
    task = load_fixture(VerificationTaskDTO, "notice_conflicting_update")
    assert task.payload.notice_kind == NoticeKind.CANCELLED
    actions = {
        name: load_fixture(ConfirmationAnswer, name).notice_action
        for name in ("notice_cancel", "notice_postpone", "notice_keep")
    }
    assert actions == {
        "notice_cancel": NoticeAction.CANCEL,
        "notice_postpone": NoticeAction.POSTPONE,
        "notice_keep": NoticeAction.KEEP,
    }
    outcome = load_fixture(PipelineOutcome, "notice_target_not_found")
    assert outcome.kind == PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND
    assert outcome.activity_id is None


def test_ambiguous_notice_outcome_lists_its_targets() -> None:
    outcome = load_fixture(UpsertOutcome, "notice_ambiguous_targets")
    assert outcome.notice_target_ids[0] == outcome.activity_id
    assert len(outcome.notice_target_ids) == 2
    assert outcome.cancellation_conflict is True
