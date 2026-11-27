"""Source-link monitor: the newest article links of public HCMUS listing pages (ING-03, option C).

Owner: M9 | Layer: L5 | Status: implemented (ING-03 option C, written by M3 with M9's agreement)
Private to this module: only `ingestion/web.py` and `ingestion/jobs.py` use it.
Proposal: reports/proposals/2026-11-26_ING-03_tu_dong_lay_thong_bao.md

Every `interval_hours` the app reads each enabled listing page of `data/config/sources.yaml` once
(through `fetcher.download_page`: SSRF guard, robots.txt, size and redirect limits) and keeps the
newest article links in memory. `/sources` lists them; a student sends one with the normal URL
submission, so the student stays the submitter and reviewer (AGENTS.md §4.4). The monitor never
opens the article pages and never calls the LLM.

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
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.ingestion import FetchResult
from app.core.errors import ValidationError as AppValidationError
from app.core.urls import canonicalize_url
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion.fetcher import DownloadedPage, download_page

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


class SourcesConfig(BaseModel):
    """The whole `data/config/sources.yaml`."""

    interval_hours: int = Field(default=3, ge=1)
    min_delay_seconds: float = Field(default=10, ge=0)
    max_links_per_source: int = Field(default=20, ge=1)
    min_title_chars: int = Field(default=15, ge=1)
    sources: list[SourceConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_codes(self) -> SourcesConfig:
        codes = [s.code for s in self.sources]
        if len(codes) != len(set(codes)):
            raise ValueError("source codes must be unique")
        return self


@lru_cache(maxsize=1)
def load_sources_config(path: Path | None = None) -> SourcesConfig:
    """Load and validate `data/config/sources.yaml` (cached)."""
    target = path or _SOURCES_CONFIG_PATH
    with target.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return SourcesConfig.model_validate(raw)


@dataclass(frozen=True)
class SourceLink:
    """An article link found on a listing page: canonical URL and the link text."""

    url: str
    title: str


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
    for root in roots:
        for anchor in root.find_all("a", href=True):
            try:
                url = canonicalize_url(urllib.parse.urljoin(page_url, str(anchor["href"]).strip()))
            except AppValidationError:
                continue
            if url in found or not pattern.match(url):
                continue
            title = _clean_title(anchor.get_text(" ", strip=True))
            if len(title) < min_title_chars:
                continue
            found[url] = title
            if len(found) >= limit:
                return [SourceLink(u, t) for u, t in found.items()]
    return [SourceLink(u, t) for u, t in found.items()]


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


def submitted_urls(db: Session, urls: Iterable[str]) -> set[str]:
    """[read] The URLs among `urls` that someone already submitted (`raw_announcements.url`)."""
    wanted = sorted(set(urls))
    if not wanted:
        return set()
    return set(db.scalars(select(RawAnnouncement.url).where(RawAnnouncement.url.in_(wanted))))
