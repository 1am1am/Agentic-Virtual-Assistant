"""Pure reminder planning with a frozen clock (TRK-03 scheduling)."""

from datetime import timedelta

from app.contracts.enums import NotificationType, ParticipationStatus
from app.modules.tracker import reminders
from tests.m8_support import make_activity, make_session, vn

PS = ParticipationStatus
NT = NotificationType
NOW = vn(2026, 11, 18, 9)


def _types(items: list[reminders.PlannedReminder]) -> list[tuple[NotificationType, object]]:
    return [(r.type, r.due_at) for r in items]


def test_config_file_is_read() -> None:
    assert reminders.CONFIG.deadline_before_hours == (24,)
    assert reminders.CONFIG.start_before_hours == (24, 2)
    assert reminders.CONFIG.time_unknown_after_days == 3


def test_interested_gets_only_deadline_reminder() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 7, 30),
        start_has_time=True,
        registration_deadline=vn(2026, 11, 19, 23, 59),
    )
    out = reminders.plan_reminders(act, PS.INTERESTED, None, None, NOW)
    assert _types(out) == [(NT.REMINDER_DEADLINE, vn(2026, 11, 18, 23, 59))]
    assert out[0].payload.link == f"/activities/{act.id}"
    assert out[0].payload.activity_end_at is not None


def test_planned_gets_deadline_and_both_start_reminders() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 7, 30),
        start_has_time=True,
        end_at=vn(2026, 11, 21, 11),
        registration_deadline=vn(2026, 11, 19, 23, 59),
    )
    out = reminders.plan_reminders(act, PS.PLANNED, None, NOW, NOW)
    assert _types(out) == [
        (NT.REMINDER_DEADLINE, vn(2026, 11, 18, 23, 59)),
        (NT.REMINDER_START, vn(2026, 11, 20, 7, 30)),
        (NT.REMINDER_START, vn(2026, 11, 21, 5, 30)),
    ]
    assert all(r.payload.session_id is None for r in out)


def test_registered_has_no_deadline_reminder_and_uses_selected_sessions() -> None:
    s1 = make_session(vn(2026, 11, 25, 8), vn(2026, 11, 25, 11), label="Ngày 1")
    s2 = make_session(vn(2026, 11, 26, 8), vn(2026, 11, 26, 11), label="Ngày 2")
    act = make_activity(sessions=[s1, s2], registration_deadline=vn(2026, 11, 24))
    out = reminders.plan_reminders(act, PS.REGISTERED, [s2.id], NOW, NOW)
    assert {r.type for r in out} == {NT.REMINDER_START}
    assert {r.payload.session_id for r in out} == {s2.id}
    assert "Ngày 2" in out[0].message_vi


def test_only_future_due_at() -> None:
    act = make_activity(start_at=vn(2026, 11, 18, 10), start_has_time=True)
    out = reminders.plan_reminders(act, PS.PLANNED, None, NOW, NOW)
    assert _types(out) == []  # -24 h and -2 h are both in the past at 09:00
    assert _types(reminders.plan_reminders(act, PS.PLANNED, None, NOW, NOW, include_due=True)) == [
        (NT.REMINDER_START, vn(2026, 11, 17, 10)),
        (NT.REMINDER_START, vn(2026, 11, 18, 8)),
    ]
    act2 = make_activity(start_at=vn(2026, 11, 18, 12), start_has_time=True)
    assert _types(reminders.plan_reminders(act2, PS.PLANNED, None, NOW, NOW)) == [
        (NT.REMINDER_START, vn(2026, 11, 18, 10))
    ]


def test_time_unknown_note_three_days_after_planning() -> None:
    act = make_activity(start_at=vn(2026, 11, 25), start_has_time=False)
    out = reminders.plan_reminders(act, PS.PLANNED, None, NOW, NOW)
    assert _types(out) == [(NT.TIME_UNKNOWN, NOW + timedelta(days=3))]
    assert reminders.plan_reminders(act, PS.REGISTERED, None, NOW, NOW) == []


def test_withdrawn_or_attended_get_nothing() -> None:
    act = make_activity(
        start_at=vn(2026, 11, 21, 8), start_has_time=True, registration_deadline=vn(2026, 11, 20)
    )
    for status in (PS.WITHDRAWN, PS.MISSED, PS.ATTENDED, PS.CONFIRMED, PS.NOT_AWARDED):
        assert reminders.plan_reminders(act, status, None, NOW, NOW) == []
