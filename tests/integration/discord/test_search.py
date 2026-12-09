"""Signed Discord interactions against the real Catalog and a fake Discord REST transport."""

import json
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.enums import ActivityStatus
from app.main import create_app
from app.models.catalog import Activity
from app.modules.discord import web
from app.modules.discord.client import DiscordClient

PATH = "/integrations/discord/interactions"
PING = {"application_id": "100", "type": 1}
COMMAND = {
    "application_id": "100",
    "type": 2,
    "guild_id": "200",
    "channel_id": "300",
    "token": "local-interaction-response",
    "member": {"user": {"id": "500"}},
    "data": {"name": "hoat-dong"},
}


@pytest.fixture
def discord(freeze_now):
    now = freeze_now()
    key = Ed25519PrivateKey.generate()
    settings = Settings(
        _env_file=None,
        feature_discord_enabled=True,
        public_base_url="https://stage.example.org",
        discord_app_id="100",
        discord_guild_id="200",
        discord_command_channel_id="300",
        discord_feed_channel_id="400",
        discord_public_key=key.public_key().public_bytes_raw().hex(),
    )
    app = create_app(settings)
    calls, statuses = [], []

    def transport(request):
        assert request.url.host == "discord.com"
        assert request.method == "PATCH"
        assert "authorization" not in request.headers
        calls.append(json.loads(request.content))
        return httpx.Response(statuses.pop(0) if statuses else 200, json={})

    app.state.discord_client = DiscordClient(settings, httpx.MockTransport(transport))
    client = TestClient(app)

    def post(payload=None, *, raw=None, delta=0, tamper=False):
        body = raw if raw is not None else json.dumps(payload).encode()
        timestamp = str(int(now.timestamp()) + delta)
        signature = key.sign(timestamp.encode() + body).hex()
        return client.post(
            PATH,
            content=body + (b" " if tamper else b""),
            headers={
                "X-Signature-Timestamp": timestamp,
                "X-Signature-Ed25519": signature,
            },
        )

    return client, post, calls, statuses


def test_ping_and_invalid_requests_never_open_db(discord, monkeypatch):
    client, post, calls, _ = discord

    def unexpected():
        pytest.fail("invalid requests or PING must not query Catalog")

    monkeypatch.setattr(web, "get_session_factory", unexpected)
    assert post(PING).json() == {"type": 1}
    assert client.post(PATH, content=b"{}").status_code == 401
    assert post(PING, tamper=True).status_code == 401
    assert post(PING, delta=-301).status_code == 401
    assert post(raw=b"x" * 33000).status_code == 413
    assert post(raw=b"{{").status_code == 400
    assert post({**PING, "application_id": "999"}).status_code == 400
    for bad in ({"guild_id": "999"}, {"channel_id": "999"}, {"member": {}}):
        assert post({**COMMAND, **bad}).json()["data"]["flags"] == 64
    assert calls == []


def test_disabled_or_incomplete_integration_does_not_mount_endpoint():
    for enabled in (False, True):
        settings = Settings(_env_file=None, feature_discord_enabled=enabled)
        client = TestClient(create_app(settings))
        assert client.post(PATH).status_code == 404


def test_search_privacy_pagination_and_expired_response(
    discord, session_factory, freeze_now, monkeypatch
):
    _, post, calls, statuses = discord
    now = freeze_now()
    monkeypatch.setattr(web, "get_session_factory", lambda: session_factory)
    with session_factory.begin() as db:
        for i in range(7):
            db.add(
                Activity(
                    title=f"Hoạt động {i}",
                    start_at=now + timedelta(days=i),
                    end_at=now + timedelta(days=i, hours=1),
                    start_has_time=True,
                    schedule_postponed=i == 0,
                    status=ActivityStatus.PUBLISHED.value,
                    confidence_level="high",
                )
            )
        db.add(
            Activity(
                title="Riêng tư",
                start_at=now,
                confidence_level="high",
                status=ActivityStatus.PENDING_CONFIRMATION.value,
            )
        )
        db.add(
            Activity(
                title="Đã hủy",
                start_at=now,
                status=ActivityStatus.CANCELLED.value,
                confidence_level="high",
            )
        )
        db.add(
            Activity(
                title="Ngoài khoảng",
                start_at=now + timedelta(days=7),
                start_has_time=True,
                status=ActivityStatus.PUBLISHED.value,
                confidence_level="high",
            )
        )
    statuses.append(404)
    assert post(COMMAND).json() == {"type": 5, "data": {"flags": 64}}
    assert post(COMMAND).json()["type"] == 5
    first = calls[-1]
    assert first["allowed_mentions"] == {"parse": []}
    assert [row["title"] for row in first["embeds"]] == [
        "Tạm hoãn · Hoạt động 0",
        *(f"Hoạt động {i}" for i in range(1, 5)),
    ]
    assert first["embeds"][0]["fields"][0]["value"] == "Chưa công bố thời gian mới"
    assert first["embeds"][0]["url"].startswith("https://stage.example.org/activities/")
    button = first["components"][0]["components"][0]["custom_id"]
    component = {**COMMAND, "type": 3, "data": {"custom_id": button}}
    foreign = {**component, "member": {"user": {"id": "600"}}}
    assert "hết hạn" in post(foreign).json()["data"]["content"]
    assert post(component).json() == {"type": 6}
    assert [row["title"] for row in calls[-1]["embeds"]] == ["Hoạt động 5", "Hoạt động 6"]
    assert "hết hạn" in post(component).json()["data"]["content"]
