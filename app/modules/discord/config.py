"""Feature readiness checks that keep invalid Discord settings isolated from the web app."""

import re
from urllib.parse import urlsplit

from app.config import Settings
from app.modules.discord.security import snowflake

INTERACTIONS_PATH = "/integrations/discord/interactions"
SETTINGS_PATH = "/settings/discord"
CALLBACK_PATH = f"{SETTINGS_PATH}/callback"


def ready(settings: Settings) -> bool:
    """Check the identifiers and canonical web origin required by the interactions endpoint."""
    if not settings.feature_discord_enabled:
        return False
    ids = (
        settings.discord_app_id,
        settings.discord_guild_id,
        settings.discord_feed_channel_id,
        settings.discord_command_channel_id,
    )
    if not all(snowflake(value) for value in ids) or ids[2] == ids[3]:
        return False
    if not re.fullmatch(r"[a-fA-F0-9]{64}", settings.discord_public_key):
        return False
    try:
        url = urlsplit(settings.public_base_url)
        _ = url.port
    except ValueError:
        return False
    return (
        url.scheme == "https"
        and bool(url.hostname)
        and url.username is None
        and url.password is None
        and url.path in ("", "/")
        and not url.query
        and not url.fragment
        and not any(c.isspace() or c == "\\" for c in settings.public_base_url)
    )
