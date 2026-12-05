"""Inspect (default) or reconcile exactly one public activity in the configured Discord guild."""

import argparse
from uuid import UUID

from app.config import get_settings
from app.db import get_session_factory
from app.main import create_app
from app.modules.discord.client import DiscordClient
from app.modules.discord.feed import entry_for, feed_ready, reconcile
from app.modules.discord.security import snowflake


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("activity", type=UUID)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--guild")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--existing-message")
    choice.add_argument("--verified-absent", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    if not feed_ready(settings):
        parser.error("Activate the configured Discord feed before reconciling")
    if args.apply and args.guild != settings.discord_guild_id:
        parser.error("--guild must match DISCORD_GUILD_ID")
    if args.existing_message:
        if not args.apply or not snowflake(args.existing_message):
            parser.error("--existing-message needs --apply and a valid Discord message ID")
        client = DiscordClient(settings)
        record = client.request(
            "GET", f"/channels/{settings.discord_feed_channel_id}/messages/{args.existing_message}"
        )
        author = record.body.get("author")
        embeds = record.body.get("embeds")
        link = f"{settings.public_base_url.rstrip('/')}/activities/{args.activity}"
        if (
            record.status != 200
            or not isinstance(author, dict)
            or author.get("id") != settings.discord_app_id
            or not isinstance(embeds, list)
            or not any(isinstance(item, dict) and item.get("url") == link for item in embeds)
        ):
            parser.error("The message must be this bot's existing card for the exact activity")
    create_app(settings)
    factory = get_session_factory()
    missing_message = None
    if args.apply and args.verified_absent:
        with factory() as db:
            entry = entry_for(db, settings, args.activity)
            known = entry.message_id if entry else None
        if known:
            response = DiscordClient(settings).request(
                "GET",
                f"/channels/{settings.discord_feed_channel_id}/messages/{known}",
            )
            if response.status != 404 or response.body.get("code") != 10008:
                parser.error("The mapped card was not confirmed deleted in Discord")
            missing_message = known
    with factory.begin() as db:
        result = reconcile(
            db,
            settings,
            args.activity,
            apply=args.apply,
            inspected_absent=args.verified_absent,
            message_id=args.existing_message,
            verified_missing_message=missing_message,
        )
    print(f"Discord reconciliation: {result}")
    return int(args.apply and result != "queued")


if __name__ == "__main__":
    raise SystemExit(main())
