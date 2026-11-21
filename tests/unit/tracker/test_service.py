"""tracker.service on SQLite with the M4/M5/M6 stubs: track, transition, score sync, reminders, authz."""

import pytest

from app.contracts.drl import OfficialPoints
from app.contracts.enums import (
    AttendanceRequirement,
    ConflictStatus,
    EvidenceKind,
    NotificationType,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.tracker import TransitionRequest
from app.core.errors import InvalidTransitionError, NotFoundError, ValidationError
from app.modules.tracker import integrations, service
from tests.m8_support import make_activity, make_session, queued_events, register, vn

PS = ParticipationStatus
NT = NotificationType


def blood_donation():
    return register(
        make_activity(
            title="Ngày hội Hiến máu",
            start_at=vn(2026, 11, 21, 7, 30),
            start_has_time=True,
            end_at=vn(2026, 11, 21, 11),
            registration_deadline=vn(2026, 11, 19, 23, 59),
            roles_offered=[ParticipantRole.VOLUNTEER],
        )
    )


def outbox(user, types=None):
    return [
        n
        for n in integrations.FAKE_OUTBOX
        if n.user_id == user and (types is None or n.type in types)
    ]


def test_track_is_idempotent_and_schedules_deadline(env, db, clock) -> None:
    user = env.user()
    act = blood_donation()
    first = service.track(db, user, act.id)
    again = service.track(db, user, act.id)
    assert first.id == again.id and first.status == PS.INTERESTED
    assert [h.status for h in again.status_history] == [PS.INTERESTED]
    assert [n.type for n in outbox(user)] == [NT.REMINDER_DEADLINE]
    assert integrations.SYNC_CALLS[-1].status == PS.INTERESTED
    assert first.allowed_transitions == [PS.PLANNED, PS.WITHDRAWN]
    assert first.conflict is not None and first.conflict.status == ConflictStatus.NO_CONFLICT
    assert "participation" in [e.reason for e in queued_events(db)]


def test_track_pending_or_cancelled_activity_refused(env, db, clock) -> None:
    user = env.user()
    cancelled = register(make_activity(status="cancelled"))
    with pytest.raises(InvalidTransitionError):
        service.track(db, user, cancelled.id)
    pending_other = register(make_activity(status="pending_confirmation", created_by=env.user()))
    with pytest.raises(NotFoundError):
        service.track(db, user, pending_other.id)


def test_full_lifecycle_with_score_sync_and_reminders(env, db, clock) -> None:
    user = env.user()
    act = blood_donation()
    p = service.track(db, user, act.id)
    p = service.transition(
        db, user, p.id, TransitionRequest(to_status=PS.PLANNED, role=ParticipantRole.VOLUNTEER)
    )
    assert p.status == PS.PLANNED and p.role == ParticipantRole.VOLUNTEER
    assert sorted(n.type for n in outbox(user)) == [
        NT.REMINDER_DEADLINE,
        NT.REMINDER_START,
        NT.REMINDER_START,
    ]
    p = service.transition(db, user, p.id, TransitionRequest(to_status=PS.REGISTERED))
    assert [n.type for n in outbox(user)] == [
        NT.REMINDER_START,
        NT.REMINDER_START,
    ]  # deadline dropped
    with pytest.raises(InvalidTransitionError):  # TRK-01: attended before the start
        service.transition(db, user, p.id, TransitionRequest(to_status=PS.ATTENDED))
    clock.set(vn(2026, 11, 21, 8))
    p = service.transition(db, user, p.id, TransitionRequest(to_status=PS.ATTENDED))
    assert outbox(user) == []  # cancel_pending at attended
    with pytest.raises(ValidationError):  # confirmed needs official points
        service.transition(db, user, p.id, TransitionRequest(to_status=PS.CONFIRMED))
    points = [OfficialPoints(category_code="C3", points=5)]
    p = service.transition(
        db, user, p.id, TransitionRequest(to_status=PS.CONFIRMED, official_points=points)
    )
    assert p.status == PS.CONFIRMED and p.allowed_transitions == [] and p.conflict is None
    assert [h.status for h in p.status_history] == [
        PS.INTERESTED,
        PS.PLANNED,
        PS.REGISTERED,
        PS.ATTENDED,
        PS.CONFIRMED,
    ]
    statuses = [s.status for s in integrations.SYNC_CALLS]
    assert statuses == [PS.INTERESTED, PS.PLANNED, PS.REGISTERED, PS.ATTENDED, PS.CONFIRMED]
    assert integrations.SYNC_CALLS[-1].official_points == points
    assert integrations.SYNC_CALLS[1].role == ParticipantRole.VOLUNTEER


def test_confirmed_from_interested_rejected(env, db, clock) -> None:
    user = env.user()
    p = service.track(db, user, blood_donation().id)
    with pytest.raises(InvalidTransitionError):
        service.transition(
            db,
            user,
            p.id,
            TransitionRequest(
                to_status=PS.CONFIRMED,
                official_points=[OfficialPoints(category_code="C3", points=5)],
            ),
        )


def test_withdraw_cancels_reminders(env, db, clock) -> None:
    user = env.user()
    p = service.track(db, user, blood_donation().id)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.WITHDRAWN))
    assert outbox(user) == []


def test_specific_sessions_must_be_chosen_when_planning(env, db, clock) -> None:
    user = env.user()
    s1 = make_session(vn(2026, 11, 25, 8), vn(2026, 11, 25, 11))
    s2 = make_session(vn(2026, 11, 26, 8), vn(2026, 11, 26, 11))
    act = register(
        make_activity(
            sessions=[s1, s2], attendance_requirement=AttendanceRequirement.SPECIFIC_SESSIONS
        )
    )
    p = service.track(db, user, act.id)
    with pytest.raises(ValidationError):
        service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    p = service.transition(
        db, user, p.id, TransitionRequest(to_status=PS.PLANNED, selected_session_ids=[s2.id])
    )
    assert p.selected_session_ids == [s2.id]
    assert {n.payload.session_id for n in outbox(user, [NT.REMINDER_START])} == {s2.id}
    # changing the selection on the same status reschedules without a history entry
    p = service.transition(
        db, user, p.id, TransitionRequest(to_status=PS.PLANNED, selected_session_ids=[s1.id])
    )
    assert {n.payload.session_id for n in outbox(user, [NT.REMINDER_START])} == {s1.id}
    assert [h.status for h in p.status_history] == [PS.INTERESTED, PS.PLANNED]
    with pytest.raises(ValidationError):
        service.transition(
            db, user, p.id, TransitionRequest(to_status=PS.PLANNED, selected_session_ids=[act.id])
        )


def test_other_users_participation_is_not_found(env, db, clock) -> None:
    alice, bob = env.user(), env.user()
    p = service.track(db, alice, blood_donation().id)
    with pytest.raises(NotFoundError):
        service.get_participation(db, bob, p.id)
    with pytest.raises(NotFoundError):
        service.transition(db, bob, p.id, TransitionRequest(to_status=PS.PLANNED))
    with pytest.raises(NotFoundError):
        service.add_evidence_note(db, bob, p.id, EvidenceKind.NOTE, "x")
    assert service.list_participations(db, bob) == []
    assert service.get_participation_for_activity(db, bob, p.activity.id) is None


def test_planned_activity_becomes_busy_for_other_activities(env, db, clock) -> None:
    user = env.user()
    first = blood_donation()
    clash = register(
        make_activity(
            title="Seminar",
            start_at=vn(2026, 11, 21, 9),
            start_has_time=True,
            end_at=vn(2026, 11, 21, 10),
        )
    )
    p = service.track(db, user, first.id)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    q = service.track(db, user, clash.id)
    assert q.conflict is not None and q.conflict.status == ConflictStatus.CONFLICT
    assert "Hoạt động khác: Ngày hội Hiến máu" in q.conflict.message_vi


def test_evidence_note_and_link(env, db, clock) -> None:
    user = env.user()
    p = service.track(db, user, blood_donation().id)
    service.add_evidence_note(db, user, p.id, EvidenceKind.NOTE, "Đã nộp ảnh")
    service.add_evidence_note(db, user, p.id, EvidenceKind.LINK, "https://drive.example.com/x")
    with pytest.raises(ValidationError):
        service.add_evidence_note(db, user, p.id, EvidenceKind.LINK, "javascript:alert(1)")
    with pytest.raises(ValidationError):
        service.add_evidence_note(db, user, p.id, EvidenceKind.FILE, "x")
    refreshed = service.get_participation(db, user, p.id)
    assert refreshed.has_evidence and refreshed.status == PS.INTERESTED


def test_list_tracker_user_ids_filters_by_status(env, db, clock) -> None:
    a, b = env.user(), env.user()
    act = blood_donation()
    pa = service.track(db, a, act.id)
    service.transition(db, a, pa.id, TransitionRequest(to_status=PS.PLANNED))
    service.track(db, b, act.id)
    assert service.list_tracker_user_ids(db, act.id, [PS.PLANNED, PS.REGISTERED]) == [a]
    assert service.list_tracker_user_ids(db, act.id, []) == []
