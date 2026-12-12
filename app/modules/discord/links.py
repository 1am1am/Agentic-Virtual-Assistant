"""One-time, session-bound OAuth linking and per-group consent."""

from datetime import timedelta
from enum import StrEnum
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.core import timeutil
from app.models.discord import DiscordDMJob, DiscordLink, DiscordOAuthRequest
from app.modules.discord.client import DiscordClient
from app.modules.discord.config import CALLBACK_PATH, ready
from app.modules.discord.security import snowflake

STATE_TTL = timedelta(minutes=10)
TEST_COOLDOWN = timedelta(minutes=2)
GROUPS = {
    "changes": ("changes_since", "Thay đổi hoạt động và hủy"),
    "reminders": ("reminders_since", "Nhắc hạn và giờ bắt đầu"),
}


class ConfirmationResult(StrEnum):
    LINKED = "linked"
    EXPIRED = "expired"
    ALREADY_LINKED = "already_linked"


def link_ready(settings: Settings) -> bool:
    return bool(
        ready(settings)
        and settings.discord_client_secret.get_secret_value()
        and settings.discord_oauth_redirect_uri
        == settings.public_base_url.rstrip("/") + CALLBACK_PATH
    )


def dm_ready(settings: Settings) -> bool:
    return bool(
        link_ready(settings)
        and settings.feature_discord_dms_enabled
        and settings.discord_bot_token.get_secret_value()
    )


def target(settings: Settings) -> tuple:
    return (
        DiscordLink.app_id == settings.discord_app_id,
        DiscordLink.guild_id == settings.discord_guild_id,
    )


def find_link(
    db: Session,
    settings: Settings,
    *,
    user_id: UUID | None = None,
    discord_id: str | None = None,
    lock: bool = False,
) -> DiscordLink | None:
    if (user_id is None) == (discord_id is None):
        raise ValueError("Specify exactly one Discord link owner")
    owner = (
        DiscordLink.user_id == user_id
        if user_id is not None
        else DiscordLink.discord_user_id == discord_id
    )
    query = select(DiscordLink).where(owner, *target(settings))
    return db.scalar(query.with_for_update() if lock else query)


def has_conflicting_link(db: Session, user_id: UUID, discord_id: str) -> bool:
    """Check both account IDs across the database, matching the global unique constraints."""
    existing = select(DiscordLink.id).where(
        or_(DiscordLink.user_id == user_id, DiscordLink.discord_user_id == discord_id)
    )
    return bool(db.scalar(select(existing.exists())))


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _binding(settings: Settings, user_id: UUID, session_handle: str) -> str:
    return _digest(
        f"{user_id}|{session_handle}|{settings.discord_app_id}|{settings.discord_oauth_redirect_uri}"
    )


def start(db: Session, settings: Settings, user_id: UUID, session_handle: str) -> str:
    """Replace any outstanding request for this account and return the fixed Discord URL."""
    state = token_urlsafe(32)
    values = {
        "digest": _digest(state),
        "user_id": user_id,
        "session_digest": _binding(settings, user_id, session_handle),
        "expires_at": timeutil.now() + STATE_TTL,
        "verified_discord_id": None,
    }
    db.execute(
        insert(DiscordOAuthRequest)
        .values(**values)
        .on_conflict_do_update(index_elements=["user_id"], set_=values)
    )
    return "https://discord.com/oauth2/authorize?" + urlencode(
        {
            "client_id": settings.discord_app_id,
            "redirect_uri": settings.discord_oauth_redirect_uri,
            "response_type": "code",
            "scope": "identify",
            "state": state,
        }
    )


def consume(
    db: Session, settings: Settings, user_id: UUID, session_handle: str, state: str
) -> bool:
    """Remove unused state atomically before sending a code to Discord."""
    if len(state) != 43 or not state.isascii():
        return False
    return (
        db.execute(
            delete(DiscordOAuthRequest)
            .where(
                DiscordOAuthRequest.digest == _digest(state),
                DiscordOAuthRequest.user_id == user_id,
                DiscordOAuthRequest.session_digest == _binding(settings, user_id, session_handle),
                DiscordOAuthRequest.expires_at > timeutil.now(),
                DiscordOAuthRequest.verified_discord_id.is_(None),
            )
            .returning(DiscordOAuthRequest.user_id)
        ).scalar_one_or_none()
        is not None
    )


def identify(client: DiscordClient, settings: Settings, code: str) -> dict | None:
    if not code or len(code) > 512:
        return None
    result = client.request(
        "POST",
        "/oauth2/token",
        bot=False,
        form={
            "grant_type": "authorization_code",
            "client_id": settings.discord_app_id,
            "client_secret": settings.discord_client_secret.get_secret_value(),
            "redirect_uri": settings.discord_oauth_redirect_uri,
            "code": code,
        },
    )
    token = result.body.get("access_token")
    if result.status != 200 or not isinstance(token, str) or not 0 < len(token) <= 4096:
        return None
    if result.body.get("iss", "https://discord.com") != "https://discord.com":
        return None
    identity = client.request("GET", "/users/@me", bot=False, bearer=token)
    if identity.status != 200 or not snowflake(identity.body.get("id")):
        return None
    return identity.body


def stage_identity(
    db: Session, settings: Settings, user_id: UUID, session_handle: str, discord_id: str
) -> str | None:
    reference = token_urlsafe(32)
    inserted = db.execute(
        insert(DiscordOAuthRequest)
        .values(
            digest=_digest(reference),
            user_id=user_id,
            session_digest=_binding(settings, user_id, session_handle),
            expires_at=timeutil.now() + STATE_TTL,
            verified_discord_id=discord_id,
        )
        .on_conflict_do_nothing()
        .returning(DiscordOAuthRequest.digest)
    ).scalar_one_or_none()
    return reference if inserted else None


def confirm(
    db: Session, settings: Settings, user_id: UUID, session_handle: str, reference: str
) -> ConfirmationResult:
    """Consume the reference and let PostgreSQL enforce exclusivity at insertion."""
    if len(reference) != 43 or not reference.isascii():
        return ConfirmationResult.EXPIRED
    discord_id = db.execute(
        delete(DiscordOAuthRequest)
        .where(
            DiscordOAuthRequest.digest == _digest(reference),
            DiscordOAuthRequest.user_id == user_id,
            DiscordOAuthRequest.session_digest == _binding(settings, user_id, session_handle),
            DiscordOAuthRequest.expires_at > timeutil.now(),
            DiscordOAuthRequest.verified_discord_id.is_not(None),
        )
        .returning(DiscordOAuthRequest.verified_discord_id)
    ).scalar_one_or_none()
    if not discord_id:
        return ConfirmationResult.EXPIRED
    created = db.execute(
        insert(DiscordLink)
        .values(
            user_id=user_id,
            discord_user_id=discord_id,
            app_id=settings.discord_app_id,
            guild_id=settings.discord_guild_id,
            linked_at=timeutil.now(),
        )
        .on_conflict_do_nothing()
        .returning(DiscordLink.id)
    ).scalar_one_or_none()
    return ConfirmationResult.LINKED if created is not None else ConfirmationResult.ALREADY_LINKED


def queue_test(db: Session, link: DiscordLink, source: str) -> str:
    """Job dedupe and cooldown are checked with the owning link locked."""
    if (
        db.scalar(
            select(DiscordDMJob.id).where(
                DiscordDMJob.link_id == link.id,
                DiscordDMJob.source_key == source,
            )
        )
        is not None
    ):
        return "queued"
    now = timeutil.now()
    if link.test_requested_at and link.test_requested_at + TEST_COOLDOWN > now:
        return "cooldown"
    link.test_requested_at = now
    if link.test_result != "ok":
        link.test_result = "queued"
    db.add(
        DiscordDMJob(
            link_id=link.id,
            source_key=source,
            kind="test",
            state="queued",
            due_at=now,
            expires_at=now + STATE_TTL,
            attempts=0,
        )
    )
    return "queued"


def test_attempt_status(db: Session, link: DiscordLink) -> str | None:
    """Read the latest test independently of the last verified delivery capability."""
    job = db.scalar(
        select(DiscordDMJob)
        .where(DiscordDMJob.link_id == link.id, DiscordDMJob.kind == "test")
        .order_by(DiscordDMJob.expires_at.desc(), DiscordDMJob.id.desc())
        .limit(1)
    )
    if job is None or link.test_result == "blocked":
        return link.test_result
    if job.state == "queued":
        return "queued" if job.expires_at > timeutil.now() else "expired"
    if job.state == "sent":
        return "ok"
    return "expired" if job.expires_at <= timeutil.now() else "failed"


def set_consent(db: Session, link: DiscordLink, group: str, enabled: bool) -> bool:
    selected = list(GROUPS) if group == "all" and not enabled else [group]
    if any(kind not in GROUPS for kind in selected) or (enabled and link.test_result != "ok"):
        return False
    for kind in selected:
        field = GROUPS[kind][0]
        if enabled:
            if getattr(link, field) is None:
                setattr(link, field, timeutil.now())
        else:
            setattr(link, field, None)
    if not enabled:
        db.execute(
            update(DiscordDMJob)
            .where(
                DiscordDMJob.link_id == link.id,
                DiscordDMJob.kind.in_(selected),
                DiscordDMJob.state == "queued",
            )
            .values(state="stopped", outcome="consent_revoked")
        )
    return True


def unlink(db: Session, user_id: UUID, link: DiscordLink | None) -> None:
    db.execute(delete(DiscordOAuthRequest).where(DiscordOAuthRequest.user_id == user_id))
    if link is not None:
        db.delete(link)


def purge(db: Session) -> None:
    now = timeutil.now()
    db.execute(delete(DiscordOAuthRequest).where(DiscordOAuthRequest.expires_at <= now))
    db.execute(delete(DiscordDMJob).where(DiscordDMJob.expires_at <= now - timedelta(days=30)))
