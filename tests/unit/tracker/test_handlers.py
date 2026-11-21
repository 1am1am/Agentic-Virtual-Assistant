"""Handlers: recipients only planned/registered (TRK-04), cancellation, merge moves participations."""

import uuid

from sqlalchemy import select

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, NotificationType, ParticipationStatus
from app.contracts.events import ActivityCancelled, ActivityChanged, ActivityMerged
from app.contracts.tracker import TransitionRequest
from app.core import events
from app.models.tracker import Participation
from app.modules.tracker import handlers, integrations, service
from tests.m8_support import make_activity, register, vn

PS = ParticipationStatus
NT = NotificationType


def _activity(title: str = "Ngày hội"):
    return register(
        make_activity(
            title=title,
            start_at=vn(2026, 11, 28, 8),
            start_has_time=True,
            end_at=vn(2026, 11, 28, 11),
        )
    )


def _at(db, user, act, status: PS):
    p = service.track(db, user, act.id)
    if status in (PS.PLANNED, PS.REGISTERED, PS.WITHDRAWN):
        p = service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    if status in (PS.REGISTERED, PS.WITHDRAWN):
        target = PS.REGISTERED if status == PS.REGISTERED else PS.WITHDRAWN
        p = service.transition(db, user, p.id, TransitionRequest(to_status=target))
    return p


def _changed(act, actor=None, significant=True) -> ActivityChanged:
    return ActivityChanged(
        activity_id=act.id,
        revision_id=uuid.uuid4(),
        changed_fields=[ActivityField.LOCATION],
        changes=[FieldChange(field=ActivityField.LOCATION, old="Hội trường I", new="E.301")],
        significant=significant,
        drl_relevant=False,
        summary_vi="Địa điểm: Hội trường I → E.301",
        actor_user_id=actor,
    )


def test_changed_notifies_only_planned_registered_except_actor(env, db, clock) -> None:
    act = _activity()
    planned, registered, interested, withdrawn, actor = (env.user() for _ in range(5))
    _at(db, planned, act, PS.PLANNED)
    _at(db, registered, act, PS.REGISTERED)
    _at(db, interested, act, PS.INTERESTED)
    _at(db, withdrawn, act, PS.WITHDRAWN)
    _at(db, actor, act, PS.PLANNED)
    event = _changed(act, actor=actor)
    assert handlers.handle_activity_changed(db, event) == 2
    notified = {n.user_id for n in integrations.FAKE_OUTBOX if n.type == NT.ACTIVITY_CHANGED}
    assert notified == {planned, registered}
    note = next(n for n in integrations.FAKE_OUTBOX if n.type == NT.ACTIVITY_CHANGED)
    assert "Google Calendar" in note.message_vi and note.payload.changes[0].new == "E.301"
    assert note.payload.revision_id == event.revision_id
    # idempotent: the same revision delivered twice creates no duplicate (dedupe key)
    handlers.handle_activity_changed(db, event)
    assert len([n for n in integrations.FAKE_OUTBOX if n.type == NT.ACTIVITY_CHANGED]) == 2


def test_insignificant_change_does_nothing(env, db, clock) -> None:
    act = _activity()
    _at(db, env.user(), act, PS.PLANNED)
    assert handlers.handle_activity_changed(db, _changed(act, significant=False)) == 0


def test_cancelled_notifies_and_cancels_reminders_without_changing_status(env, db, clock) -> None:
    act = _activity()
    user = env.user()
    p = _at(db, user, act, PS.PLANNED)
    assert any(n.type == NT.REMINDER_START for n in integrations.FAKE_OUTBOX)
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    types = [n.type for n in integrations.FAKE_OUTBOX if n.user_id == user]
    assert types == [NT.ACTIVITY_CHANGED]
    assert service.get_participation(db, user, p.id).status == PS.PLANNED


def test_merge_moves_and_keeps_more_advanced_status(env, db, clock) -> None:
    old, new = _activity("Bản cũ"), _activity("Bản mới")
    mover, both = env.user(), env.user()
    _at(db, mover, old, PS.PLANNED)
    _at(db, both, old, PS.REGISTERED)
    _at(db, both, new, PS.INTERESTED)
    moved = handlers.handle_activity_merged(
        db, ActivityMerged(from_activity_id=old.id, into_activity_id=new.id, actor_user_id=mover)
    )
    assert moved == 2
    rows = db.scalars(select(Participation)).all()
    assert {r.activity_id for r in rows} == {new.id}
    assert {(r.user_id, r.status) for r in rows} == {(mover, "planned"), (both, "registered")}
    # second delivery: nothing left on the old activity
    assert (
        handlers.handle_activity_merged(
            db,
            ActivityMerged(from_activity_id=old.id, into_activity_id=new.id, actor_user_id=mover),
        )
        == 0
    )


def test_subscriber_never_raises_and_commits(env, clock, monkeypatch) -> None:
    monkeypatch.setattr(handlers, "session_factory", env.factory)
    act = _activity()
    user = env.user()
    with env.session() as s:
        _at(s, user, act, PS.PLANNED)
        s.commit()
    handlers.on_activity_changed(_changed(act))  # real path: own session + commit
    assert any(n.type == NT.ACTIVITY_CHANGED for n in integrations.FAKE_OUTBOX)
    handlers.on_activity_merged(  # broken input -> logged, not raised
        ActivityMerged(from_activity_id=act.id, into_activity_id=uuid.uuid4(), actor_user_id=user)
    )


def test_register_is_idempotent() -> None:
    events.clear_subscribers()
    handlers.register()
    handlers.register()
    assert sum(len(h) for h in events._subscribers.values()) == 3
    events.clear_subscribers()
