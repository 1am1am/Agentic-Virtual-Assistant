"""CampusQuest session, CSRF, Discord OAuth confirmation and ownership tests."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.discord import DiscordDMJob, DiscordLink, DiscordOAuthRequest
from app.models.platform import User
from app.modules.discord import links, personal
from app.modules.discord.client import DiscordClient

ROOT = "/settings/discord"
PASSWORD = "CampusQuest-Local-Test-42"


def _client(app, csrf_for, email=None):
    client = TestClient(app, follow_redirects=False)
    if email:
        result = client.post(
            "/login", data={"email": email, "password": PASSWORD, "csrf_token": csrf_for(client)}
        )
        assert result.status_code == 303
    return client


def _post(client, csrf_for, action, **fields):
    return client.post(f"{ROOT}/{action}", data={"csrf_token": csrf_for(client), **fields})


def _state(client, csrf_for):
    result = _post(client, csrf_for, "connect")
    url = urlsplit(result.headers["location"])
    assert url.hostname == "discord.com"
    params = parse_qs(url.query)
    assert params["scope"] == ["identify"]
    return params["state"][0]


def _signed_command(client, signing_key, now, *, interaction="888"):
    payload = json.dumps(
        {
            "id": interaction,
            "application_id": "101",
            "guild_id": "102",
            "channel_id": "104",
            "member": {"user": {"id": "901"}},
            "type": 2,
            "token": "offline-callback",
            "data": {"name": "nhan-tin", "options": [{"name": "thu", "type": 1}]},
        }
    ).encode()
    timestamp = str(int(now.timestamp()))
    return client.post(
        "/integrations/discord/interactions",
        content=payload,
        headers={
            "X-Signature-Timestamp": timestamp,
            "X-Signature-Ed25519": signing_key.sign(timestamp.encode() + payload).hex(),
        },
    )


def test_link_oauth_is_session_bound_one_use_and_confirms_ownership(
    staging,
    session_factory,
    make_user,
    csrf_for,
    caplog,
    freeze_now,
):
    app, cfg, now, _ = staging
    first_user = make_user("first@example.org", PASSWORD)
    second_user = make_user("second@example.org", PASSWORD)
    owner = _client(app, csrf_for, "first@example.org")
    second = _client(app, csrf_for, "second@example.org")
    different_session = _client(app, csrf_for, "first@example.org")
    anonymous = _client(app, csrf_for)
    provider_calls = []

    def provider(req):
        provider_calls.append(req.url.path)
        if req.url.path.endswith("/oauth2/token"):
            assert b"scope=email" not in req.content
            return httpx.Response(
                200, json={"access_token": "test-access", "refresh_token": "test-refresh"}
            )
        assert req.url.path.endswith("/users/@me")
        return httpx.Response(200, json={"id": "901", "username": "<unsafe>"})

    app.state.discord_client = DiscordClient(cfg, httpx.MockTransport(provider))
    assert f'href="{ROOT}"' in owner.get("/account").text
    settings = BeautifulSoup(owner.get(ROOT).text, "html.parser")
    invite = settings.select_one('a[href="https://discord.gg/RQs7QsduWG"]')
    assert invite is not None
    assert invite.get_text(strip=True) == "Tham gia máy chủ Discord"
    assert invite["target"] == "_blank" and {"noopener", "noreferrer"} <= set(invite["rel"])
    assert owner.post(f"{ROOT}/connect").status_code == 422
    state = _state(owner, csrf_for)
    callback = f"{ROOT}/callback"
    rejected = anonymous.get(callback, params={"state": state, "code": "test-code"})
    assert "code=" not in rejected.headers["location"]
    assert (
        different_session.get(callback, params={"state": state, "code": "test-code"}).status_code
        == 400
    )
    denied = owner.get(callback, params={"state": state, "error": "access_denied"})
    assert denied.status_code == 400
    assert owner.get(callback, params={"state": state, "code": "test-code"}).status_code == 400
    assert not provider_calls
    state = _state(owner, csrf_for)
    shown = owner.get(callback, params={"state": state, "code": "test-code"})
    assert shown.status_code == 200 and "&lt;unsafe&gt;" in shown.text
    assert shown.headers["cache-control"] == "no-store"
    reference = re.search(r'name="reference" value="([^"]+)"', shown.text)[1]
    assert owner.get(callback, params={"state": state, "code": "test-code"}).status_code == 400
    assert _post(second, csrf_for, "confirm", reference=reference).status_code == 409
    assert _post(owner, csrf_for, "confirm", reference=reference).status_code == 303
    assert _post(owner, csrf_for, "confirm", reference=reference).status_code == 409
    assert _post(owner, csrf_for, "consent", group="changes", enabled="1").status_code == 409
    state = _state(second, csrf_for)
    shown = second.get(callback, params={"state": state, "code": "test-code"})
    assert shown.status_code == 409 and "đã có liên kết" in shown.text
    assert shown.headers["cache-control"] == "no-store"
    assert f'action="{ROOT}/confirm"' not in shown.text
    assert "&lt;unsafe&gt;" not in shown.text and "first@example.org" not in shown.text
    with session_factory() as db:
        assert (
            db.scalar(select(DiscordOAuthRequest).where(DiscordOAuthRequest.user_id == second_user))
            is None
        )
    assert "901" not in second.get(ROOT).text
    expired = _state(second, csrf_for)
    freeze_now((now + timedelta(minutes=11)).isoformat())
    assert second.get(callback, params={"state": expired, "code": "test-code"}).status_code == 400
    with session_factory.begin() as db:
        link = db.scalar(select(DiscordLink))
        assert (
            link.user_id == first_user
            and link.changes_since is None
            and link.reminders_since is None
        )
        db.delete(db.get(User, second_user))
        db.delete(db.get(User, first_user))
    with session_factory() as db:
        assert db.scalar(select(DiscordLink)) is None
        assert db.scalar(select(DiscordOAuthRequest)) is None
    assert all(
        value not in caplog.text for value in ("test-code", "test-access", "test-refresh", state)
    )


def test_confirmation_race_keeps_one_owner_and_allows_relink(
    staging, session_factory, make_user, csrf_for
):
    app, cfg, _, _ = staging
    emails = ("first-race@example.org", "second-race@example.org")
    users = [make_user(email, PASSWORD) for email in emails]
    clients = [_client(app, csrf_for, email) for email in emails]

    def provider(req):
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "test-access"})
        assert req.url.path.endswith("/users/@me")
        return httpx.Response(200, json={"id": "901"})

    def prepare(client):
        state = _state(client, csrf_for)
        shown = client.get(f"{ROOT}/callback", params={"state": state, "code": "test-code"})
        assert shown.status_code == 200
        return re.search(r'name="reference" value="([^"]+)"', shown.text)[1]

    app.state.discord_client = DiscordClient(cfg, httpx.MockTransport(provider))
    references = [prepare(client) for client in clients]
    tokens = [csrf_for(client) for client in clients]
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = [
            executor.submit(
                client.post,
                f"{ROOT}/confirm",
                data={"csrf_token": token, "reference": reference},
            )
            for client, token, reference in zip(clients, tokens, references, strict=True)
        ]
        results = [future.result() for future in pending]
    statuses = [result.status_code for result in results]
    assert sorted(statuses) == [303, 409]
    winner, loser = statuses.index(303), statuses.index(409)
    assert "đã có liên kết" in results[loser].text
    with session_factory() as db:
        link = db.scalars(select(DiscordLink)).one()
        assert (link.user_id, link.discord_user_id) == (users[winner], "901")
        assert db.scalar(select(DiscordOAuthRequest)) is None

    already_linked = _post(clients[winner], csrf_for, "connect")
    assert already_linked.status_code == 303 and already_linked.headers["location"] == ROOT
    assert _post(clients[winner], csrf_for, "unlink").status_code == 303
    reference = prepare(clients[loser])
    assert _post(clients[loser], csrf_for, "confirm", reference=reference).status_code == 303
    with session_factory() as db:
        link = db.scalars(select(DiscordLink)).one()
        assert (link.user_id, link.discord_user_id) == (users[loser], "901")
        assert link.test_result is link.changes_since is link.reminders_since is None


@pytest.mark.parametrize(
    ("provider_code", "expected_result"),
    [(50007, "blocked"), (50278, "blocked"), (50013, "failed")],
)
def test_test_dm_dedupe_blocked_retest_and_disable(
    staging, session_factory, make_user, csrf_for, freeze_now, provider_code, expected_result
):
    app, cfg, now, signing_key = staging
    user = make_user("linked@example.org", PASSWORD)
    member = _client(app, csrf_for, "linked@example.org")
    with session_factory.begin() as db:
        db.add(
            DiscordLink(
                user_id=user,
                discord_user_id="901",
                app_id=cfg.discord_app_id,
                guild_id=cfg.discord_guild_id,
                linked_at=now,
            )
        )
    sent, accessible = [], [False]

    def provider(req):
        path = req.url.path
        if path.endswith("/members/901"):
            return httpx.Response(200, json={})
        if path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": "902"})
        if path.endswith("/messages/@original"):
            assert json.loads(req.content)["allowed_mentions"] == {"parse": []}
            return httpx.Response(200, json={})
        assert path.endswith("/channels/902/messages")
        sent.append(json.loads(req.content))
        return (
            httpx.Response(200, json={"id": "903"})
            if accessible[0]
            else httpx.Response(403, json={"code": provider_code})
        )

    client = DiscordClient(cfg, httpx.MockTransport(provider))
    app.state.discord_client = client
    assert _signed_command(member, signing_key, now).json()["type"] == 5
    assert _signed_command(member, signing_key, now).json()["type"] == 5
    pending = BeautifulSoup(member.get(ROOT).text, "html.parser").select_one("#discord-dm-controls")
    assert pending["hx-trigger"] == "every 3s" and pending["hx-select"] == "#discord-dm-controls"
    assert pending.select_one('form[action$="/test"] button')["disabled"] == ""
    assert personal.dispatch(session_factory, cfg, client) == 1
    rejected = BeautifulSoup(member.get(ROOT).text, "html.parser").select_one(
        "#discord-dm-controls"
    )
    assert len(sent) == 1 and "Chưa gửi được DM" in rejected.get_text()
    assert not rejected.has_attr("hx-trigger")
    assert rejected.select_one('form[action$="/consent"] button').has_attr("disabled")
    with session_factory() as db:
        assert links.find_link(db, cfg, user_id=user).test_result == expected_result
    assert _post(member, csrf_for, "consent", group="changes", enabled="1").status_code == 409
    later = freeze_now((now + timedelta(minutes=3)).isoformat())
    accessible[0] = True
    assert _signed_command(member, signing_key, later, interaction="889").json()["type"] == 5
    assert personal.dispatch(session_factory, cfg, client) == 1
    delivered = BeautifulSoup(member.get(ROOT).text, "html.parser").select_one(
        "#discord-dm-controls"
    )
    assert "Đã gửi DM thử thành công" in delivered.get_text()
    assert not delivered.has_attr("hx-trigger")
    assert not delivered.select_one('form[action$="/consent"] button').has_attr("disabled")
    assert _post(member, csrf_for, "consent", group="changes", enabled="1").status_code == 303
    with session_factory.begin() as db:
        link = links.find_link(db, cfg, user_id=user)
        assert link.changes_since is not None and link.reminders_since is None
        db.add(
            DiscordDMJob(
                link_id=link.id,
                source_key="pending",
                kind="changes",
                state="queued",
                due_at=later,
                expires_at=later + timedelta(hours=1),
                attempts=0,
            )
        )
    assert _post(member, csrf_for, "consent", group="all", enabled="0").status_code == 303
    assert personal.dispatch(session_factory, cfg, client) == 0
    assert len(sent) == 2
    assert _post(member, csrf_for, "unlink").status_code == 303
    with session_factory() as db:
        assert db.scalar(select(DiscordLink)) is None
        assert db.scalar(select(DiscordDMJob)) is None


def test_expired_dm_request_stops_polling_when_worker_is_delayed(
    staging, session_factory, make_user, csrf_for, freeze_now
):
    app, cfg, now, _ = staging
    email = "expired@example.org"
    user = make_user(email, PASSWORD)
    member = _client(app, csrf_for, email)
    with session_factory.begin() as db:
        db.add(
            DiscordLink(
                user_id=user,
                discord_user_id="901",
                app_id=cfg.discord_app_id,
                guild_id=cfg.discord_guild_id,
                linked_at=now,
            )
        )
    assert _post(member, csrf_for, "test").status_code == 303
    freeze_now((now + links.STATE_TTL).isoformat())
    expired = BeautifulSoup(member.get(ROOT).text, "html.parser").select_one("#discord-dm-controls")
    assert "Yêu cầu đã hết hạn" in expired.get_text()
    assert not expired.has_attr("hx-trigger")
    assert not expired.select_one('form[action$="/test"] button').has_attr("disabled")
