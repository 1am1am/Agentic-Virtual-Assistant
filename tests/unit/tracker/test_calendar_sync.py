"""Plan 6 F4: participation changes and organizer changes drive the calendar sync queue."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import Column, MetaData, Table, Uuid, select

from app.config import get_settings
from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, ActivityStatus, NotificationType, ParticipationStatus
from app.contracts.events import ActivityCancelled, ActivityChanged, ActivityMerged
from app.contracts.tracker import TransitionRequest
from app.models.calendar import CalendarBusyInterval, CalendarConnection, CalendarEventLink
from app.modules.calendar import event_sync, google_client
from app.modules.calendar import service as calendar_service
from app.modules.tracker import handlers, integrations, reminders, service
from tests import m8_fakes as fakes
from tests.m8_support import make_activity, make_session, register, vn

PS = ParticipationStatus
NT = NotificationType
APP_CAL = "cq-test@group.calendar.google.com"


@pytest.fixture
def fake(env, monkeypatch) -> Iterator[google_client.FakeGoogleClient]:
    """Real M7 calendar service + Fake Google on top of the tracker unit environment."""
    monkeypatch.setenv("CALENDAR_TOKEN_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "fake")
    get_settings.cache_clear()
    md = MetaData()
    Table("users", md, Column("id", Uuid(), primary_key=True))
    Table("activities", md, Column("id", Uuid(), primary_key=True))
    for model in (CalendarConnection, CalendarBusyInterval, CalendarEventLink):
        copy = model.__table__.to_metadata(md)
        for column in copy.columns:
            default = column.server_default
            if default is not None and "::" in str(getattr(default, "arg", "")):
                column.server_default = None
    md.create_all(env.engine)
    monkeypatch.setattr(integrations, "calendar_service", calendar_service)
    monkeypatch.setattr(event_sync, "get_session_factory", lambda: env.factory)
    client = google_client.FakeGoogleClient()
    google_client.set_client(client)
    try:
        yield client
    finally:
        google_client.set_client(None)
        get_settings.cache_clear()


def _enable(env, db, user) -> str:
    """Connect + enable sync directly in the DB (no OAuth), with a calendar on the Fake."""
    cal_id = f"cq-{user}"
    client = google_client.get_client()
    client.calendars[cal_id] = {"summary": "CampusQuest"}
    _, state, verifier = calendar_service.start_oauth(user)
    calendar_service.finish_oauth(db, user, "fake-code", state, state, verifier)
    row = db.get(CalendarConnection, user)
    row.event_sync_enabled = True
    row.app_calendar_id = cal_id
    row.scopes = [*row.scopes, "https://www.googleapis.com/auth/calendar.app.created"]
    db.commit()
    return cal_id


def _activity(title: str = "Ngày hội", **over):
    data = {
        "title": title,
        "start_at": vn(2026, 11, 28, 8),
        "start_has_time": True,
        "end_at": vn(2026, 11, 28, 11),
    }
    data.update(over)
    return register(make_activity(**data))


def _to(db, user, act, *statuses: PS, session_ids=None):
    p = service.track(db, user, act.id)
    for status in statuses:
        req = {"to_status": status}
        if session_ids is not None:
            req["selected_session_ids"] = session_ids
        p = service.transition(db, user, p.id, TransitionRequest.model_validate(req))
    return p


def _links(db, user) -> dict[str, CalendarEventLink]:
    db.expire_all()
    rows = db.scalars(select(CalendarEventLink).where(CalendarEventLink.user_id == user))
    return {f"{r.activity_id}:{r.session_key}": r for r in rows}


def _push(db, clock) -> int:
    db.commit()
    return event_sync.push_pending(clock.at)


def _changed(act, fields, *, significant, actor=None) -> ActivityChanged:
    return ActivityChanged(
        activity_id=act.id,
        revision_id=uuid.uuid4(),
        changed_fields=fields,
        changes=[FieldChange(field=f, old="a", new="b") for f in fields],
        significant=significant,
        drl_relevant=False,
        summary_vi="Đã đổi",
        actor_user_id=actor,
    )


def test_status_flow_interested_planned_registered(env, db, clock, fake) -> None:
    user = env.user()
    _enable(env, db, user)
    act = _activity()
    _to(db, user, act)
    assert _links(db, user) == {}
    p = _to(db, user, act, PS.PLANNED)
    [link] = _links(db, user).values()
    assert link.state == event_sync.STATE_PENDING_UPSERT
    first_hash = link.content_hash
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.REGISTERED))
    [link] = _links(db, user).values()
    assert link.content_hash == first_hash


def test_withdraw_cancels_and_replan_restores(env, db, clock, fake) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity()
    p = _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    [link] = _links(db, user).values()
    key = (cal_id, link.google_event_id)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.WITHDRAWN))
    assert next(iter(_links(db, user).values())).state == event_sync.STATE_PENDING_DELETE
    _push(db, clock)
    assert fake.events[key]["status"] == "cancelled"
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.PLANNED))
    _push(db, clock)
    assert fake.events[key]["status"] == "confirmed"


def test_missed_and_attended_keep_the_synced_event(env, db, clock, fake) -> None:
    user = env.user()
    _enable(env, db, user)
    act = _activity(start_at=vn(2026, 11, 18, 10), end_at=vn(2026, 11, 18, 12))
    p = _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    clock.set(vn(2026, 11, 19, 9))
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.ATTENDED))
    [link] = _links(db, user).values()
    assert link.state == event_sync.STATE_SYNCED


def test_changing_the_chosen_session_swaps_the_links(env, db, clock, fake) -> None:
    user = env.user()
    _enable(env, db, user)
    s1 = make_session(vn(2026, 11, 28, 8), vn(2026, 11, 28, 10))
    s2 = make_session(vn(2026, 11, 29, 8), vn(2026, 11, 29, 10))
    act = _activity(sessions=[s1, s2])
    p = _to(db, user, act, PS.PLANNED, session_ids=[s1.id])
    _push(db, clock)
    service.transition(
        db,
        user,
        p.id,
        TransitionRequest(to_status=PS.PLANNED, selected_session_ids=[s2.id]),
    )
    states = {key.split(":")[1]: link.state for key, link in _links(db, user).items()}
    assert states[str(s1.id)] == event_sync.STATE_PENDING_DELETE
    assert states[str(s2.id)] == event_sync.STATE_PENDING_UPSERT


def test_organizer_change_updates_body_without_a_notification_for_title(
    env, db, clock, fake
) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity()
    _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    [link] = _links(db, user).values()
    moved = _activity(id=act.id, start_at=vn(2026, 11, 28, 14), end_at=vn(2026, 11, 28, 16))
    before = len(fakes.FAKE_OUTBOX)
    handlers.handle_activity_changed(db, _changed(moved, [ActivityField.START], significant=True))
    _push(db, clock)
    assert fake.events[(cal_id, link.google_event_id)]["start"]["dateTime"] == (
        "2026-11-28T07:00:00Z"
    )
    assert len(fakes.FAKE_OUTBOX) > before

    retitled = _activity("Tên mới", id=act.id, start_at=moved.start_at, end_at=moved.end_at)
    outbox = len(fakes.FAKE_OUTBOX)
    handlers.handle_activity_changed(
        db, _changed(retitled, [ActivityField.TITLE], significant=False)
    )
    _push(db, clock)
    assert fake.events[(cal_id, link.google_event_id)]["summary"].endswith("Tên mới")
    assert len(fakes.FAKE_OUTBOX) == outbox


def test_postponed_note_then_new_date(env, db, clock, fake) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    act = _activity(start_at=None, start_has_time=False, end_at=None, schedule_postponed=False)
    _to(db, user, act, PS.PLANNED)
    # a date-less activity has no event yet; the postponed one with a date gets the note
    postponed = _activity(id=act.id, schedule_postponed=True)
    handlers.handle_activity_changed(
        db, _changed(postponed, [ActivityField.START], significant=True)
    )
    _push(db, clock)
    [link] = _links(db, user).values()
    body = fake.events[(cal_id, link.google_event_id)]
    assert body["description"].splitlines()[0] == event_sync.POSTPONED_NOTE_VI
    fresh = _activity(id=act.id, start_at=vn(2026, 12, 2, 9), end_at=vn(2026, 12, 2, 11))
    handlers.handle_activity_changed(db, _changed(fresh, [ActivityField.START], significant=True))
    _push(db, clock)
    body = fake.events[(cal_id, link.google_event_id)]
    assert event_sync.POSTPONED_NOTE_VI not in body["description"]
    assert body["start"]["dateTime"] == "2026-12-02T02:00:00Z"


def test_cancelled_activity_marks_events_of_every_tracker(env, db, clock, fake) -> None:
    users = [env.user() for _ in range(2)]
    cal_ids = [_enable(env, db, u) for u in users]
    act = _activity()
    for u in users:
        _to(db, u, act, PS.PLANNED)
    _push(db, clock)
    register(act.model_copy(update={"status": ActivityStatus.CANCELLED}))
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    _push(db, clock)
    events = list(fake.events.values())
    assert len(events) == 2 and len(cal_ids) == 2
    assert all(e["status"] == "confirmed" for e in events)
    assert all(e["summary"].startswith("[Đã hủy] ") for e in events)
    assert all(e["reminders"]["overrides"] == [] for e in events)
    assert all(e["description"].startswith(event_sync.CANCELLED_NOTE_VI) for e in events)


def test_cancelled_activity_removes_the_event_once_the_student_withdraws(
    env, db, clock, fake
) -> None:
    user = env.user()
    _enable(env, db, user)
    act = _activity()
    p = _to(db, user, act, PS.PLANNED)
    _push(db, clock)
    register(act.model_copy(update={"status": ActivityStatus.CANCELLED}))
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    _push(db, clock)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.WITHDRAWN))
    _push(db, clock)
    assert [e["status"] for e in fake.events.values()] == ["cancelled"]


def test_merge_moves_the_event_to_the_kept_activity(env, db, clock, fake) -> None:
    user = env.user()
    _enable(env, db, user)
    old, new = _activity("Bản cũ"), _activity("Bản mới")
    _to(db, user, old, PS.PLANNED, PS.REGISTERED)
    _push(db, clock)
    handlers.handle_activity_merged(
        db, ActivityMerged(from_activity_id=old.id, into_activity_id=new.id, actor_user_id=user)
    )
    states = {key.split(":")[0]: link.state for key, link in _links(db, user).items()}
    assert states[str(old.id)] == event_sync.STATE_PENDING_DELETE
    assert states[str(new.id)] == event_sync.STATE_PENDING_UPSERT


def test_sync_off_creates_nothing(env, db, clock, fake) -> None:
    user = env.user()
    act = _activity()
    other = _activity("Khác")
    p = _to(db, user, act, PS.PLANNED)
    service.transition(db, user, p.id, TransitionRequest(to_status=PS.REGISTERED))
    handlers.handle_activity_changed(db, _changed(act, [ActivityField.START], significant=True))
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    handlers.handle_activity_merged(
        db, ActivityMerged(from_activity_id=act.id, into_activity_id=other.id, actor_user_id=user)
    )
    assert _links(db, user) == {}


def test_calendar_failure_does_not_break_the_transition(env, db, clock, fake, monkeypatch) -> None:
    user = env.user()
    _enable(env, db, user)

    def boom(*args, **kwargs):
        raise RuntimeError("calendar down")

    monkeypatch.setattr(calendar_service, "reconcile_activity_events", boom)
    p = _to(db, user, _activity(), PS.PLANNED)
    assert p.status == PS.PLANNED


def test_notice_wording_follows_the_sync_state(env, db, clock, fake) -> None:
    synced, plain = env.user(), env.user()
    _enable(env, db, synced)
    act = _activity()
    _to(db, synced, act, PS.PLANNED)
    _to(db, plain, act, PS.PLANNED)
    handlers.handle_activity_changed(db, _changed(act, [ActivityField.LOCATION], significant=True))
    notes = {n.user_id: n.message_vi for n in fakes.FAKE_OUTBOX if n.type == NT.ACTIVITY_CHANGED}
    assert reminders.CALENDAR_AUTO_HINT_VI in notes[synced]
    assert reminders.CALENDAR_HINT_VI in notes[plain]
    fakes.FAKE_OUTBOX.clear()
    handlers.handle_activity_cancelled(
        db, ActivityCancelled(activity_id=act.id, revision_id=uuid.uuid4(), actor_user_id=None)
    )
    notes = {n.user_id: n.message_vi for n in fakes.FAKE_OUTBOX if n.type == NT.ACTIVITY_CHANGED}
    assert reminders.CANCEL_AUTO_HINT_VI in notes[synced]
    assert reminders.CANCEL_AUTO_HINT_VI not in notes[plain]


def test_resync_backfill_skips_finished_and_non_planned(env, db, clock, fake) -> None:
    user = env.user()
    _enable(env, db, user)
    done = _activity("Đã xong", start_at=vn(2026, 11, 1, 8), end_at=vn(2026, 11, 1, 10))
    live = _activity("Sắp tới")
    maybe = _activity("Quan tâm")
    _to(db, user, done, PS.PLANNED)
    _to(db, user, live, PS.PLANNED)
    _to(db, user, maybe)
    # drop what the live flow queued so the backfill is measured on its own
    for link in _links(db, user).values():
        db.delete(link)
    db.flush()
    assert service.resync_calendar_events(db, user) == 1
    assert {k.split(":")[0] for k in _links(db, user)} == {str(live.id)}


def test_changed_handler_fetches_the_activity_once_for_many_trackers(
    env, db, clock, fake, monkeypatch
) -> None:
    act = _activity()
    for _ in range(20):
        user = env.user()
        _enable(env, db, user)
        _to(db, user, act, PS.PLANNED)
    calls: list[uuid.UUID] = []
    real = integrations.get_activity

    def counting(db_, activity_id, *, viewer_user_id):
        calls.append(activity_id)
        return real(db_, activity_id, viewer_user_id=viewer_user_id)

    monkeypatch.setattr(integrations, "get_activity", counting)
    handlers.handle_activity_changed(db, _changed(act, [ActivityField.TITLE], significant=False))
    assert len(calls) == 1


def test_direct_registration_then_return_to_saved_removes_synced_event(
    env, db, clock, fake
) -> None:
    user = env.user()
    cal_id = _enable(env, db, user)
    p = _to(db, user, _activity(), PS.REGISTERED)
    _push(db, clock)
    [link] = _links(db, user).values()
    key = (cal_id, link.google_event_id)
    assert fake.events[key]["status"] == "confirmed"
    saved = service.transition(db, user, p.id, TransitionRequest(to_status=PS.INTERESTED))
    assert saved.status == PS.INTERESTED
    _push(db, clock)
    assert fake.events[key]["status"] == "cancelled"
