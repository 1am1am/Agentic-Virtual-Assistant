"""Real M4 reads and Tracker eligibility projected to a fake Discord provider."""

import json
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.contracts.activity import ActivityEdit
from app.contracts.enums import NotificationType, RevisionReason
from app.contracts.notifications import NotificationPayload
from app.core.account_mail import SendOutcome
from app.jobs import _resolve_reminder_expiry, _still_planned
from app.models.calendar import CalendarEventLink
from app.models.catalog import Activity, ActivitySession
from app.models.discord import DiscordDMJob, DiscordLink
from app.models.notifications import Notification
from app.models.profile import Term
from app.models.tracker import Participation
from app.modules.calendar import event_sync, google_client
from app.modules.calendar import service as calendar
from app.modules.catalog import service as catalog
from app.modules.discord import links, personal
from app.modules.discord.client import DiscordClient
from app.modules.notifications import mail
from app.modules.notifications import service as m4
from app.modules.notifications.delivery import deliver_due_notifications_in_session
from app.modules.tracker import handlers


def _link(db, cfg, user, discord_id, now, **groups):
    row = DiscordLink(
        user_id=user,
        discord_user_id=discord_id,
        app_id=cfg.discord_app_id,
        guild_id=cfg.discord_guild_id,
        linked_at=now - timedelta(days=1),
        test_result="ok",
        test_result_at=now - timedelta(hours=1),
        **groups,
    )
    db.add(row)
    db.flush()
    return row.id


def _provider(cfg, calls, *, blocked=(), blocked_code=50007, rate_limit=False):
    def send(req):
        path = req.url.path
        if "/members/" in path:
            return httpx.Response(200, json={})
        body = json.loads(req.content)
        if path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": f"7{body['recipient_id']}"})
        calls.append((path.split("/")[-2], body))
        if rate_limit and len(calls) == 1:
            return httpx.Response(
                429, headers={"Retry-After": "45"}, json={"retry_after": 45, "global": True}
            )
        if path.split("/")[-2] in blocked:
            return httpx.Response(403, json={"code": blocked_code})
        return httpx.Response(200, json={"id": "999"})

    return DiscordClient(cfg, httpx.MockTransport(send))


@pytest.mark.parametrize("status", ["published", "cancelled", "pending_review"])
def test_admin_removal_reaches_only_current_plans(
    staging, session_factory, make_user, monkeypatch, status
):
    _, cfg, now, _ = staging
    cfg = cfg.model_copy(update={"change_email_since": now - timedelta(hours=1)})
    handlers.register()
    monkeypatch.setattr(handlers, "session_factory", session_factory)
    google = google_client.FakeGoogleClient()
    monkeypatch.setattr(google_client, "get_client", lambda: google)
    monkeypatch.setattr(event_sync, "get_session_factory", lambda: session_factory)
    admin = make_user("admin@example.org", role="admin")
    student = make_user("student@example.org", email_verified_at=now)
    reader = make_user("reader@example.org", email_verified_at=now)
    users = {student: "registered", reader: "planned", admin: "registered"}
    for state in ("interested", "withdrawn", "attended", "confirmed", "missed", "not_awarded"):
        users[make_user(f"{state}@example.org")] = state
    with session_factory.begin() as db:
        _link(db, cfg, student, "501", now, changes_since=now - timedelta(hours=1))
        _link(db, cfg, reader, "502", now, reminders_since=now - timedelta(hours=1))
        term = Term(
            code="removal",
            name="Term",
            start_date=now.date(),
            end_date=(now + timedelta(days=10)).date(),
            is_current=True,
        )
        activity = Activity(
            title="Workshop",
            status="published",
            confidence_level="high",
            start_at=now + timedelta(days=2),
            start_has_time=True,
        )
        db.add_all([term, activity])
        db.flush()
        aid = activity.id
        for user, state in users.items():
            db.add(Participation(user_id=user, activity_id=aid, term_id=term.id, status=state))
        for pos in range(2):
            db.add(
                ActivitySession(
                    activity_id=aid,
                    position=pos,
                    start_at=now + timedelta(days=pos + 2),
                    start_has_time=True,
                )
            )
        db.flush()
        _, state, verifier = calendar.start_oauth(student)
        calendar.finish_oauth(db, student, "fake-code", state, state, verifier)
        _, state, verifier = calendar.start_event_sync_oauth(student)
        calendar.finish_oauth(
            db, student, "fake-code-events", state, state, verifier, purpose="event_sync"
        )
        calendar.reconcile_activity_events(
            db, student, catalog.get_activity(db, aid, viewer_user_id=student), None
        )
        m4.notify(
            db,
            student,
            NotificationType.REMINDER_START,
            aid,
            "Reminder",
            "Old schedule",
            payload=NotificationPayload(),
            due_at=now + timedelta(hours=1),
        )
        for user in (student, reader):
            m4.notify(
                db,
                user,
                NotificationType.ACTIVITY_CHANGED,
                aid,
                "Old change",
                "Old schedule",
                payload=NotificationPayload(revision_id=uuid4()),
            )
        activity.status = status
    assert event_sync.push_pending(now) == 2

    def remove(db):
        catalog.admin_catalog.remove_from_catalog(
            db,
            admin,
            aid,
            expected_updated_at=db.get(Activity, aid).updated_at,
            reason="Private reason",
        )

    def fail_queue(*args, **kwargs):
        raise RuntimeError("outbox unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(handlers.integrations, "notify", fail_queue)
        with pytest.raises(RuntimeError, match="outbox unavailable"), session_factory.begin() as db:
            remove(db)
    with session_factory() as db:
        assert db.get(Activity, aid).status == status
        assert len(m4.list_notifications(db, student)) == 1
        assert not db.scalar(
            select(Notification).where(Notification.type == "reminder_start")
        ).cancelled
        assert all(row.state == "synced" for row in db.scalars(select(CalendarEventLink)))
    with session_factory.begin() as db:
        remove(db)
    with session_factory.begin() as db:
        assert db.get(Activity, aid).status == "rejected"
        assert {p.user_id: p.status for p in db.scalars(select(Participation))} == users
        assert db.scalar(
            select(Notification).where(Notification.type == "reminder_start")
        ).cancelled
        for user in users:
            notices = [n for n in m4.list_notifications(db, user) if n.title_vi != "Old change"]
            if user not in (student, reader):
                assert not notices
                continue
            [notice] = notices
            assert ("Workshop" in notice.title_vi) == (status != "pending_review")
            assert m4.plan_review_link(notice) is None
            if user == reader:
                m4.mark_read(db, reader, notice.id)
        assert all(row.state == "pending_delete" for row in db.scalars(select(CalendarEventLink)))
    assert event_sync.push_pending(now) == 2
    assert event_sync.push_pending(now) == 0
    assert all(event["status"] == "cancelled" for event in google.events.values())
    calls = []
    client = _provider(cfg, calls)
    assert personal.dispatch(session_factory, cfg, client) == 1
    assert personal.dispatch(session_factory, cfg, client) == 0
    [(channel, dm)] = calls
    assert channel == "7501" and dm["allowed_mentions"] == {"parse": []}
    sent = []

    def relay(settings, address, subject, body):
        sent.append((address, subject, body))
        return SendOutcome.SENT

    monkeypatch.setattr(mail, "send_mail", relay)
    limits = mail.load_limits()

    def send(minutes):
        return mail.send_due(
            session_factory,
            now + timedelta(minutes=minutes),
            settings=cfg,
            limits=limits,
            still_planned=_still_planned,
        )

    assert send(0) == 0
    assert send(limits.delay_minutes) == 1
    assert send(limits.delay_minutes + 1) == 0
    [(address, subject, body)] = sent
    assert address == "student@example.org"
    assert "Private reason" not in subject
    for text in (body, dm["content"]):
        assert "/notifications#notice-" in text
        assert not any(
            value in text for value in ("Private reason", "Old schedule", "/activities/")
        )


@pytest.mark.parametrize("blocked_code", [50007, 50278])
def test_schedule_cancellation_and_consent_are_independent_of_web_unread(
    staging,
    session_factory,
    make_user,
    freeze_now,
    blocked_code,
):
    _, cfg, now, _ = staging
    eligible = make_user("eligible@example.org")
    blocked = make_user("blocked@example.org")
    late = make_user("late@example.org")
    unrelated = make_user("unrelated@example.org")
    author = make_user("organizer@example.org")
    with session_factory.begin() as db:
        for user, discord_id in ((eligible, "501"), (blocked, "502"), (unrelated, "504")):
            _link(db, cfg, user, discord_id, now, changes_since=now - timedelta(hours=1))
        _link(db, cfg, late, "503", now, changes_since=now + timedelta(minutes=10))
        row = Activity(
            title="Hoạt động",
            status="published",
            confidence_level="high",
            start_at=now + timedelta(days=2),
            start_has_time=True,
            created_by=author,
        )
        db.add(row)
        db.flush()
        activity_id = row.id
        revisions = [
            catalog.apply_user_changes(
                db,
                author,
                activity_id,
                ActivityEdit(start_at=now + timedelta(days=3)),
                RevisionReason.SUBMITTER_EDIT,
            ),
            catalog.apply_user_changes(
                db,
                author,
                activity_id,
                ActivityEdit(title="Hội thảo đã cập nhật"),
                RevisionReason.SUBMITTER_EDIT,
            ),
        ]
        for revision in revisions:
            for user in (eligible, blocked, late):
                m4.notify(
                    db,
                    user,
                    NotificationType.ACTIVITY_CHANGED,
                    activity_id,
                    "Thông báo",
                    "Mở web",
                    payload=NotificationPayload(revision_id=revision.id),
                )
        one = db.scalar(select(Notification).where(Notification.user_id == eligible).limit(1))
        m4.mark_read(db, eligible, one.id)
    calls = []
    client = _provider(cfg, calls, blocked=("7502",), blocked_code=blocked_code)
    assert personal.dispatch(session_factory, cfg, client) == 2
    assert {recipient for recipient, _ in calls} == {"7501", "7502"}
    assert all(payload["embeds"][0]["title"].startswith("Đã đổi lịch") for _, payload in calls)
    assert personal.dispatch(session_factory, cfg, client) == 0
    with session_factory() as db:
        assert len(m4.list_notifications(db, blocked)) == 2
        assert any(note.read for note in m4.list_notifications(db, eligible))
        assert db.scalar(select(DiscordLink.test_result).where(DiscordLink.user_id == blocked)) == (
            "blocked"
        )
    freeze_now((now + timedelta(minutes=2)).isoformat())
    with session_factory.begin() as db:
        revision = catalog.set_postponed(db, author, activity_id, None)
        m4.notify(
            db,
            eligible,
            NotificationType.ACTIVITY_CHANGED,
            activity_id,
            "Tạm hoãn",
            "Mở web",
            payload=NotificationPayload(revision_id=revision.id),
        )
    assert personal.dispatch(session_factory, cfg, client) == 1
    postponed = calls[-1][1]["embeds"][0]
    assert postponed["title"].startswith("Tạm hoãn")
    assert postponed["fields"][0]["value"] == "Chưa công bố thời gian mới"

    freeze_now((now + timedelta(minutes=4)).isoformat())
    with session_factory.begin() as db:
        revision = catalog.set_cancelled(db, author, activity_id, None)
        for user in (eligible, blocked, late):
            m4.notify(
                db,
                user,
                NotificationType.ACTIVITY_CHANGED,
                activity_id,
                "Hủy",
                "Mở web",
                payload=NotificationPayload(revision_id=revision.id),
            )
    assert personal.dispatch(session_factory, cfg, client) == 1
    assert calls[-1][0] == "7501" and calls[-1][1]["embeds"][0]["title"].startswith("Đã hủy")


def test_multisession_reminders_use_current_selection_and_expire(
    staging,
    session_factory,
    make_user,
    freeze_now,
):
    _, cfg, now, _ = staging
    user = make_user("reminder@example.org")
    with session_factory.begin() as db:
        _link(db, cfg, user, "505", now, reminders_since=now - timedelta(hours=1))
        term = Term(
            code="local-term",
            name="Local",
            start_date=now.date(),
            end_date=(now + timedelta(days=10)).date(),
            is_current=True,
        )
        activity = Activity(
            title="Hai buổi",
            status="published",
            confidence_level="high",
            start_at=now + timedelta(hours=2),
            start_has_time=True,
            registration_deadline=now + timedelta(hours=24),
        )
        db.add_all([term, activity])
        db.flush()
        first = ActivitySession(
            activity_id=activity.id,
            position=0,
            start_at=now + timedelta(hours=2),
            start_has_time=True,
        )
        second = ActivitySession(
            activity_id=activity.id,
            position=1,
            start_at=now + timedelta(hours=2),
            start_has_time=True,
        )
        db.add_all([first, second])
        db.flush()
        db.add(
            Participation(
                user_id=user,
                term_id=term.id,
                activity_id=activity.id,
                status="planned",
                selected_session_ids=[second.id],
            )
        )
        for session in (first, second):
            m4.notify(
                db,
                user,
                NotificationType.REMINDER_START,
                activity.id,
                "Nhắc giờ",
                "Mở web",
                payload=NotificationPayload(session_id=session.id),
                due_at=now,
            )
        m4.notify(
            db,
            user,
            NotificationType.REMINDER_DEADLINE,
            activity.id,
            "Nhắc hạn",
            "Mở web",
            payload=NotificationPayload(),
            due_at=now,
        )
        for notification in db.scalars(select(Notification)):
            notification.delivered_at = now
        activity_id, second_id = activity.id, second.id
    calls = []
    client = _provider(cfg, calls, rate_limit=True)
    assert personal.dispatch(session_factory, cfg, client) == 1
    assert personal.dispatch(session_factory, cfg, client) == 0
    with session_factory.begin() as db:
        job = db.scalar(select(DiscordDMJob).where(DiscordDMJob.outcome == "rate_limited"))
        assert job.due_at >= now + timedelta(seconds=45)
        assert job.attempts == 0
        db.get(ActivitySession, second_id).start_at = now + timedelta(hours=5)
    freeze_now((now + timedelta(minutes=1)).isoformat())
    client = _provider(cfg, calls)
    assert personal.dispatch(session_factory, cfg, client) == 1
    assert "Hạn đăng ký" in calls[-1][1]["content"]
    with session_factory.begin() as db:
        catalog.set_cancelled(db, None, activity_id, None)
    freeze_now((now + timedelta(hours=24)).isoformat())
    assert personal.dispatch(session_factory, cfg, client) == 0


def test_web_tick_and_dm_agree_on_reminder_expiry(staging, session_factory, make_user):
    _, cfg, now, _ = staging
    user = make_user("due@example.org")
    with session_factory.begin() as db:
        _link(db, cfg, user, "507", now, reminders_since=now - timedelta(days=2))
        term = Term(
            code="local-test",
            name="Local",
            start_date=now.date(),
            end_date=(now + timedelta(days=2)).date(),
            is_current=True,
        )
        activity = Activity(
            title="Kiểm tra giờ",
            status="published",
            confidence_level="high",
            start_at=now + timedelta(hours=1),
            start_has_time=True,
            end_at=now + timedelta(hours=3),
            registration_deadline=now - timedelta(minutes=1),
        )
        db.add_all([term, activity])
        db.flush()
        first = ActivitySession(
            activity_id=activity.id,
            position=0,
            start_at=now - timedelta(minutes=1),
            start_has_time=True,
        )
        second = ActivitySession(
            activity_id=activity.id,
            position=1,
            start_at=now + timedelta(hours=1),
            start_has_time=True,
        )
        db.add_all([first, second])
        db.flush()
        db.add(
            Participation(
                user_id=user,
                term_id=term.id,
                activity_id=activity.id,
                status="planned",
                selected_session_ids=[first.id, second.id],
            )
        )
        for item_type, due, session_id in (
            (
                NotificationType.REMINDER_DEADLINE,
                activity.registration_deadline - timedelta(hours=24),
                None,
            ),
            (NotificationType.REMINDER_START, first.start_at - timedelta(hours=2), first.id),
            (NotificationType.REMINDER_START, second.start_at - timedelta(hours=2), second.id),
        ):
            m4.notify(
                db,
                user,
                item_type,
                activity.id,
                "Nhắc",
                "Mở web",
                due_at=due,
                payload=NotificationPayload(session_id=session_id, activity_end_at=activity.end_at),
            )
        assert (
            deliver_due_notifications_in_session(db, now, reminder_expiry=_resolve_reminder_expiry)
            == 1
        )
        assert (
            deliver_due_notifications_in_session(db, now, reminder_expiry=_resolve_reminder_expiry)
            == 0
        )
        assert len(m4.list_notifications(db, user)) == 1
    calls = []
    assert personal.dispatch(session_factory, cfg, _provider(cfg, calls)) == 1
    assert "Bắt đầu" in calls[0][1]["content"]


def test_retest_preserves_changes_to_different_fields(
    staging, session_factory, make_user, freeze_now
):
    _, cfg, now, _ = staging
    user = make_user("listener@example.org")
    author = make_user("editor@example.org")
    with session_factory.begin() as db:
        link_id = _link(db, cfg, user, "505", now, changes_since=now - timedelta(hours=1))
        activity = Activity(
            title="Hoạt động", status="published", confidence_level="high", created_by=author
        )
        db.add(activity)
        db.flush()
        for edit in (
            ActivityEdit(location_text="Hội trường mới"),
            ActivityEdit(registration_deadline=now + timedelta(days=2)),
            ActivityEdit(start_at=now + timedelta(days=3), start_has_time=True),
        ):
            revision = catalog.apply_user_changes(
                db, author, activity.id, edit, RevisionReason.SUBMITTER_EDIT
            )
            m4.notify(
                db,
                user,
                NotificationType.ACTIVITY_CHANGED,
                activity.id,
                "Cập nhật",
                "Mở web",
                payload=NotificationPayload(revision_id=revision.id),
            )
    freeze_now((now + timedelta(seconds=1)).isoformat())
    with session_factory.begin() as db:
        link = db.get(DiscordLink, link_id)
        assert links.queue_test(db, link, "retest") == "queued"
        assert links.test_attempt_status(db, link) == "queued"
        assert link.test_result == "ok"
    calls = []
    assert personal.dispatch(session_factory, cfg, _provider(cfg, calls)) == 4
    descriptions = {p["embeds"][0]["description"] for _, p in calls if p.get("embeds")}
    assert all(
        any(field in item for item in descriptions)
        for field in ("Địa điểm", "Hạn đăng ký", "Giờ bắt đầu")
    )
    with session_factory() as db:
        link = db.get(DiscordLink, link_id)
        assert link.test_result_at == now - timedelta(hours=1)
        assert links.test_attempt_status(db, link) == "ok"


def test_notification_paging_keeps_equal_timestamps_across_ticks(
    staging, session_factory, make_user
):
    _, cfg, now, _ = staging
    user = make_user("paging@example.org")
    with session_factory.begin() as db:
        _link(db, cfg, user, "508", now, changes_since=now - timedelta(hours=1))
        for i in range(67):
            db.add(
                Notification(
                    id=uuid4(),
                    user_id=user,
                    type="activity_changed",
                    title_vi="Test",
                    message_vi="Test",
                    due_at=now,
                    delivered_at=now,
                    dedupe_key=f"test:{i}",
                )
            )
    for _ in range(3):
        with session_factory.begin() as db:
            personal.collect(db, cfg)
    with session_factory() as db:
        assert len(db.scalars(select(DiscordDMJob)).all()) == 67
