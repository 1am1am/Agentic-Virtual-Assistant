"""Contracts 1.3.1: notice fields of VerificationPayload and ConfirmationAnswer.

Owner: M1 | Layer: test
Covers the legacy read rule (``cancellation=True`` rows), the payload invariants, the JSON round trip
of ``notice_edit`` (unset vs explicit None, IO-29) and the answer validation. No database or network.
"""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityField, NoticeAction, NoticeKind, TaskStatus
from app.contracts.verification import (
    ConfirmationAnswer,
    VerificationPayload,
    VerificationTaskDTO,
)

A = UUID(int=1)
B = UUID(int=2)
NEW_START = datetime(2026, 11, 28, 1, 0, tzinfo=UTC)


# --- VerificationPayload: reading old data --------------------------------------------------------


def test_row_written_before_1_3_1_reads_unchanged() -> None:
    payload = VerificationPayload.model_validate({"report_field": "start", "suggestions": []})
    assert payload.notice_kind is None
    assert payload.notice_target_ids == []
    assert payload.notice_edit is None
    assert payload.cancellation is False


def test_legacy_cancellation_true_reads_as_unclear() -> None:
    payload = VerificationPayload.model_validate({"cancellation": True})
    assert payload.notice_kind == NoticeKind.UNCLEAR
    assert payload.notice_target_ids == []  # the task's own activity_id is then the only target


def test_constructor_with_only_the_legacy_flag_is_unclear() -> None:
    assert VerificationPayload(cancellation=True).notice_kind == NoticeKind.UNCLEAR


# --- VerificationPayload: invariants ---------------------------------------------------------------


@pytest.mark.parametrize("kind", [NoticeKind.CANCELLED, NoticeKind.POSTPONED, NoticeKind.UNCLEAR])
def test_a_notice_task_sets_the_flag_and_the_kind_together(kind: NoticeKind) -> None:
    payload = VerificationPayload(cancellation=True, notice_kind=kind, notice_target_ids=[A, B])
    assert payload.notice_kind == kind
    with pytest.raises(ValidationError):
        VerificationPayload(cancellation=False, notice_kind=kind)


def test_kind_none_is_not_a_valid_notice_task() -> None:
    with pytest.raises(ValidationError):
        VerificationPayload(cancellation=False, notice_kind=NoticeKind.NONE)


def test_targets_and_edit_need_a_notice_kind() -> None:
    with pytest.raises(ValidationError):
        VerificationPayload(notice_target_ids=[A])
    with pytest.raises(ValidationError):
        VerificationPayload(notice_edit=ActivityEdit(start_at=NEW_START))


def test_targets_must_not_repeat() -> None:
    with pytest.raises(ValidationError):
        VerificationPayload(cancellation=True, notice_kind="postponed", notice_target_ids=[A, A])


# --- notice_edit round trip ------------------------------------------------------------------------


def test_notice_edit_keeps_only_the_fields_that_were_set() -> None:
    edit = ActivityEdit(
        start_at=NEW_START, end_at=None
    )  # end explicitly cleared, the rest untouched
    payload = VerificationPayload(cancellation=True, notice_kind="postponed", notice_edit=edit)
    data = payload.model_dump(mode="json")
    assert set(data["notice_edit"]) == {"start_at", "end_at"}
    assert data["notice_edit"]["end_at"] is None
    back = VerificationPayload.model_validate(json.loads(json.dumps(data)))
    assert back.notice_edit is not None
    assert back.notice_edit.model_fields_set == {"start_at", "end_at"}
    assert back.notice_edit.start_at == NEW_START


def test_postponed_without_a_new_date_has_no_edit() -> None:
    payload = VerificationPayload(cancellation=True, notice_kind="postponed", notice_target_ids=[A])
    data = payload.model_dump(mode="json")
    assert data["notice_edit"] is None
    assert VerificationPayload.model_validate(data) == payload


def test_attribute_access_keeps_the_fields_that_were_set() -> None:
    """Read ``payload.notice_edit`` (not a python-mode dump) to apply it; persist with mode="json"."""
    edit = ActivityEdit(start_at=NEW_START)
    payload = VerificationPayload(cancellation=True, notice_kind="postponed", notice_edit=edit)
    assert payload.notice_edit is not None
    assert payload.notice_edit.model_fields_set == {"start_at"}


def test_task_dto_round_trips_with_a_notice_payload() -> None:
    task = VerificationTaskDTO(
        id=UUID(int=10), type="conflicting_update", user_id=UUID(int=11), activity_id=A,
        candidate_activity_id=None, raw_announcement_id=UUID(int=12),
        payload=VerificationPayload(
            cancellation=True, notice_kind="cancelled", notice_target_ids=[A, B]
        ),
        status=TaskStatus.OPEN, created_at=NEW_START, expires_at=NEW_START,
    )  # fmt: skip
    data = task.model_dump(mode="json")
    assert VerificationTaskDTO.model_validate(data) == task
    assert data["payload"]["notice_target_ids"] == [str(A), str(B)]


# --- ConfirmationAnswer ----------------------------------------------------------------------------


def test_answer_without_notice_fields_is_unchanged() -> None:
    answer = ConfirmationAnswer(duplicate_choice="same", field_choices={ActivityField.START: "new"})
    assert answer.notice_action is None
    assert answer.notice_target_activity_id is None


@pytest.mark.parametrize("action", [NoticeAction.CANCEL, NoticeAction.POSTPONE])
def test_cancel_and_postpone_may_name_a_target(action: NoticeAction) -> None:
    answer = ConfirmationAnswer(notice_action=action, notice_target_activity_id=A)
    assert answer.notice_target_activity_id == A


def test_keep_needs_no_target() -> None:
    assert ConfirmationAnswer(notice_action=NoticeAction.KEEP).notice_target_activity_id is None


@pytest.mark.parametrize("action", [None, NoticeAction.KEEP])
def test_a_target_without_cancel_or_postpone_is_rejected(action: NoticeAction | None) -> None:
    with pytest.raises(ValidationError):
        ConfirmationAnswer(notice_action=action, notice_target_activity_id=A)


def test_answer_stays_not_frozen_and_forbids_extra_fields() -> None:
    answer = ConfirmationAnswer(notice_action="cancel")
    answer.notice_action = NoticeAction.KEEP  # not frozen
    assert answer.notice_action == NoticeAction.KEEP
    extra: dict[str, Any] = {"notice_actoin": "cancel"}
    with pytest.raises(ValidationError):
        ConfirmationAnswer(**extra)
    with pytest.raises(ValidationError):
        ConfirmationAnswer(notice_action="delete")


def test_answer_json_round_trip() -> None:
    answer = ConfirmationAnswer(notice_action="postpone", notice_target_activity_id=B)
    assert ConfirmationAnswer.model_validate_json(answer.model_dump_json()) == answer
