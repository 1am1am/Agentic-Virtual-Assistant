"""Pushed Facebook posts (Plan 4B): request checks, raw storage and the `process-ingest-queue` job.

Owner: M9 | Layer: L5 | Status: implemented (Plan 4B; needs the Plan 4B CR)
Private to this module: other modules must not import it (public entries: `service.py`).
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md; contract: Planning 05, Plan 4B.

The app never reads Facebook itself (`facebook.com` stays in `unsupported_domains`). An external
worker (`workers/facebook_crawler/`) pushes one post per request:

- `POST /internal/ingest/facebook`, `multipart/form-data`: a `meta` part (JSON) and at most four
  `image0`..`image3` parts, body <= 4 MiB, HMAC-SHA256 of the whole body in `X-Signature`
  (`sha256=<hex>`), key `INGEST_WEBHOOK_SECRET`.
- The request only stores: the post text in `raw_announcements` (status `received`, `source`,
  `source_post_id`, `source_page_id`) and the images in `raw_media`. No LLM call (IO-50).
- Idempotency key `(source, source_post_id)`: a resend answers 200 and stores nothing.

The queue (`process_ingest_queue`, APScheduler) takes one row at a time with
`FOR UPDATE SKIP LOCKED`, marks it `processing` with `claimed_at` and commits before any LLM call,
so two overlapping runs never process the same post. It transcribes the images, appends the text to
the post text, runs the normal pipeline without a submitter (the moderation policy sends the
activity to `pending_review`) and deletes the images whatever the result. A row left in
`processing` longer than `stuck_after` (killed process) goes back to `received`; after
`max_attempts` claims it becomes `failed` for the admin.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import app.modules.extraction.service as _extraction_service
from app.contracts.enums import (
    ConfidenceLevel,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
)
from app.contracts.ingestion import PipelineOutcome
from app.core import timeutil
from app.models.ingestion import RawAnnouncement, RawMedia
from app.modules.ingestion import pipeline as _pipeline
from app.modules.ingestion import poster as _poster
from app.modules.ingestion import poster_images as _poster_images
from app.modules.ingestion.content import (
    TextTooLongError,
    TextTooShortError,
    normalize_and_validate_text,
)
from app.modules.ingestion.content import ValidationError as ContentValidationError

logger = logging.getLogger(__name__)

SOURCE_FACEBOOK = "facebook"
SIGNATURE_HEADER = "X-Signature"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_META_BYTES = 64 * 1024
MAX_IMAGES = 4
MAX_POST_TEXT_CHARS = 20_000
IMAGE_PARTS = tuple(f"image{i}" for i in range(MAX_IMAGES))
_FACEBOOK_HOSTS = ("facebook.com",)
_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "ingestion.yaml"

# Pushed posts need a person: the admin (moderation queue), never the missing submitter. An
# activity under `facebook_queue.min_confidence` (default medium) is dropped: no activity, so it
# never reaches the admin queue nor a recommendation; past events and cancel/postpone notices are
# refused too (no one to confirm them). The raw row keeps the reason in its outcome.

FAILED_TOO_SHORT_VI = "Bài đăng không có đủ nội dung chữ để trích xuất hoạt động."
FAILED_ATTEMPTS_VI = "Đã thử xử lý bài đăng này nhiều lần nhưng không thành công."


class IngestRejectedError(Exception):
    """A pushed request that is refused: HTTP `status_code` and a short reason (no user data)."""

    def __init__(self, status_code: int, reason: str) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


# --- signature ---------------------------------------------------------------------------------


def sign_body(body: bytes, secret: str) -> str:
    """[pure] `sha256=<hex>` HMAC of `body`, the format of the crawler's `sender.sign`.

    >>> sign_body(b"abc", "k")
    'sha256=342e519ce0ad6c03a36b98eeb3f1d130db4813b9df4d1160eda488d712dc78ee'
    """
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_signature(body: bytes, header: str | None, secret: str) -> bool:
    """[pure] True only with a non-empty secret and a matching `sha256=<hex>` header.

    The comparison is constant-time (`hmac.compare_digest`).

    >>> verify_signature(b"abc", sign_body(b"abc", "k"), "k")
    True
    >>> verify_signature(b"abc", sign_body(b"abd", "k"), "k"), verify_signature(b"abc", "", "")
    (False, False)
    """
    if not secret or not header:
        return False
    return hmac.compare_digest(sign_body(body, secret), header.strip())


# --- meta ----------------------------------------------------------------------------------------


class FacebookImageRef(BaseModel):
    """One image announced in `meta.images`: its multipart name, SHA-256 and MIME."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    part: Literal["image0", "image1", "image2", "image3"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mime: Literal["image/jpeg", "image/png", "image/webp"]


def _is_facebook_https(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(
        host == h or host.endswith("." + h) for h in _FACEBOOK_HOSTS
    )


class FacebookPostMeta(BaseModel):
    """The `meta` part of a pushed post (Planning 05, Plan 4B §4). Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    source: Literal["facebook"]
    page_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._-]+$")
    page_name: str | None = Field(default=None, max_length=300)
    post_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$")
    post_url: str | None = Field(default=None, max_length=2000)
    posted_at: datetime | None = None
    text: str = Field(default="", max_length=MAX_POST_TEXT_CHARS)
    images: list[FacebookImageRef] = Field(default_factory=list, max_length=MAX_IMAGES)
    crawled_at: datetime | None = None

    @field_validator("post_url")
    @classmethod
    def _post_url_on_facebook(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not _is_facebook_https(value):
            raise ValueError("post_url must be an https facebook.com link")
        return value

    @field_validator("posted_at", "crawled_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("timestamps must carry a UTC offset")
        return value

    @model_validator(mode="after")
    def _content_and_parts(self) -> FacebookPostMeta:
        names = [img.part for img in self.images]
        if len(set(names)) != len(names):
            raise ValueError("image parts must be distinct")
        if not self.text and not self.images:
            raise ValueError("a post needs text or at least one image")
        return self


@dataclass(frozen=True)
class IncomingImage:
    """A checked image of the request, in the order of `meta.images`."""

    position: int
    mime: str
    sha256: str
    data: bytes


@dataclass(frozen=True)
class PushedPost:
    """A fully checked request: the meta and its images."""

    meta: FacebookPostMeta
    images: tuple[IncomingImage, ...]


def parse_multipart(content_type: str, body: bytes) -> dict[str, tuple[bytes, str | None]]:
    """[pure] `{name: (bytes, content-type)}` of a `multipart/form-data` body (stdlib parser).

    Refuses (400) a non-multipart type, a part without a name and a repeated name.

    >>> body = b'--b\\r\\nContent-Disposition: form-data; name="meta"\\r\\n\\r\\n{}\\r\\n--b--\\r\\n'
    >>> parse_multipart("multipart/form-data; boundary=b", body)
    {'meta': (b'{}', None)}
    """
    if not content_type.lower().startswith("multipart/form-data"):
        raise IngestRejectedError(400, "expected multipart/form-data")
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = BytesParser(policy=email_policy.HTTP).parsebytes(head + body)
    if not message.is_multipart():
        raise IngestRejectedError(400, "invalid multipart body")
    parts: dict[str, tuple[bytes, str | None]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not name:
            raise IngestRejectedError(400, "multipart part without a name")
        if name in parts:
            raise IngestRejectedError(400, f"repeated part {name}")
        payload = part.get_payload(decode=True)
        declared = part.get("Content-Type")
        parts[name] = (payload if isinstance(payload, bytes) else b"", declared)
    return parts


def parse_push(content_type: str, body: bytes) -> PushedPost:
    """[pure] Check a signed request body against the Plan 4B contract.

    `meta` must parse; every announced image must be present, match its SHA-256, have real image
    magic bytes equal to the announced MIME and fit the poster limits; no other part is allowed.
    Errors are `IngestRejectedError(400, reason)`.
    """
    if len(body) > MAX_BODY_BYTES:
        raise IngestRejectedError(413, "body larger than 4 MiB")
    parts = parse_multipart(content_type, body)
    meta_part = parts.pop("meta", None)
    if meta_part is None:
        raise IngestRejectedError(400, "missing meta part")
    if len(meta_part[0]) > MAX_META_BYTES:
        raise IngestRejectedError(400, "meta part too large")
    try:
        raw_meta = json.loads(meta_part[0].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise IngestRejectedError(400, "meta is not valid JSON") from None
    meta = _validate_meta(raw_meta)
    return PushedPost(meta=meta, images=_check_images(meta, {k: v[0] for k, v in parts.items()}))


def _validate_meta(raw_meta: object) -> FacebookPostMeta:
    try:
        return FacebookPostMeta.model_validate(raw_meta)
    except ValidationError as exc:
        fields = sorted({".".join(str(x) for x in err["loc"]) or "meta" for err in exc.errors()})
        raise IngestRejectedError(400, "invalid meta: " + ", ".join(fields)) from None


def _check_images(meta: FacebookPostMeta, parts: Mapping[str, bytes]) -> tuple[IncomingImage, ...]:
    """Every announced image present, same SHA-256, real magic bytes = announced MIME; no extra."""
    announced = {img.part for img in meta.images}
    extra = sorted(set(parts) - announced)
    if extra:
        raise IngestRejectedError(400, "unexpected parts: " + ", ".join(extra))
    images: list[IncomingImage] = []
    for position, ref in enumerate(meta.images):
        data = parts.get(ref.part)
        if data is None:
            raise IngestRejectedError(400, f"missing part {ref.part}")
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise IngestRejectedError(400, f"sha256 mismatch for {ref.part}")
        if _poster.detect_image_mime(data) != ref.mime:
            raise IngestRejectedError(400, f"{ref.part} is not a {ref.mime} image")
        images.append(IncomingImage(position, ref.mime, ref.sha256, data))
    if sum(len(i.data) for i in images) > MAX_BODY_BYTES:
        raise IngestRejectedError(413, "images larger than 4 MiB in total")
    return tuple(images)


def parse_local_post(raw_meta: object, files: list[bytes]) -> PushedPost:
    """[pure] CLI 3b: a `posts.jsonl` meta and its image files (in `meta.images` order).

    Same checks as a webhook request, without the signature (the files are already on the server).
    """
    meta = _validate_meta(raw_meta)
    if len(files) != len(meta.images):
        raise IngestRejectedError(400, "image files do not match meta.images")
    return PushedPost(
        meta=meta,
        images=_check_images(
            meta, {ref.part: data for ref, data in zip(meta.images, files, strict=True)}
        ),
    )


# --- storage (request side) --------------------------------------------------------------------


def reference_date_for(meta: FacebookPostMeta, today: date) -> date:
    """[pure] Local date of `posted_at`, else of `crawled_at`, else `today`.

    >>> from datetime import UTC
    >>> m = FacebookPostMeta(source="facebook", page_id="p", post_id="1", text="x",
    ...     posted_at=datetime(2026, 12, 7, 18, 30, tzinfo=UTC))
    >>> reference_date_for(m, date(2026, 12, 1))
    datetime.date(2026, 12, 8)
    """
    moment = meta.posted_at or meta.crawled_at
    return timeutil.to_local(moment).date() if moment is not None else today


def find_existing(db: Session, source: str, post_id: str) -> UUID | None:
    """[db] Id of the raw row already stored for `(source, post_id)`, if any."""
    return db.scalar(
        select(RawAnnouncement.id).where(
            RawAnnouncement.source == source, RawAnnouncement.source_post_id == post_id
        )
    )


def store_post(db: Session, post: PushedPost, *, today: date) -> tuple[UUID, bool]:
    """[db, no commit] Save a checked post as a raw row + its images; `(raw_id, created)`.

    A post already stored returns its id and `created=False` (idempotency, Plan 4B §5). The text is
    kept as sent (only stripped); the queue cleans it with the images' text before extraction.
    The caller commits; a concurrent insert of the same post fails on the unique index and the
    caller answers like a duplicate.
    """
    meta = post.meta
    existing = find_existing(db, SOURCE_FACEBOOK, meta.post_id)
    if existing is not None:
        return existing, False
    row = RawAnnouncement(
        id=uuid4(),
        input_type=InputType.TEXT.value,
        submitted_by=None,
        url=meta.post_url,
        raw_text=meta.text or None,
        content_hash=None,
        reference_date=reference_date_for(meta, today),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
        source=SOURCE_FACEBOOK,
        source_post_id=meta.post_id,
        source_page_id=meta.page_id,
        claimed_at=None,
        attempts=0,
    )
    db.add(row)
    db.flush()
    for image in post.images:
        db.add(
            RawMedia(
                id=uuid4(),
                raw_announcement_id=row.id,
                position=image.position,
                mime=image.mime,
                sha256=image.sha256,
                data=image.data,
            )
        )
    db.flush()
    return row.id, True


# --- queue ---------------------------------------------------------------------------------------


class QueueConfig(BaseModel):
    """`facebook_queue` section of `data/config/ingestion.yaml`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    interval_minutes: int = Field(default=2, ge=1, le=60)
    max_items: int = Field(default=3, ge=1, le=20)
    time_budget_s: float = Field(default=90.0, gt=0, le=600)
    stuck_after_minutes: int = Field(default=10, ge=1, le=120)
    max_attempts: int = Field(default=3, ge=1, le=10)
    min_confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM

    def review_policy(self) -> _pipeline.AutoPublishPolicy:
        """The pipeline rule for pushed posts: drop activities under `min_confidence`."""
        return _pipeline.AutoPublishPolicy(min_confidence=self.min_confidence)


def load_queue_config(path: Path | None = None) -> QueueConfig:
    """Read `facebook_queue` from `data/config/ingestion.yaml`; defaults when the section is absent."""
    target = path or _CONFIG_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) if target.exists() else None
    section = raw.get("facebook_queue") if isinstance(raw, Mapping) else None
    return QueueConfig.model_validate(section or {})


def combine_text(post_text: str | None, images_text: str | None) -> str:
    """[pure] Post text, then the text read on its images, separated by a blank line.

    >>> combine_text("Bài đăng", "Chữ trên ảnh")
    'Bài đăng\\n\\nChữ trên ảnh'
    >>> combine_text(None, "Chỉ có ảnh"), combine_text("Chỉ có chữ", None)
    ('Chỉ có ảnh', 'Chỉ có chữ')
    """
    return "\n\n".join(t.strip() for t in (post_text, images_text) if t and t.strip())


def clean_post_text(post_text: str | None, images_text: str | None) -> tuple[str, str] | None:
    """[pure] `(text, sha256)` to extract from, or None when the post has too little text.

    The post text comes first and is never cut (Plan 4B): when post + image text is over the
    length limit, the image text is dropped and the post text alone is used.
    """
    for candidate in (combine_text(post_text, images_text), combine_text(post_text, None)):
        try:
            return normalize_and_validate_text(candidate)
        except TextTooLongError:
            continue
        except (TextTooShortError, ContentValidationError):
            return None
    return None


def _fail(row: RawAnnouncement, message_vi: str) -> None:
    row.status = RawStatus.FAILED.value
    row.claimed_at = None
    row.outcome = [
        PipelineOutcome(
            kind=PipelineOutcomeKind.FAILED, activity_id=None, message_vi=message_vi
        ).model_dump(mode="json")
    ]


def _delete_media(db: Session, raw_id: UUID) -> None:
    db.execute(delete(RawMedia).where(RawMedia.raw_announcement_id == raw_id))


def reclaim_stuck(db: Session, now: datetime, config: QueueConfig) -> int:
    """[db, no commit] Return rows stuck in `processing` to `received` (or `failed` past the limit).

    A row is stuck when its run was killed: `claimed_at` older than `stuck_after_minutes`. Rows of
    another live run are skipped (`SKIP LOCKED`). Returns the number of rows changed.
    """
    cutoff = now - timedelta(minutes=config.stuck_after_minutes)
    rows = db.scalars(
        select(RawAnnouncement)
        .where(
            RawAnnouncement.source.is_not(None),
            RawAnnouncement.status == RawStatus.PROCESSING.value,
            RawAnnouncement.claimed_at < cutoff,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for row in rows:
        if row.attempts >= config.max_attempts:
            _fail(row, FAILED_ATTEMPTS_VI)
            _delete_media(db, row.id)
        else:
            row.status = RawStatus.RECEIVED.value
            row.claimed_at = None
    db.flush()
    return len(rows)


def claim_next(db: Session, now: datetime, *, exclude: Collection[UUID] = ()) -> UUID | None:
    """[db, no commit] Take the oldest waiting pushed row: `processing`, `claimed_at`, attempts+1.

    `FOR UPDATE SKIP LOCKED`: a row locked by another run is skipped, so two overlapping runs never
    take the same post. `exclude` lists the rows this run already took: a post released after a
    transient failure waits for the next run instead of burning its attempts in one run. The caller
    commits before any LLM call.
    """
    conditions = [
        RawAnnouncement.source.is_not(None),
        RawAnnouncement.status == RawStatus.RECEIVED.value,
    ]
    if exclude:
        conditions.append(RawAnnouncement.id.not_in(list(exclude)))
    row = db.scalars(
        select(RawAnnouncement)
        .where(*conditions)
        .order_by(RawAnnouncement.created_at, RawAnnouncement.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        return None
    row.status = RawStatus.PROCESSING.value
    row.claimed_at = now
    row.attempts += 1
    db.flush()
    return row.id


Transcriber = Callable[[list[tuple[bytes, str]]], str | None]


def _release_for_retry(db: Session, raw_id: UUID, config: QueueConfig) -> None:
    """[db, no commit] After a transient failure: back to `received`, or `failed` past the limit."""
    row = db.get(RawAnnouncement, raw_id)
    if row is None or row.status != RawStatus.PROCESSING.value:
        return
    if row.attempts >= config.max_attempts:
        _fail(row, FAILED_ATTEMPTS_VI)
        _delete_media(db, raw_id)
    else:
        row.status = RawStatus.RECEIVED.value
        row.claimed_at = None
    db.flush()


def _is_transient(message: str | None) -> bool:
    """[pure] True when a failed post is worth another attempt (AI busy, unexpected error).

    A failure with any other reason (no activity name, nothing valid to extract) gives the same
    result again, since the AI answer is cached: retrying only burns the attempts (2026-12-12).

    >>> _is_transient("Hệ thống AI đang bận, vui lòng thử lại sau."), _is_transient(None)
    (True, True)
    >>> _is_transient("AI nhận ra đây là thông báo hoạt động nhưng không xác định được tên hoạt động.")
    False
    """
    # Read at call time: `pipeline` imports this module's package while it initializes.
    transient = {
        _extraction_service.AI_BUSY_VI,
        _pipeline.EXTRACTION_ERROR_VI,
        _pipeline.SAVE_ERROR_VI,
    }
    return message is None or message in transient


def _first_message(outcome: object) -> str | None:
    """[pure] The Vietnamese message of the first pipeline outcome, for a log line.

    >>> _first_message([{"kind": "failed", "message_vi": "Hệ thống AI đang bận."}])
    'Hệ thống AI đang bận.'
    >>> _first_message([]) is None, _first_message(None) is None
    (True, True)
    """
    if isinstance(outcome, list) and outcome and isinstance(outcome[0], dict):
        message = outcome[0].get("message_vi")
        return str(message) if message else None
    return None


def process_claimed(
    db: Session, raw_id: UUID, *, transcribe: Transcriber, config: QueueConfig
) -> bool:
    """[db, LLM, no commit] Process one claimed row; True when it left the queue for good.

    False means a transient failure (LLM error, failed extraction): the caller rolls back and calls
    `_release_for_retry` in a fresh transaction, so the images stay for the next attempt.
    On success or a final failure the images are deleted in the same transaction.
    """
    row = db.get(RawAnnouncement, raw_id)
    if row is None or row.status != RawStatus.PROCESSING.value:
        return True
    media = db.scalars(
        select(RawMedia).where(RawMedia.raw_announcement_id == raw_id).order_by(RawMedia.position)
    ).all()
    images_text: str | None = None
    if media:
        try:
            images_text = transcribe([(m.data, m.mime) for m in media])
        except Exception as exc:  # LLM busy, quota, invalid answer: try again later (IO-19)
            logger.error("facebook queue transcription failed: %s", type(exc).__name__)
            return False
    cleaned = clean_post_text(row.raw_text, images_text)
    if cleaned is None:  # nothing (or nothing valid) to extract: final
        _fail(row, FAILED_TOO_SHORT_VI)
        _delete_media(db, raw_id)
        db.flush()
        return True
    text, digest = cleaned
    # Write-once for pushed rows (CR Plan 4B): the queue sets the cleaned text before extraction.
    row.raw_text = text
    row.content_hash = digest
    db.flush()
    _pipeline.process_raw_announcement_in_session(db, raw_id, auto_publish=config.review_policy())
    reason = _first_message(row.outcome)
    if row.status == RawStatus.FAILED.value and not _is_transient(reason):
        logger.warning(
            "facebook queue item failed for good: post=%s attempt=%s prompt=%s reason=%s",
            row.source_post_id,
            row.attempts,
            row.extraction_prompt_version,
            reason,
        )
        row.claimed_at = None
        _delete_media(db, raw_id)
        db.flush()
        return True
    if row.status != RawStatus.DONE.value:
        # The caller rolls this transaction back (outcome and extraction run included), so the
        # reason would be lost: log it, without post text (2026-12-12, three posts failed silently).
        logger.warning(
            "facebook queue item not finished: post=%s attempt=%s status=%s prompt=%s reason=%s",
            row.source_post_id,
            row.attempts,
            row.status,
            row.extraction_prompt_version,
            reason,
        )
        return False
    row.claimed_at = None
    _delete_media(db, raw_id)
    db.flush()
    return True


def process_ingest_queue(
    session_factory: Callable[[], Session],
    *,
    config: QueueConfig | None = None,
    transcribe: Transcriber | None = None,
    now: Callable[[], datetime] = timeutil.now,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """[db, LLM, commits] One run of `process-ingest-queue`; returns the number of posts finished.

    1. Reclaim stuck rows (own transaction).
    2. Up to `max_items` times, while the run is inside `time_budget_s`: claim one row and commit,
       then process it in a new transaction; a transient failure rolls back and releases the row,
       which the same run never takes again (retries are at least one run apart).
    Never raises for one bad post (IO-19).
    """
    cfg = config or load_queue_config()
    read_images = transcribe or _poster_images.transcribe_images
    started = clock()
    with session_factory() as db:
        reclaim_stuck(db, now(), cfg)
        db.commit()
    finished = 0
    taken: set[UUID] = set()
    for _ in range(cfg.max_items):
        if clock() - started >= cfg.time_budget_s:
            break
        with session_factory() as db:
            raw_id = claim_next(db, now(), exclude=taken)
            db.commit()
        if raw_id is None:
            break
        taken.add(raw_id)
        with session_factory() as db:
            try:
                done = process_claimed(db, raw_id, transcribe=read_images, config=cfg)
            except Exception as exc:
                logger.error("facebook queue item failed: %s", type(exc).__name__)
                done = False
            if done:
                db.commit()
                finished += 1
                continue
            db.rollback()
            _release_for_retry(db, raw_id, cfg)
            db.commit()
    return finished


# --- admin page: crawled activities (/admin/crawler) ---------------------------------------------


@dataclass(frozen=True)
class CrawledActivityRef:
    """One activity that came from a pushed post: the newest post that produced or merged into it."""

    activity_id: UUID
    page_id: str | None
    post_url: str | None
    received_at: datetime


def crawled_activity_refs(db: Session, *, limit: int = 100) -> list[CrawledActivityRef]:
    """[db] Activities made from pushed posts, newest post first, one entry per activity.

    Only outcomes that carry an activity count: posts that were not an activity, were dropped
    (`min_confidence`, past event, notice) or failed are left out (they have no `activity_id`).
    """
    rows = db.scalars(
        select(RawAnnouncement)
        .where(
            RawAnnouncement.source.is_not(None),
            RawAnnouncement.status == RawStatus.DONE.value,
        )
        .order_by(RawAnnouncement.created_at.desc(), RawAnnouncement.id)
        .limit(limit * 4)
    ).all()
    refs: list[CrawledActivityRef] = []
    seen: set[UUID] = set()
    for row in rows:
        for outcome in row.outcome or []:
            raw_activity_id = outcome.get("activity_id") if isinstance(outcome, dict) else None
            if not raw_activity_id:
                continue
            activity_id = UUID(str(raw_activity_id))
            if activity_id in seen:
                continue
            seen.add(activity_id)
            refs.append(
                CrawledActivityRef(activity_id, row.source_page_id, row.url, row.created_at)
            )
            if len(refs) >= limit:
                return refs
    return refs
