"""Preview or upsert CampusQuest's commands in the single configured guild."""

import argparse
import json

from app.config import get_settings
from app.modules.discord.client import DiscordClient
from app.modules.discord.commands import linked_commands, search_command
from app.modules.discord.config import ready
from app.modules.discord.links import link_ready


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="Write to the configured Discord guild"
    )
    parser.add_argument("--guild", help="Confirm the exact target guild ID for --apply")
    parser.add_argument(
        "--include-linking",
        action="store_true",
        help="Also include linking and DM settings commands",
    )
    args = parser.parse_args()
    commands = [search_command(), *(linked_commands() if args.include_linking else [])]
    if not args.apply:
        print(json.dumps(commands, indent=2))
        return 0
    settings = get_settings()
    if not ready(settings) or not settings.discord_bot_token.get_secret_value():
        parser.error("Discord is disabled or bot configuration is incomplete")
    if args.guild != settings.discord_guild_id:
        parser.error("--guild must match DISCORD_GUILD_ID")
    if args.include_linking and not link_ready(settings):
        parser.error("Linking configuration is incomplete")
    client = DiscordClient(settings)
    for command in commands:
        result = client.upsert_command(command)
        print(f"/{command['name']}: HTTP {result.status}")
        if not 200 <= result.status < 300:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
