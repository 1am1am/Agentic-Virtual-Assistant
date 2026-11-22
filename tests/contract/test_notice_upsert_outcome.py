"""Contracts 1.3.1: UpsertOutcome.notice_target_ids (several possible targets of a notice).

Owner: M1 | Layer: test
No database or network.
"""

from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.contracts.activity import UpsertOutcome

A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)


def outcome(**overrides: Any) -> UpsertOutcome:
    base: dict[str, Any] = {
        "decision": "same", "activity_id": A, "created": False, "status": "published",
        "candidate_activity_id": None, "similarity": None, "changed_fields": [],
        "conflicts": [], "cancellation_conflict": True, "needs_user_confirmation": True,
    }  # fmt: skip
    base.update(overrides)
    return UpsertOutcome(**base)


def test_default_is_empty_so_existing_callers_keep_working() -> None:
    plain = outcome(cancellation_conflict=False, needs_user_confirmation=False)
    assert plain.notice_target_ids == []


def test_several_targets_are_accepted_best_first() -> None:
    result = outcome(notice_target_ids=[A, B, C])
    assert result.notice_target_ids == [A, B, C]
    assert UpsertOutcome.model_validate(result.model_dump(mode="json")) == result


@pytest.mark.parametrize(
    "overrides",
    [
        {"notice_target_ids": [A]},  # one target needs no list
        {"notice_target_ids": [A, A]},  # repeated
        {"notice_target_ids": [B, A]},  # activity_id must come first
        {"notice_target_ids": [A, B], "cancellation_conflict": False},  # nothing to ask
        {"notice_target_ids": [A, B], "created": True},  # a notice never creates
    ],
)
def test_invalid_target_lists_are_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        outcome(**overrides)
