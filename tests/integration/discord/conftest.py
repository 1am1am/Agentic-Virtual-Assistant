"""Offline Discord settings and PostgreSQL fixtures."""

from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core import deps, events
from app.main import create_app
from app.modules.discord import handlers, web


@pytest.fixture
def staging(app_settings, freeze_now, session_factory, monkeypatch):
    now = freeze_now()
    signer = Ed25519PrivateKey.generate()
    cfg = app_settings.model_copy(
        update={
            "feature_discord_enabled": True,
            "feature_discord_dms_enabled": True,
            "public_base_url": "https://stage.example.org",
            "discord_oauth_redirect_uri": "https://stage.example.org/settings/discord/callback",
            "discord_app_id": "101",
            "discord_guild_id": "102",
            "discord_feed_channel_id": "103",
            "discord_command_channel_id": "104",
            "discord_public_key": signer.public_key().public_bytes_raw().hex(),
            "discord_bot_token": type(app_settings.discord_bot_token)("fake-bot"),
            "discord_client_secret": type(app_settings.discord_client_secret)("fake-client"),
            "discord_feed_activated_at": now - timedelta(seconds=1),
        }
    )
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(handlers, "get_settings", lambda: cfg)
    monkeypatch.setattr(handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(web, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(deps, "get_session_factory", lambda: session_factory)
    app = create_app(cfg)
    events.clear_subscribers()
    handlers.register(cfg)
    return app, cfg, now, signer
