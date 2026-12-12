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
_MAJOR_RESOURCES = {"channels", "guilds", "webhooks"}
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
        self._route_buckets: dict[tuple[str, str], str] = {}
        self._route_pauses: dict[tuple[str, str], float] = {}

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
            major, route = _rate_limit_route(method, path)
            bucket_key = (major, self._route_buckets.get(route, " ".join(route)))
            now = monotonic()
            until = self._route_pauses.get(bucket_key, 0)
            if until > now:
                return Result(429, {}, until - now)
            self._route_pauses.pop(bucket_key, None)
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
            until = monotonic() + (delay_seconds if delay_seconds is not None else 5)
            if (
                data.get("global") is True
                or response.headers.get("X-RateLimit-Global") == "true"
                or (response.headers.get("X-RateLimit-Scope") == "global")
            ):
                self._bot_pause_until = until
            else:
                bucket = response.headers.get("X-RateLimit-Bucket")
                if bucket:
                    self._route_buckets[route] = bucket
                self._route_pauses = {
                    key: pause for key, pause in self._route_pauses.items() if pause > monotonic()
                }
                self._route_pauses[(major, bucket or bucket_key[1])] = until
        elif bot and (bucket := response.headers.get("X-RateLimit-Bucket")):
            self._route_buckets[route] = bucket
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


def _rate_limit_route(method: str, path: str) -> tuple[str, tuple[str, str]]:
    parts = path.split("?", maxsplit=1)[0].strip("/").split("/")
    major = "/".join(parts[:2]) if len(parts) > 1 and parts[0] in _MAJOR_RESOURCES else ""
    route = "/".join(":id" if snowflake(part) else part for part in parts)
    return major, (method, route)


def _retry_delay(value: Any) -> float | None:
    try:
        delay = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0, delay) if isfinite(delay) else None
