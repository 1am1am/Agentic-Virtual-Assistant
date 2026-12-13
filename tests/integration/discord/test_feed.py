"""Discord public-feed transactions, recovery and privacy on PostgreSQL."""

import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityEdit
from app.contracts.enums import RevisionReason
from app.contracts.events import ActivityPublished
from app.contracts.extraction import ExtractionResult
from app.core import events
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service as catalog
from app.modules.discord import feed
from app.modules.discord.client import DiscordClient
from app.modules.ingestion import pipeline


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
        assert feed.entry_for(db, cfg, pending).state == "queued"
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


def test_admin_removal_replaces_existing_card(staging, session_factory, make_user):
    _, cfg, now, _ = staging
    user = make_user("admin@example.org", role="admin")
    calls = []

    def provider(req):
        calls.append((req.method, req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"id": "105"})

    client = DiscordClient(cfg, httpx.MockTransport(provider))
    with session_factory.begin() as db:
        pending = _activity(db, now, user=user)
        events.publish(db, ActivityPublished(activity_id=pending, actor_user_id=user))
    assert feed.dispatch(session_factory, cfg, client) == 1
    with session_factory.begin() as db:
        catalog.admin_catalog.remove_from_catalog(
            db,
            user,
            pending,
            expected_updated_at=db.get(Activity, pending).updated_at,
            reason="Private audit note",
        )
    assert feed.dispatch(session_factory, cfg, client) == 1
    assert calls[-1][:2] == ("PATCH", "/api/v10/channels/103/messages/105")
    assert calls[-1][2]["embeds"] == []
    assert "Private audit note" not in calls[-1][2]["content"]
    assert feed.dispatch(session_factory, cfg, client) == 0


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


def test_audit_flags_missing_mapping_and_deleted_message_without_reposting(
    staging, session_factory, freeze_now
):
    _, cfg, now, _ = staging
    calls = []

    def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(404, json={"code": 10008})
        return httpx.Response(200, json={"id": "987"})

    client = DiscordClient(cfg, httpx.MockTransport(provider))
    with session_factory.begin() as db:
        published = _activity(db, now)
        missing = _activity(db, now)
        hidden = _activity(db, now, status="pending_confirmation")
        events.publish(db, ActivityPublished(activity_id=published, actor_user_id=None))
    assert feed.dispatch(session_factory, cfg, client) == 1
    with session_factory.begin() as db:
        feed.audit_publications(db, cfg, None)
        row = feed.entry_for(db, cfg, missing)
        assert (row.state, row.outcome) == ("needs_review", "missing_mapping")
        assert feed.entry_for(db, cfg, hidden) is None
    freeze_now((now + timedelta(minutes=16)).isoformat())
    assert feed.dispatch(session_factory, cfg, client) == 1
    assert feed.dispatch(session_factory, cfg, client) == 0
    assert calls == ["POST", "GET"]
    with session_factory() as db:
        row = feed.entry_for(db, cfg, published)
        assert (row.state, row.outcome, row.message_id) == (
            "needs_review",
            "missing_message",
            "987",
        )


def test_notice_form_postpones_and_updates_one_discord_card(
    staging, session_factory, make_user, csrf_for, freeze_now, monkeypatch, app
):
    discord_app, cfg, now, _ = staging
    email = "notice-author@example.org"
    password = "test-notice-password"
    user = make_user(email, password)
    browser = TestClient(discord_app, follow_redirects=False)
    logged_in = browser.post(
        "/login", data={"csrf_token": csrf_for(browser), "email": email, "password": password}
    )
    assert logged_in.status_code == 303
    token = csrf_for(browser)
    fixture = (
        Path(__file__).parents[2] / "fixtures/llm/extraction/t2-7-handoff/postponed-no-date.json"
    )
    extraction = ExtractionResult.model_validate_json(fixture.read_bytes())
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: extraction)
    old_start = extraction.activities[0].notice.original_start_at
    calls = []

    def provider(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"id": "105"})

    discord = DiscordClient(cfg, httpx.MockTransport(provider))
    with session_factory.begin() as db:
        original = Activity(
            title=extraction.activities[0].title,
            confidence_level="high",
            status="published",
            start_at=old_start,
            end_at=extraction.activities[0].notice.original_end_at,
            start_has_time=True,
            created_by=user,
        )
        raw = RawAnnouncement(
            id=extraction.raw_announcement_id,
            submitted_by=user,
            input_type="text",
            fetch_status="not_applicable",
            raw_text="Thông báo tạm hoãn chưa công bố thời gian mới.",
            reference_date=old_start.date(),
            status="received",
        )
        db.add_all([original, raw])
        db.flush()
        activity_id = original.id
        events.publish(db, ActivityPublished(activity_id=activity_id, actor_user_id=user))
        pipeline.process_raw_announcement_in_session(db, raw.id)
        assert raw.outcome[0]["activity_id"], raw.outcome
        path = f"/confirm/{UUID(raw.outcome[0]['activity_id'])}"

    assert feed.dispatch(session_factory, cfg, discord) == 1
    assert calls[-1][0] == "POST"

    with session_factory() as db:
        catalog.set_postponed(db, user, activity_id, None)
        db.rollback()
    assert feed.dispatch(session_factory, cfg, discord) == 0

    assert browser.get(path).status_code == 200
    assert (
        browser.post(path, data={"csrf_token": token, "notice_action": "postpone"}).status_code
        == 303
    )
    with session_factory() as db:
        postponed = catalog.get_activity(db, activity_id, viewer_user_id=None)
        assert postponed.schedule_postponed
        assert postponed.start_at == old_start
    assert feed.dispatch(session_factory, cfg, discord) == 1
    embed = calls[-1][2]["embeds"][0]
    assert embed["title"].startswith("Tạm hoãn")
    assert embed["fields"][0]["value"] == "Chưa công bố thời gian mới"

    browser.post(path, data={"csrf_token": token, "notice_action": "postpone"})
    assert feed.dispatch(session_factory, cfg, discord) == 0

    freeze_now((now + timedelta(minutes=1)).isoformat())
    with session_factory.begin() as db:
        catalog.apply_user_changes(
            db,
            user,
            activity_id,
            ActivityEdit(
                start_at=old_start + timedelta(days=2),
                start_has_time=True,
                end_at=extraction.activities[0].notice.original_end_at + timedelta(days=2),
            ),
            RevisionReason.SUBMITTER_EDIT,
        )
    assert feed.dispatch(session_factory, cfg, discord) == 1
    assert calls[-1][2]["embeds"][0]["title"].startswith("Đã đổi lịch")
    with session_factory.begin() as db:
        catalog.set_cancelled(db, user, activity_id, None)
    assert feed.dispatch(session_factory, cfg, discord) == 1
    assert calls[-1][2]["embeds"][0]["title"].startswith("Đã hủy")
    assert [call[:2] for call in calls] == [
        ("POST", "/api/v10/channels/103/messages"),
        *[("PATCH", "/api/v10/channels/103/messages/105")] * 3,
    ]
