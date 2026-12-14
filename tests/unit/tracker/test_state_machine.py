"""Table test of the participation state machine: every (from, to) pair (M08 §9, TRK-01)."""

import itertools

import pytest

from app.contracts.enums import ActivityStatus, ParticipationStatus
from app.core.errors import InvalidTransitionError
from app.modules.tracker import state_machine
from tests.m8_support import make_activity, make_session, vn

PS = ParticipationStatus
ALLOWED = {
    (PS.INTERESTED, PS.PLANNED),
    (PS.INTERESTED, PS.REGISTERED),
    (PS.PLANNED, PS.INTERESTED),
    (PS.PLANNED, PS.MISSED),
    (PS.REGISTERED, PS.INTERESTED),
    (PS.INTERESTED, PS.WITHDRAWN),
    (PS.PLANNED, PS.REGISTERED),
    (PS.PLANNED, PS.WITHDRAWN),
    (PS.PLANNED, PS.ATTENDED),
    (PS.REGISTERED, PS.ATTENDED),
    (PS.REGISTERED, PS.WITHDRAWN),
    (PS.REGISTERED, PS.MISSED),
    (PS.ATTENDED, PS.CONFIRMED),
    (PS.ATTENDED, PS.NOT_AWARDED),
    (PS.ATTENDED, PS.MISSED),
    (PS.WITHDRAWN, PS.PLANNED),
    (PS.MISSED, PS.PLANNED),
    (PS.MISSED, PS.ATTENDED),
}
# Activity in the past relative to NOW_AFTER, in the future relative to NOW_BEFORE.
ACTIVITY = make_activity(
    start_at=vn(2026, 11, 21, 8), start_has_time=True, end_at=vn(2026, 11, 21, 11)
)
NOW_DURING = vn(2026, 11, 21, 9)


@pytest.mark.parametrize(("current", "target"), list(itertools.product(PS, PS)))
def test_every_pair(current: PS, target: PS) -> None:
    if (current, target) in ALLOWED:
        state_machine.check_transition(current, target, ACTIVITY, NOW_DURING)
    else:
        with pytest.raises(InvalidTransitionError):
            state_machine.check_transition(current, target, ACTIVITY, NOW_DURING)


def test_attended_before_start_rejected_after_start_allowed() -> None:
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(
            PS.REGISTERED, PS.ATTENDED, ACTIVITY, vn(2026, 11, 21, 7, 59)
        )
    state_machine.check_transition(PS.REGISTERED, PS.ATTENDED, ACTIVITY, vn(2026, 11, 21, 8))


def test_attended_uses_selected_session_start() -> None:
    s1 = make_session(vn(2026, 11, 25, 8), vn(2026, 11, 25, 11))
    s2 = make_session(vn(2026, 11, 27, 8), vn(2026, 11, 27, 11))
    act = make_activity(sessions=[s1, s2])
    now = vn(2026, 11, 26, 9)
    state_machine.check_transition(PS.PLANNED, PS.ATTENDED, act, now)  # earliest session started
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(PS.PLANNED, PS.ATTENDED, act, now, [s2.id])


def test_replan_only_before_the_end() -> None:
    state_machine.check_transition(PS.WITHDRAWN, PS.PLANNED, ACTIVITY, vn(2026, 11, 21, 10))
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(PS.WITHDRAWN, PS.PLANNED, ACTIVITY, vn(2026, 11, 21, 11))


def test_cancelled_activity_cannot_be_planned() -> None:
    cancelled = ACTIVITY.model_copy(update={"status": ActivityStatus.CANCELLED})
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(PS.INTERESTED, PS.PLANNED, cancelled, vn(2026, 11, 1))
    state_machine.check_transition(PS.PLANNED, PS.WITHDRAWN, cancelled, vn(2026, 11, 1))


def test_allowed_transitions_hide_attended_before_start() -> None:
    before = state_machine.allowed_transitions(PS.PLANNED, ACTIVITY, vn(2026, 11, 20))
    assert before == [PS.INTERESTED, PS.REGISTERED, PS.WITHDRAWN]
    during = state_machine.allowed_transitions(PS.PLANNED, ACTIVITY, NOW_DURING)
    assert during == [PS.INTERESTED, PS.REGISTERED, PS.ATTENDED, PS.MISSED, PS.WITHDRAWN]
    assert state_machine.allowed_transitions(PS.CONFIRMED, ACTIVITY, NOW_DURING) == []


def test_new_actions_follow_schedule_and_selected_session() -> None:
    first = make_session(vn(2026, 11, 21, 8), vn(2026, 11, 21, 10))
    second = make_session(vn(2026, 11, 22, 8), vn(2026, 11, 22, 10))
    act = make_activity(sessions=[first, second])
    with pytest.raises(InvalidTransitionError):
        state_machine.check_transition(PS.PLANNED, PS.MISSED, act, NOW_DURING, [second.id])
    state_machine.check_transition(PS.PLANNED, PS.MISSED, act, NOW_DURING, [first.id])
    assert PS.MISSED not in state_machine.allowed_transitions(
        PS.PLANNED, make_activity(), NOW_DURING
    )
    for change in ({"schedule_postponed": True}, {"status": ActivityStatus.CANCELLED}):
        blocked = ACTIVITY.model_copy(update=change)
        assert PS.MISSED not in state_machine.allowed_transitions(PS.PLANNED, blocked, NOW_DURING)
        assert PS.REGISTERED not in state_machine.allowed_transitions(
            PS.INTERESTED, blocked, NOW_DURING
        )
