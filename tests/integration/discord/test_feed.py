"""Discord public-feed transactions, recovery and privacy on PostgreSQL."""

import json
from datetime import timedelta

import httpx

from app.contracts.activity import ActivityEdit
from app.contracts.enums import RevisionReason
from app.contracts.events import ActivityPublished
from app.core import events
from app.models.catalog import Activity
from app.modules.catalog import service as catalog
from app.modules.discord import feed
from app.modules.discord.client import DiscordClient


def _activity(db, now, *, user=None, status="published"):
    row = Activity(
        title="Hội thảo CampusQuest",
        confidence_level="high",
        status=status,
        start_at=now + timedelta(days=1),
        start_has_time=True,
        created_by=user,
    )
    db.add(row)
    db.flush()
    return row.id


def test_publish_edit_cancel_one_card(staging, session_factory, make_user, freeze_now):
    _, cfg, now, _ = staging
    user = make_user("author@example.org")
    calls = []

    def provider(req):
        calls.append((req.method, req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"id": "105"})

    client = DiscordClient(cfg, httpx.MockTransport(provider))
    with session_factory.begin() as db:
        pending = _activity(db, now, user=user, status="pending_confirmation")
        old = _activity(db, now)
    with session_factory() as db:
        catalog.publish_activity(db, user, pending, None, [])
        assert feed.dispatch(session_factory, cfg, client) == 0
        db.rollback()
    assert not calls
    with session_factory.begin() as db:
        catalog.publish_activity(db, user, pending, None, [])
        events.publish(db, ActivityPublished(activity_id=pending, actor_user_id=user))
    assert feed.dispatch(session_factory, cfg, client) == 1
    with session_factory() as db:
        assert feed.reconcile(db, cfg, old) == "missing"
    assert feed.dispatch(session_factory, cfg, client) == 0
    assert calls[0][0:2] == ("POST", "/api/v10/channels/103/messages")
    assert calls[0][2]["enforce_nonce"] is True
    assert calls[0][2]["allowed_mentions"] == {"parse": []}
    freeze_now((now + timedelta(minutes=1)).isoformat())
    with session_factory.begin() as db:
        catalog.apply_user_changes(
            db,
            user,
            pending,
            ActivityEdit(start_at=None, start_has_time=False),
            RevisionReason.SUBMITTER_EDIT,
        )
    assert feed.dispatch(session_factory, cfg, client) == 1
    assert calls[-1][0:2] == ("PATCH", "/api/v10/channels/103/messages/105")
    embed = calls[-1][2]["embeds"][0]
    assert embed["title"].startswith("Đã đổi lịch")
    assert embed["fields"][0]["value"] == "Chưa công bố thời gian mới"
    with session_factory.begin() as db:
        catalog.set_cancelled(db, user, pending, None)
    assert feed.dispatch(session_factory, cfg, client) == 1
    assert calls[-1][2]["embeds"][0]["title"].startswith("Đã hủy")
    with session_factory.begin() as db:
        db.delete(db.get(Activity, pending))
    freeze_now((now + timedelta(minutes=17)).isoformat())
    assert feed.dispatch(session_factory, cfg, client) == 1
    assert calls[-1][0] == "PATCH" and calls[-1][2]["embeds"] == []


def test_ambiguous_create_recovers_nonce_then_requires_manual_review(
    staging, session_factory, freeze_now
):
    _, cfg, now, _ = staging
    nonces = []

    def timeout(req):
        nonces.append(json.loads(req.content)["nonce"])
        raise httpx.ReadTimeout("simulated lost provider response")

    with session_factory.begin() as db:
        activity_id = _activity(db, now)
        missing = _activity(db, now)
        events.publish(db, ActivityPublished(activity_id=activity_id, actor_user_id=None))
    assert (
        feed.dispatch(session_factory, cfg, DiscordClient(cfg, httpx.MockTransport(timeout))) == 1
    )
    freeze_now((now + timedelta(seconds=25)).isoformat())
    assert (
        feed.dispatch(session_factory, cfg, DiscordClient(cfg, httpx.MockTransport(timeout))) == 1
    )
    assert len(set(nonces)) == 1
    freeze_now((now + timedelta(seconds=120)).isoformat())
    assert (
        feed.dispatch(session_factory, cfg, DiscordClient(cfg, httpx.MockTransport(timeout))) == 0
    )
    with session_factory.begin() as db:
        assert feed.reconcile(db, cfg, activity_id) == "needs_review"
        assert feed.reconcile(db, cfg, missing) == "missing"
        assert feed.reconcile(db, cfg, missing, apply=True, inspected_absent=True) == "queued"
        assert feed.reconcile(db, cfg, activity_id, apply=True, message_id="105") == "queued"
    edited = []

    def fixed(req):
        edited.append(req.method)
        return httpx.Response(200, json={"id": "106" if req.method == "POST" else "105"})

    assert feed.dispatch(session_factory, cfg, DiscordClient(cfg, httpx.MockTransport(fixed))) == 2
    assert sorted(edited) == ["PATCH", "POST"]


def test_cancelled_before_drain_never_creates_card(staging, session_factory):
    _, cfg, now, _ = staging
    with session_factory.begin() as db:
        activity_id = _activity(db, now)
        events.publish(db, ActivityPublished(activity_id=activity_id, actor_user_id=None))
    with session_factory.begin() as db:
        catalog.set_cancelled(db, None, activity_id, None)

    def unexpected(req):
        raise AssertionError("already cancelled activities must never be posted for the first time")

    assert (
        feed.dispatch(session_factory, cfg, DiscordClient(cfg, httpx.MockTransport(unexpected)))
        == 0
    )
    with session_factory() as db:
        assert feed.entry_for(db, cfg, activity_id).outcome == "cancelled_before_post"
