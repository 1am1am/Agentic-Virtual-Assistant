"""Source-link monitor and auto-publish of public HCMUS articles (ING-03, options C and B).

Owner: M9 | Layer: L5 | Status: implemented (ING-03, written by M3 with M9's agreement)
Private to this module: only `ingestion/web.py` and `ingestion/jobs.py` use it.
Proposals: reports/proposals/2026-11-26_ING-03_tu_dong_lay_thong_bao.md (option C) and
reports/proposals/2026-11-26_tu_dong_dang_theo_muc_tu_tin.md (option B, team decision 27/11).

At each hour of `run_at_hours` (Vietnam time) the app reads each enabled listing page of `data/config/sources.yaml` once
(through `fetcher.download_page`: SSRF guard, robots.txt, size and redirect limits) and keeps the
newest article links in memory. `/sources` lists them; a student can send one with the normal URL
submission and becomes its submitter.

Option B (`auto_publish`): after a check, at most `max_per_run` article pages that nobody has sent
yet are fetched (`fetcher.fetch_url`, same guards) and run through the normal pipeline without a
submitter. Python publishes an activity when its confidence is at least `min_confidence`, and it is
not a past event or a cancel/postpone notice (`pipeline.auto_publish_refusal_vi`). Everything else
stays unpublished. `/sources` hides a link the app read and judged not an activity, a past event
or not reliable enough (`LinkState.hidden`); a cancel/postpone notice or a page it could not read
stays open, so a student can still send it.

The links live in this process only (no table: docs/02 is unchanged). The app runs on one
laptop with one process, and the start-up job fills the list again after a restart.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.enums import (
    ConfidenceLevel,
    FetchStatus,
    InputType,
    PipelineOutcomeKind,
    RawStatus,
)
from app.contracts.ingestion import FetchResult, PipelineOutcome
from app.core.errors import ValidationError as AppValidationError
from app.core.urls import canonicalize_url
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import pipeline as _pipeline
from app.modules.ingestion.content import compute_content_hash, current_utc_now, local_today_date
from app.modules.ingestion.fetcher import DownloadedPage, download_page, fetch_url

logger = logging.getLogger(__name__)

_SOURCES_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "sources.yaml"
_SCHOOL_DOMAIN = "hcmus.edu.vn"
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml", ""})

NO_LINKS_VI = "Không tìm thấy bài viết nào trên trang nguồn; có thể trang đã đổi giao diện."
FAILED_VI = "Không đọc được trang nguồn lúc này."


class SourceConfig(BaseModel):
    """One listing page of `data/config/sources.yaml`."""

    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    listing_url: str
    link_pattern: str
    container: str | None = None
    enabled: bool = True

    @field_validator("listing_url")
    @classmethod
    def _school_https_only(cls, value: str) -> str:
        """Only public https pages of the school: never social media or other sites (NG-1)."""
        parts = urllib.parse.urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not (
            host == _SCHOOL_DOMAIN or host.endswith("." + _SCHOOL_DOMAIN)
        ):
            raise ValueError(f"listing_url must be an https page of {_SCHOOL_DOMAIN}: {value}")
        return value

    @field_validator("link_pattern")
    @classmethod
    def _compiles(cls, value: str) -> str:
        re.compile(value)
        return value


class AutoPublishConfig(BaseModel):
    """`auto_publish` of `data/config/sources.yaml` (ING-03 option B). Off unless the file says so."""

    enabled: bool = False
    max_per_run: int = Field(default=10, ge=0)
    min_confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM

    @field_validator("min_confidence")
    @classmethod
    def _never_low(cls, value: ConfidenceLevel) -> ConfidenceLevel:
        """Low confidence is never published without a person (team decision, option B)."""
        if value == ConfidenceLevel.LOW:
            raise ValueError("auto_publish.min_confidence must be high or medium")
        return value


class SourcesConfig(BaseModel):
    """The whole `data/config/sources.yaml`."""

    run_at_hours: list[int] = Field(default_factory=lambda: [7, 13, 19], min_length=1)
    min_delay_seconds: float = Field(default=10, ge=0)
    max_links_per_source: int = Field(default=20, ge=1)
    min_title_chars: int = Field(default=15, ge=1)
    auto_publish: AutoPublishConfig = Field(default_factory=AutoPublishConfig)
    sources: list[SourceConfig] = Field(default_factory=list)

    @field_validator("run_at_hours")
    @classmethod
    def _valid_hours(cls, value: list[int]) -> list[int]:
        """Whole hours of the day in Vietnam time, each once, in order."""
        if any(not 0 <= hour <= 23 for hour in value):
            raise ValueError("run_at_hours must be hours from 0 to 23")
        if len(value) != len(set(value)):
            raise ValueError("run_at_hours must not repeat an hour")
        return sorted(value)

    @model_validator(mode="after")
    def _unique_codes(self) -> SourcesConfig:
        codes = [s.code for s in self.sources]
        if len(codes) != len(set(codes)):
            raise ValueError("source codes must be unique")
        return self


def run_hours_vi(hours: Iterable[int]) -> str:
    """[pure] The check hours as Vietnamese text for `/sources`.

    >>> run_hours_vi([7, 13, 19])
    '7:00, 13:00 và 19:00'
    >>> run_hours_vi([8])
    '8:00'
    """
    labels = [f"{hour}:00" for hour in hours]
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + " và " + labels[-1]


@lru_cache(maxsize=1)
def load_sources_config(path: Path | None = None) -> SourcesConfig:
    """Load and validate `data/config/sources.yaml` (cached)."""
    target = path or _SOURCES_CONFIG_PATH
    with target.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return SourcesConfig.model_validate(raw)


@dataclass(frozen=True)
class SourceLink:
    """An article link found on a listing page: canonical URL, title, and optional thumbnail URL."""

    url: str
    title: str
    image_url: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class SourceSnapshot:
    """The result of the last check of one source. `error_vi` is shown to the student as is."""

    code: str
    name: str
    listing_url: str
    checked_at: datetime
    links: tuple[SourceLink, ...]
    error_vi: str | None


def _clean_title(text: str) -> str:
    return " ".join(text.split())


def _resolve_img_url(tag: object, page_url: str) -> str | None:
    src = None
    for attr in ("src", "data-src", "data-lazy-src"):
        val = tag.get(attr) if hasattr(tag, "get") else None
        if isinstance(val, str) and val.strip():
            src = val.strip()
            break
    if not src or src.startswith("data:"):
        return None
    resolved = urllib.parse.urljoin(page_url, src)
    scheme = urllib.parse.urlsplit(resolved).scheme.lower()
    return resolved if scheme in {"http", "https"} else None


def _anchor_image_url(anchor: object, page_url: str) -> str | None:
    if hasattr(anchor, "find"):
        img = anchor.find("img")
        if img is not None:
            found = _resolve_img_url(img, page_url)
            if found:
                return found
    parent = getattr(anchor, "parent", None)
    for _ in range(2):
        if parent is None or getattr(parent, "name", None) in {"body", "html", "[document]"}:
            break
        if hasattr(parent, "find"):
            img = parent.find("img")
            if img is not None:
                found = _resolve_img_url(img, page_url)
                if found:
                    return found
        parent = getattr(parent, "parent", None)
    return None


def extract_article_links(
    html: str,
    page_url: str,
    *,
    link_pattern: str,
    container: str | None = None,
    min_title_chars: int = 15,
    limit: int = 20,
) -> list[SourceLink]:
    """[pure] Article links of a listing page, in page order, one per canonical URL.

    A link counts when its absolute, canonical URL matches `link_pattern`, it lies inside
    `container` (a CSS selector, when given) and its text has at least `min_title_chars`
    characters (image-only or "Xem thêm" links are skipped; a later link to the same article with a
    real title still counts). At most `limit` links.

    >>> html = '<a href="/tin-tuc/d/hoi-thao-ai">Đăng ký hội thảo AI ngày 3/12</a>'
    >>> html += '<a href="/tin-tuc">Tin tức</a>'
    >>> extract_article_links(html, "https://fit.example.vn/tin-tuc",
    ...                       link_pattern=r"^https://fit\\.example\\.vn/tin-tuc/d/[^/]+$")
    [SourceLink(url='https://fit.example.vn/tin-tuc/d/hoi-thao-ai', title='Đăng ký hội thảo AI ngày 3/12')]
    """
    soup = BeautifulSoup(html, "html.parser")
    roots = soup.select(container) if container else [soup]
    pattern = re.compile(link_pattern)
    found: dict[str, str] = {}
    images_by_url: dict[str, str] = {}
    for root in roots:
        for anchor in root.find_all("a", href=True):
            try:
                url = canonicalize_url(urllib.parse.urljoin(page_url, str(anchor["href"]).strip()))
            except AppValidationError:
                continue
            if not pattern.match(url):
                continue
            if url not in images_by_url:
                img_url = _anchor_image_url(anchor, page_url)
                if img_url:
                    images_by_url[url] = img_url
            if url in found:
                continue
            title = _clean_title(anchor.get_text(" ", strip=True))
            if len(title) < min_title_chars:
                continue
            found[url] = title
            if len(found) >= limit:
                return [SourceLink(u, t, image_url=images_by_url.get(u)) for u, t in found.items()]
    return [SourceLink(u, t, image_url=images_by_url.get(u)) for u, t in found.items()]


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def check_sources(
    now: datetime,
    *,
    config: SourcesConfig | None = None,
    download: Callable[[str], DownloadedPage | FetchResult] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[SourceSnapshot]:
    """[network] Read every enabled listing page once; one snapshot per source, in config order.

    Waits `min_delay_seconds` before a second request to a host already read in this run. A
    failing source never stops the others: its snapshot carries a Vietnamese `error_vi` (the
    fetcher's message, for example the robots.txt refusal) and no links. `download` defaults to
    `fetcher.download_page`, looked up at call time (tests replace it; see tests/conftest.py).
    """
    cfg = config or load_sources_config()
    fetch = download or download_page
    snapshots: list[SourceSnapshot] = []
    hosts_read: set[str] = set()
    for source in cfg.sources:
        if not source.enabled:
            continue
        host = _host(source.listing_url)
        if host in hosts_read and cfg.min_delay_seconds > 0:
            sleep(cfg.min_delay_seconds)
        hosts_read.add(host)
        links: list[SourceLink] = []
        error_vi: str | None = None
        try:
            page = fetch(source.listing_url)
            if isinstance(page, FetchResult):
                error_vi = page.error_vi or FAILED_VI
            elif page.mime_type not in _HTML_TYPES:
                error_vi = FAILED_VI
            else:
                links = extract_article_links(
                    page.body,
                    page.fetched_url or page.final_url,
                    link_pattern=source.link_pattern,
                    container=source.container,
                    min_title_chars=cfg.min_title_chars,
                    limit=cfg.max_links_per_source,
                )
                if not links:
                    error_vi = NO_LINKS_VI
        except Exception as exc:  # one broken page must not stop the run (IO-19)
            logger.error("source %s check failed: %s", source.code, type(exc).__name__)
            error_vi = FAILED_VI
        snapshots.append(
            SourceSnapshot(
                code=source.code,
                name=source.name,
                listing_url=source.listing_url,
                checked_at=now,
                links=tuple(links),
                error_vi=error_vi,
            )
        )
    return snapshots


# --- in-process store -------------------------------------------------------------------------

_lock = threading.Lock()
_latest: dict[str, SourceSnapshot] = {}


def record_snapshots(snapshots: Iterable[SourceSnapshot]) -> None:
    """Keep the newest snapshot per source. A failed check keeps the links of the last good one."""
    with _lock:
        for snap in snapshots:
            previous = _latest.get(snap.code)
            if snap.error_vi and not snap.links and previous is not None and previous.links:
                snap = replace(snap, links=previous.links)
            _latest[snap.code] = snap


def latest_snapshots(config: SourcesConfig | None = None) -> list[SourceSnapshot]:
    """The stored snapshots of the enabled sources, in config order (sources never checked: none)."""
    cfg = config or load_sources_config()
    with _lock:
        return [_latest[s.code] for s in cfg.sources if s.enabled and s.code in _latest]


def clear_snapshots() -> None:
    """Forget every snapshot (tests)."""
    with _lock:
        _latest.clear()


def refresh_sources(
    now: datetime,
    *,
    config: SourcesConfig | None = None,
    download: Callable[[str], DownloadedPage | FetchResult] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """[network] `check_sources` + `record_snapshots`. Returns the number of links found."""
    snapshots = check_sources(now, config=config, download=download, sleep=sleep)
    record_snapshots(snapshots)
    return sum(len(s.links) for s in snapshots)


# --- what happened to each link (for /sources) -------------------------------------------------

_PUBLISHED_KINDS = frozenset(
    {PipelineOutcomeKind.CREATED_PUBLISHED.value, PipelineOutcomeKind.MERGED.value}
)


@dataclass(frozen=True)
class LinkState:
    """What happened to an article link. `kind`:

    - `auto_published`: the app published it without a submitter (`activity_id` set);
    - `sent`: a student sent it (who is never shown);
    - `auto_skipped`: the app read it but did not publish it (`reason_vi`). `hidden` is True when
      every reason is final (not an activity, past event, confidence too low): `/sources` then
      shows no send button. Otherwise (cancel/postpone notice, page not read) a student may send it.

    `activity_id` is the activity the link produced or merged into, when there is one.
    `published` is True when that activity is published now (set by the service, which may read the
    catalog): `/sources` lists only those links as processed (2026-12-10).
    """

    kind: Literal["auto_published", "sent", "auto_skipped"]
    activity_id: UUID | None = None
    reason_vi: str | None = None
    hidden: bool = False
    published: bool = False


_HIDDEN_REFUSALS_VI = (
    _pipeline.AUTO_SKIP_PREFIX_VI + _pipeline.AUTO_SKIP_PAST_VI,
    _pipeline.AUTO_SKIP_PREFIX_VI + _pipeline.AUTO_SKIP_LOW_CONFIDENCE_VI,
)


def _is_final_refusal(outcome: PipelineOutcome) -> bool:
    """[pure] True for an outcome that hides the link: not an activity, past event or low confidence.

    >>> from app.contracts.enums import PipelineOutcomeKind as K
    >>> _is_final_refusal(PipelineOutcome(kind=K.NOT_ACTIVITY, activity_id=None, message_vi="Tổng kết"))
    True
    >>> _is_final_refusal(PipelineOutcome(kind=K.FAILED, activity_id=None,
    ...     message_vi="Không tự đăng: AI chưa đủ tự tin (mức thấp)."))
    True
    >>> _is_final_refusal(PipelineOutcome(kind=K.FAILED, activity_id=None,
    ...     message_vi="Không tự đăng: Thông báo hủy hoặc dời lịch cần người xác nhận."))
    False
    """
    if outcome.kind == PipelineOutcomeKind.NOT_ACTIVITY:
        return True
    message = outcome.message_vi or ""
    return outcome.kind == PipelineOutcomeKind.FAILED and message.startswith(_HIDDEN_REFUSALS_VI)


def _state_of(row: RawAnnouncement) -> LinkState:
    outcomes = [PipelineOutcome.model_validate(o) for o in (row.outcome or [])]
    if row.submitted_by is not None:
        activity_id = next((o.activity_id for o in outcomes if o.activity_id is not None), None)
        return LinkState("sent", activity_id=activity_id)
    for outcome in outcomes:
        if outcome.kind.value in _PUBLISHED_KINDS and outcome.activity_id is not None:
            return LinkState("auto_published", activity_id=outcome.activity_id)
    pending = next(
        (
            o
            for o in outcomes
            if o.kind == PipelineOutcomeKind.PENDING_REVIEW and o.activity_id is not None
        ),
        None,
    )
    if pending is not None:
        return LinkState(
            "auto_skipped",
            activity_id=pending.activity_id,
            reason_vi=pending.message_vi,
            hidden=True,
        )
    reason = next((o.message_vi for o in outcomes if o.message_vi), None) or row.fetch_error
    hidden = bool(outcomes) and all(_is_final_refusal(o) for o in outcomes)
    return LinkState("auto_skipped", reason_vi=reason, hidden=hidden)


_STATE_RANK = {"auto_published": 0, "sent": 1, "auto_skipped": 2}


def link_states(db: Session, urls: Iterable[str]) -> dict[str, LinkState]:
    """[read] State of every URL among `urls` that has a `raw_announcements` row (others: absent).

    One URL can have several rows (the app read it, then a student sent it): "published" wins over
    "sent", which wins over "skipped".
    """
    wanted = sorted(set(urls))
    if not wanted:
        return {}
    rows = db.scalars(select(RawAnnouncement).where(RawAnnouncement.url.in_(wanted)))
    states: dict[str, LinkState] = {}
    for row in rows:
        state = _state_of(row)
        current = states.get(str(row.url))
        if current is None or _STATE_RANK[state.kind] < _STATE_RANK[current.kind]:
            states[str(row.url)] = state
    return states


# --- auto-publish (option B) ---------------------------------------------------------------------


def pick_new_links(
    snapshots: Iterable[SourceSnapshot], known: set[str], limit: int
) -> list[SourceLink]:
    """[pure] Up to `limit` links not in `known`, taking one per source in turn (newest first).

    >>> a = SourceSnapshot("a", "A", "https://a.hcmus.edu.vn", datetime(2026, 1, 1), (
    ...     SourceLink("https://a/1", "Bài A1"), SourceLink("https://a/2", "Bài A2")), None)
    >>> b = SourceSnapshot("b", "B", "https://b.hcmus.edu.vn", datetime(2026, 1, 1), (
    ...     SourceLink("https://b/1", "Bài B1"),), None)
    >>> [link.url for link in pick_new_links([a, b], {"https://a/1"}, 5)]
    ['https://a/2', 'https://b/1']
    >>> [link.url for link in pick_new_links([a, b], set(), 2)]
    ['https://a/1', 'https://b/1']
    """
    queues = [[link for link in snap.links if link.url not in known] for snap in snapshots]
    picked: list[SourceLink] = []
    seen: set[str] = set()
    while len(picked) < limit and any(queues):
        for queue in queues:
            if queue and len(picked) < limit:
                link = queue.pop(0)
                if link.url not in seen:
                    seen.add(link.url)
                    picked.append(link)
    return picked


def _raw_row(url: str, page: FetchResult) -> RawAnnouncement:
    """A `raw_announcements` row without a submitter for a fetched article (failed fetch: FAILED)."""
    ok = page.status == FetchStatus.OK and bool(page.text)
    failed = PipelineOutcome(
        kind=PipelineOutcomeKind.FAILED,
        activity_id=None,
        message_vi=page.error_vi or FAILED_VI,
    )
    return RawAnnouncement(
        id=uuid4(),
        input_type=InputType.URL.value,
        submitted_by=None,
        url=url,
        raw_text=page.text if ok else None,
        content_hash=compute_content_hash(page.text) if ok and page.text else None,
        reference_date=page.published_date or local_today_date(),
        extraction_prompt_version=None,
        fetch_status=page.status.value,
        fetch_error=None if ok else (page.error_vi or FAILED_VI),
        status=RawStatus.RECEIVED.value if ok else RawStatus.FAILED.value,
        outcome=[] if ok else [failed.model_dump(mode="json")],
        created_at=current_utc_now(),
    )


def auto_publish_new_links(
    session_factory: Callable[[], Session],
    *,
    config: SourcesConfig | None = None,
    snapshots: Iterable[SourceSnapshot] | None = None,
    fetch: Callable[[str], FetchResult] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """[network, LLM, commits] Fetch and process new article links without a submitter (option B).

    At most `auto_publish.max_per_run` links nobody has sent yet, one source at a time. Each link
    is committed on its own: a fetch failure is stored (FAILED, not retried); an extraction failure
    (for example the LLM is busy) is rolled back, so the next run tries again. Waits
    `min_delay_seconds` before every article request (the listing pages of the same hosts were just
    read). Returns the number of activities published or merged.
    """
    cfg = config or load_sources_config()
    rule = cfg.auto_publish
    if not rule.enabled or rule.max_per_run == 0:
        return 0
    snaps = list(snapshots) if snapshots is not None else latest_snapshots(cfg)
    all_urls = [link.url for snap in snaps for link in snap.links]
    with session_factory() as db:
        known = set(link_states(db, all_urls))
    picked = pick_new_links(snaps, known, rule.max_per_run)
    policy = _pipeline.AutoPublishPolicy(min_confidence=rule.min_confidence)
    get_page = fetch or fetch_url
    published = 0
    for link in picked:
        if cfg.min_delay_seconds > 0:
            sleep(cfg.min_delay_seconds)
        try:
            page = get_page(link.url)
        except Exception as exc:  # one broken page must not stop the run (IO-19)
            logger.error("auto-publish fetch failed: %s", type(exc).__name__)
            continue
        with session_factory() as db:
            row = _raw_row(link.url, page)
            db.add(row)
            db.flush()
            if row.status == RawStatus.RECEIVED.value:
                _pipeline.process_raw_announcement_in_session(db, row.id, auto_publish=policy)
                if row.status == RawStatus.FAILED.value:
                    db.rollback()  # extraction failed (LLM busy, invalid output): try next run
                    continue
            kinds = [o.get("kind") for o in (row.outcome or [])]
            db.commit()
        published += sum(1 for kind in kinds if kind in _PUBLISHED_KINDS)
    return published
