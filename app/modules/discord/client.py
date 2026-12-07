"""Discord REST calls with fixed hosts and sanitized outcomes."""

import logging
import re
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import Any

import httpx

from app.config import Settings
from app.modules.discord.security import snowflake

_API = "https://discord.com/api/v10"
INTERACTION_TOKEN = re.compile(r"[-._a-zA-Z0-9]{1,512}")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Result:
    status: int
    body: dict
    retry_after: float | None = None


class DiscordClient:
    """Use the app token only on Discord endpoints that require bot authorization."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport
        self._bot_pause_until = 0.0
        self._bot_unauthorized = False

    def bot_paused(self) -> bool:
        """Pause scheduler claims after a rate limit or rejected bot credential."""
        return self._bot_unauthorized or self._bot_pause_until > monotonic()

    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        bot: bool = True,
        bearer: str | None = None,
        form: dict | None = None,
    ) -> Result:
        headers = {
            "User-Agent": "DiscordBot (https://github.com/1am1am/Agentic-Virtual-Assistant, 0.1.0)"
        }
        if bot:
            if self._bot_unauthorized:
                return Result(401, {})
            if self._bot_pause_until > monotonic():
                return Result(429, {}, self._bot_pause_until - monotonic())
            headers["Authorization"] = f"Bot {self.settings.discord_bot_token.get_secret_value()}"
        elif bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            with httpx.Client(
                base_url=_API,
                timeout=4,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = client.request(method, path, headers=headers, json=payload, data=form)
        except (httpx.HTTPError, ValueError):
            return Result(0, {})
        try:
            data = response.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        delay = response.headers.get("Retry-After") or data.get("retry_after")
        delay_seconds = _retry_delay(delay)
        if bot and response.status_code == 401:
            self._bot_unauthorized = True
        if bot and response.status_code == 429:
            self._bot_pause_until = monotonic() + (
                delay_seconds if delay_seconds is not None else 5
            )
        return Result(response.status_code, data, delay_seconds)

    def finish_interaction(self, token: str, payload: dict) -> None:
        """Edit the deferred original privately. Never report the interaction token."""
        if not INTERACTION_TOKEN.fullmatch(token):
            return
        result = self.request(
            "PATCH",
            f"/webhooks/{self.settings.discord_app_id}/{token}/messages/@original",
            payload,
            bot=False,
        )
        if not 200 <= result.status < 300:
            logger.info("Discord interaction response unavailable (status=%s)", result.status)

    def upsert_command(self, command: dict) -> Result:
        cfg = self.settings
        return self.request(
            "POST",
            f"/applications/{cfg.discord_app_id}/guilds/{cfg.discord_guild_id}/commands",
            command,
        )

    def send(self, channel: str, payload: dict, nonce: str) -> Result:
        if not snowflake(channel):
            return Result(400, {})
        return self.request(
            "POST",
            f"/channels/{channel}/messages",
            {**payload, "nonce": nonce, "enforce_nonce": True},
        )

    def edit(self, channel: str, message: str, payload: dict) -> Result:
        if not snowflake(channel) or not snowflake(message):
            return Result(400, {})
        return self.request("PATCH", f"/channels/{channel}/messages/{message}", payload)


def _retry_delay(value: Any) -> float | None:
    try:
        delay = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0, delay) if isfinite(delay) else None
