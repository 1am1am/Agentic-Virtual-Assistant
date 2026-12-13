"""app/jobs.py: the recipient check handed to the change-email job."""

import uuid

import pytest

from app import jobs
from app.contracts.enums import ParticipationStatus


@pytest.mark.parametrize("tracked", [True, False])
def test_still_planned_asks_the_tracker_for_planned_and_registered(
    monkeypatch: pytest.MonkeyPatch, tracked: bool
) -> None:
    user_id, activity_id = uuid.uuid4(), uuid.uuid4()
    asked: list[tuple] = []

    def list_ids(_db, activity, statuses):
        asked.append((activity, statuses))
        return [user_id] if tracked else []

    monkeypatch.setattr(jobs.tracker_service, "list_tracker_user_ids", list_ids)
    assert jobs._still_planned(None, user_id, activity_id) is tracked
    assert asked == [(activity_id, [ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED])]
