"""Collect delivered web notifications and dispatch consented, time-bounded DMs."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    NotificationType,
    ParticipationStatus,
    RevisionReason,
)
from app.core import timeutil
from app.core.accounts import account_is_active
from app.core.errors import NotFoundError
from app.models.discord import DiscordDMJob, DiscordLink
from app.modules.catalog import service as catalog
from app.modules.discord import links
from app.modules.discord.client import DiscordClient, Result
from app.modules.discord.feed import CLAIM_TTL, MAX_ATTEMPTS, NONCE_WINDOW, SCHEDULE_FIELDS
from app.modules.discord.rendering import activity_embed, message, safe_text
from app.modules.discord.security import snowflake
from app.modules.notifications import service as notifications
from app.modules.tracker import service as tracker

logger = logging.getLogger(__name__)
LOOKBACK = timedelta(hours=24)
DM_RECIPIENT_REJECTION_CODES = (50007, 50278)
KINDS = {
    NotificationType.ACTIVITY_CHANGED: "changes",
    NotificationType.REMINDER_START: "reminders",
    NotificationType.REMINDER_DEADLINE: "reminders",
}
CHANGE_LABELS = {
    ActivityField.START: "Giờ bắt đầu",
    ActivityField.END: "Giờ kết thúc",
    ActivityField.SESSIONS: "Các buổi",
    ActivityField.LOCATION: "Địa điểm",
    ActivityField.FORMAT: "Hình thức",
    ActivityField.REGISTRATION_DEADLINE: "Hạn đăng ký",
    ActivityField.REGISTRATION_URL: "Link đăng ký",
    ActivityField.EXPLICIT_DRL: "Điểm rèn luyện",
}


def _eligible(link: DiscordLink, row: notifications.DeliveredNotification, kind: str) -> bool:
    since = getattr(link, links.GROUPS[kind][0])
    if since is None or link.test_result != "ok" or link.test_result_at is None:
        return False
    # due_at is the actual event time for change notices, the scheduled slot for reminders.
    return (
        row.delivered_at >= max(since, link.test_result_at)
        and row.notification.due_at >= since
        and row.delivered_at + LOOKBACK > timeutil.now()
    )


def collect(db: Session, settings: Settings) -> None:
    """Walk the bounded lookback by owner and by stable delivery cursor, cycling for late commits."""
    now = timeutil.now()
    query = (
        select(DiscordLink)
        .where(
            *links.target(settings),
            DiscordLink.test_result == "ok",
            or_(DiscordLink.changes_since.is_not(None), DiscordLink.reminders_since.is_not(None)),
        )
        .order_by(DiscordLink.scanned_at.asc().nulls_first(), DiscordLink.id)
        .limit(10)
        .with_for_update(skip_locked=True)
    )
    for link in db.scalars(query):
        link.scanned_at = now
        if not account_is_active(db, link.user_id):
            continue
        after = None
        if link.scan_delivered_at and link.scan_notification_id:
            after = (link.scan_delivered_at, link.scan_notification_id)
        rows = notifications.page_delivered_notifications(
            db, link.user_id, since=now - LOOKBACK, after=after, limit=50
        )
        for row in rows:
            notification = row.notification
            kind = KINDS.get(notification.type)
            if kind is None or not _eligible(link, row, kind):
                continue
            db.execute(
                insert(DiscordDMJob)
                .values(
                    id=uuid4(),
                    link_id=link.id,
                    source_key=f"notification:{notification.id}",
                    kind=kind,
                    notification_id=notification.id,
                    state="queued",
                    due_at=now,
                    expires_at=row.delivered_at + LOOKBACK,
                    attempts=0,
                )
                .on_conflict_do_nothing(index_elements=["link_id", "source_key"])
            )
        if len(rows) == 50:
            link.scan_delivered_at = rows[-1].delivered_at
            link.scan_notification_id = rows[-1].notification.id
        else:
            link.scan_delivered_at = link.scan_notification_id = None


def _notification_payload(
    db: Session, settings: Settings, link: DiscordLink, job: DiscordDMJob
) -> dict | None:
    if not job.notification_id:
        return None
    row = notifications.get_delivered_notification(db, link.user_id, job.notification_id)
    if row is None or not _eligible(link, row, job.kind):
        return None
    notification = row.notification
    if not notification.activity_id or KINDS.get(notification.type) != job.kind:
        return None
    if job.kind == "changes" and notifications.is_catalog_removal(notification.payload.changes):
        # The public activity and its revisions are deliberately inaccessible now.
        # Use only the owner's delivered notice and check the participation again.
        if (
            not notification.payload.revision_id
            or link.user_id
            not in tracker.list_tracker_user_ids(
                db,
                notification.activity_id,
                [ParticipationStatus.PLANNED, ParticipationStatus.REGISTERED],
            )
        ):
            return None
        return message(
            f"{safe_text(notification.title_vi, 230)}\n{safe_text(notification.message_vi, 550)}\n"
            f"{settings.public_base_url.rstrip('/')}/notifications#notice-{notification.id}"
        )
    try:
        activity = catalog.get_activity(db, notification.activity_id, viewer_user_id=None)
        if job.kind == "changes":
            if notification.payload.revision_id is None:
                return None
            revisions = catalog.recent_public_revisions(db, activity.id)
            revision = next(
                (rev for rev in revisions if rev.id == notification.payload.revision_id), None
            )
            if revision is None and len(revisions) == 50:
                revision = next(
                    (
                        rev
                        for rev in catalog.list_revisions(db, activity.id)
                        if rev.id == notification.payload.revision_id
                    ),
                    None,
                )
            if revision is None:
                return None
            cancelled = revision.reason == RevisionReason.CANCELLATION
            if activity.status != (
                ActivityStatus.CANCELLED if cancelled else ActivityStatus.PUBLISHED
            ):
                return None
            fields = [c.field for c in revision.changes if c.field in CHANGE_LABELS]
            if not cancelled and not fields:
                return None
            header = (
                "Đã hủy"
                if cancelled
                else "Đã đổi lịch"
                if SCHEDULE_FIELDS.intersection(fields)
                else "Đã cập nhật"
            )
            embed = activity_embed(
                activity, settings.public_base_url, location=activity.location_text, notice=header
            )
            if not cancelled:
                labels = ", ".join(dict.fromkeys(CHANGE_LABELS[field] for field in fields))
                embed["description"] = (
                    f"Đã cập nhật: {safe_text(labels, 250)}. Thẻ hiển thị thông tin hiện tại. "
                    "Mở tiêu đề để xem trên CampusQuest."
                )
            return message("", embeds=[embed])
        expiry = tracker.current_reminder_expiry(db, link.user_id, activity, notification)
        if expiry is None or expiry <= timeutil.now():
            return None
        local = timeutil.to_local(expiry)
        label = (
            "Hạn đăng ký" if notification.type == NotificationType.REMINDER_DEADLINE else "Bắt đầu"
        )
        embed = activity_embed(activity, settings.public_base_url)
        if notification.type == NotificationType.REMINDER_START:
            embed["fields"][0]["value"] = f"{local:%d/%m/%Y %H:%M}"
        return message(f"{label} lúc {local:%H:%M %d/%m/%Y}.", embeds=[embed])
    except NotFoundError:
        return None


@dataclass(frozen=True)
class DMWork:
    job_id: UUID
    link_id: UUID
    claim: UUID
    discord_id: str


def _set_terminal(link: DiscordLink, job: DiscordDMJob, state: str, outcome: str) -> None:
    job.state, job.outcome = state, outcome
    job.claim = job.lease_until = None
    if outcome == "blocked" or (job.kind == "test" and link.test_result != "ok"):
        link.test_result = outcome if outcome in {"ok", "blocked"} else "failed"
        link.test_result_at = timeutil.now()


def _active_payload(
    db: Session, settings: Settings, link: DiscordLink, job: DiscordDMJob
) -> dict | None:
    if job.expires_at <= timeutil.now() or not account_is_active(db, link.user_id):
        return None
    if job.kind == "test":
        return message(
            "Bạn đã nhận được tin nhắn thử từ CampusQuest. Hãy quay lại cài đặt để chọn loại thông báo."
        )
    return _notification_payload(db, settings, link, job)


def _claim(db: Session, settings: Settings) -> tuple[bool, DMWork | None]:
    now = timeutil.now()
    # Lock parent before child consistently with consent changes and unlink.
    candidates = (
        select(DiscordDMJob.id, DiscordDMJob.link_id)
        .join(DiscordLink)
        .where(
            *links.target(settings),
            DiscordDMJob.state == "queued",
            DiscordDMJob.due_at <= now,
            or_(DiscordDMJob.lease_until.is_(None), DiscordDMJob.lease_until <= now),
        )
        .order_by(DiscordDMJob.due_at, DiscordDMJob.id)
        .limit(1)
    )
    pair = db.execute(candidates).first()
    if pair is None:
        return False, None
    link = db.get(DiscordLink, pair.link_id, with_for_update=True)
    job = db.get(DiscordDMJob, pair.id, with_for_update=True)
    if not link or not job or job.state != "queued" or (job.lease_until and job.lease_until > now):
        return True, None
    if job.first_send_at and now - job.first_send_at >= NONCE_WINDOW:
        _set_terminal(link, job, "stopped", "unknown_send")
        return True, None
    if _active_payload(db, settings, link, job) is None:
        _set_terminal(link, job, "stopped", "ineligible")
        return True, None
    job.claim, job.lease_until = uuid4(), now + CLAIM_TTL
    job.attempts += 1
    return True, DMWork(job.id, link.id, job.claim, link.discord_user_id)


def _owned(db: Session, work: DMWork) -> tuple[DiscordLink, DiscordDMJob] | None:
    link = db.get(DiscordLink, work.link_id, with_for_update=True)
    job = db.get(DiscordDMJob, work.job_id, with_for_update=True)
    if not link or not job or job.claim != work.claim or job.state != "queued":
        return None
    return link, job


def _prepare_send(db: Session, settings: Settings, work: DMWork) -> tuple[dict, bool] | None:
    owned = _owned(db, work)
    if owned is None:
        return None
    link, job = owned
    payload = _active_payload(db, settings, link, job)
    if payload is None:
        _set_terminal(link, job, "stopped", "ineligible")
        return None
    first = job.first_send_at is None
    if first:
        job.first_send_at = timeutil.now()
    return payload, first


def _record(db: Session, work: DMWork, result: Result, *, stage: str, first: bool = False) -> None:
    owned = _owned(db, work)
    if owned is None:
        return
    link, job = owned
    if stage == "send" and 200 <= result.status < 300 and snowflake(result.body.get("id")):
        _set_terminal(link, job, "sent", "ok")
        return
    # A dropped response may have created a message. A first explicit rate limit did not.
    if result.status == 429:
        if first:
            job.first_send_at = None
        job.attempts -= 1
        job.claim = job.lease_until = None
        job.due_at = timeutil.now() + timedelta(seconds=max(1, result.retry_after or 5))
        job.outcome = "rate_limited"
        return
    provider_code = result.body.get("code")
    if (stage == "membership" and result.status == 404 and provider_code == 10007) or (
        result.status == 403 and provider_code in DM_RECIPIENT_REJECTION_CODES
    ):
        _set_terminal(link, job, "stopped", "blocked")
        return
    job.claim = job.lease_until = None
    transient = result.status == 0 or result.status >= 500 or 200 <= result.status < 300
    if transient and job.attempts < MAX_ATTEMPTS:
        delay = max(5, min(86400, result.retry_after or 0), 2**job.attempts)
        job.due_at = timeutil.now() + timedelta(seconds=delay)
        job.outcome = "temporary"
    else:
        _set_terminal(link, job, "stopped", f"http_{result.status}")
        logger.info(
            "Discord DM ended (ref=%s stage=%s status=%s provider_code=%s)",
            job.id,
            stage,
            result.status,
            provider_code if type(provider_code) is int else None,
        )


def dispatch(
    factory: sessionmaker[Session], settings: Settings, client: DiscordClient, *, limit: int = 10
) -> int:
    """Check mutual guild membership, then recheck eligibility before every message send."""
    if not links.dm_ready(settings) or client.bot_paused():
        return 0
    with factory.begin() as db:
        collect(db, settings)
    sent = 0
    for _ in range(limit):
        with factory.begin() as db:
            found, work = _claim(db, settings)
        if not found:
            break
        if work is None:
            continue
        stage, first = "membership", False
        result = client.request(
            "GET", f"/guilds/{settings.discord_guild_id}/members/{work.discord_id}"
        )
        if result.status == 200:
            stage = "channel"
            result = client.request(
                "POST", "/users/@me/channels", {"recipient_id": work.discord_id}
            )
            channel = result.body.get("id")
            if 200 <= result.status < 300 and snowflake(channel):
                with factory.begin() as db:
                    prepared = _prepare_send(db, settings, work)
                if prepared is None:
                    continue
                payload, first = prepared
                stage = "send"
                nonce = work.job_id.hex[:24]
                result = client.send(channel, payload, nonce)
                sent += 1
        with factory.begin() as db:
            _record(db, work, result, stage=stage, first=first)
        if (
            result.status == 401
            or (result.status == 429 and client.bot_paused())
            or (
                result.status == 403 and result.body.get("code") not in DM_RECIPIENT_REJECTION_CODES
            )
        ):
            break
    return sent
