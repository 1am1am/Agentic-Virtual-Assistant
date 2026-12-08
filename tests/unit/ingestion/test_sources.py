"""Source-link monitor (ING-03 option C): config, link extraction, checks, in-memory store.

Owner: M9 (tests written by M3) | Layer: test
No network: listing pages are small synthetic HTML; `download_page` is tested with respx.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import respx
from pydantic import ValidationError

from app.contracts.enums import ConfidenceLevel, FetchStatus
from app.contracts.ingestion import FetchResult
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import sources
from app.modules.ingestion.fetcher import DownloadedPage, download_page
from app.modules.ingestion.sources import (
    FAILED_VI,
    NO_LINKS_VI,
    AutoPublishConfig,
    SourceConfig,
    SourceLink,
    SourcesConfig,
    check_sources,
    extract_article_links,
    latest_snapshots,
    load_sources_config,
    record_snapshots,
)

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
GOLDEN_ITEMS = Path(__file__).resolve().parents[3] / "data" / "golden" / "items"
_PUBLIC_RESOLVER = lambda host: ["203.162.4.190"]  # noqa: E731

FIT_PATTERN = r"^https://www\.fit\.hcmus\.edu\.vn/tin-tuc/d/[^/?#]+$"
FIT_LISTING = """
<nav><a href="/tin-tuc">Tin tức</a> <a href="https://www.facebook.com/fit.hcmus">Facebook</a></nav>
<div class="news">
  <a href="/tin-tuc/d/dang-ky-tham-quan-cong-ty-vng-ngay-26-11"><img src="vng.png"></a>
  <a href="/tin-tuc/d/dang-ky-tham-quan-cong-ty-vng-ngay-26-11">Đăng ký tham quan công ty VNG ngày 26/11</a>
  <a href="https://www.fit.hcmus.edu.vn/tin-tuc/d/hoi-thao-ai?utm_source=fb#top">Hội thảo AI trong doanh nghiệp</a>
  <a href="/tin-tuc/d/goc-se-chia">Xem thêm</a>
  <a href="javascript:void(0)">Đăng ký nhận bản tin của khoa</a>
  <a href="mailto:info@fit.hcmus.edu.vn">Liên hệ văn phòng khoa qua email</a>
</div>
"""


@pytest.fixture(autouse=True)
def empty_store() -> Iterator[None]:
    sources.clear_snapshots()
    yield
    sources.clear_snapshots()


def source(code: str, url: str, pattern: str = FIT_PATTERN, **extra: object) -> SourceConfig:
    return SourceConfig(
        code=code, name=f"Nguồn {code}", listing_url=url, link_pattern=pattern, **extra
    )


def page(body: str, url: str) -> DownloadedPage:
    return DownloadedPage(body=body, final_url=url, mime_type="text/html")


FIT_ONLY = SourcesConfig(
    min_delay_seconds=0, sources=[source("fit", "https://www.fit.hcmus.edu.vn/tin-tuc")]
)


def no_sleep(seconds: float) -> None:
    """Tests never wait."""


# --- extraction --------------------------------------------------------------------------------


def test_links_come_in_page_order_canonical_and_once() -> None:
    links = extract_article_links(
        FIT_LISTING, "https://www.fit.hcmus.edu.vn/tin-tuc", link_pattern=FIT_PATTERN
    )
    assert links == [
        SourceLink(
            "https://www.fit.hcmus.edu.vn/tin-tuc/d/dang-ky-tham-quan-cong-ty-vng-ngay-26-11",
            "Đăng ký tham quan công ty VNG ngày 26/11",
        ),
        SourceLink(
            "https://www.fit.hcmus.edu.vn/tin-tuc/d/hoi-thao-ai", "Hội thảo AI trong doanh nghiệp"
        ),
    ]


def test_short_titles_are_skipped_and_the_limit_is_kept() -> None:
    links = extract_article_links(
        FIT_LISTING,
        "https://www.fit.hcmus.edu.vn/tin-tuc",
        link_pattern=FIT_PATTERN,
        min_title_chars=5,
        limit=2,
    )
    assert [link.title for link in links] == [
        "Đăng ký tham quan công ty VNG ngày 26/11",
        "Hội thảo AI trong doanh nghiệp",
    ]
    assert (
        len(
            extract_article_links(
                FIT_LISTING, "https://www.fit.hcmus.edu.vn/", link_pattern=FIT_PATTERN, limit=1
            )
        )
        == 1
    )


def test_the_container_keeps_only_links_inside_it() -> None:
    html = """
    <header><a href="https://hcmus.edu.vn/co-cau-to-chuc-va-doi-ngu-quan-tri/">Cơ cấu tổ chức và đội ngũ quản trị</a></header>
    <article><h2><a href="https://hcmus.edu.vn/thong-bao-nghi-hoc-ngay-24-11/">Thông báo nghỉ học ngày 24/11/2026</a></h2></article>
    """
    links = extract_article_links(
        html,
        "https://hcmus.edu.vn/category/x/",
        link_pattern=r"^https://hcmus\.edu\.vn/[a-z0-9-]+$",
        container="article",
    )
    assert links == [
        SourceLink(
            "https://hcmus.edu.vn/thong-bao-nghi-hoc-ngay-24-11",
            "Thông báo nghỉ học ngày 24/11/2026",
        )
    ]


def test_markup_in_a_title_stays_text() -> None:
    html = '<a href="/tin-tuc/d/x">&lt;script&gt;alert(1)&lt;/script&gt; Hội thảo</a>'
    [link] = extract_article_links(html, "https://www.fit.hcmus.edu.vn/", link_pattern=FIT_PATTERN)
    assert link.title == "<script>alert(1)</script> Hội thảo"  # escaped later by the template


# --- configuration ----------------------------------------------------------------------------


def test_the_repository_config_is_valid_and_school_only() -> None:
    cfg = load_sources_config()
    assert cfg.run_at_hours == [7, 13, 17]  # Vietnam time
    assert cfg.min_delay_seconds >= 10  # hcmus.edu.vn robots.txt: Crawl-delay: 10
    assert [s.code for s in cfg.sources if s.enabled] == ["fit", "hcmus", "doantn", "fbb"]
    for s in cfg.sources:
        host = urlsplit(s.listing_url).hostname or ""
        assert s.listing_url.startswith("https://")
        assert host == "hcmus.edu.vn" or host.endswith(".hcmus.edu.vn")


def _golden_urls() -> list[str]:
    urls: list[str] = []
    for path in sorted(GOLDEN_ITEMS.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        urls += re.findall(r'"(https://[^"]*hcmus\.edu\.vn/[^"]*)"', text)
    return urls


@pytest.mark.parametrize("code", ["fit", "hcmus", "doantn", "fbb", "itec"])
def test_every_pattern_matches_a_real_article_url_of_the_golden_set(code: str) -> None:
    """The patterns were written from the real announcements of data/golden (QA-01)."""
    from app.core.urls import canonicalize_url

    cfg = {s.code: s for s in load_sources_config().sources}[code]
    pattern = re.compile(cfg.link_pattern)
    assert any(pattern.match(canonicalize_url(u)) for u in _golden_urls()), code


@pytest.mark.parametrize(
    "url",
    [
        "https://www.facebook.com/fit.hcmus",
        "http://www.fit.hcmus.edu.vn/tin-tuc",
        "https://evilhcmus.edu.vn/",
    ],
)
def test_only_https_school_pages_can_be_sources(url: str) -> None:
    with pytest.raises(ValidationError):
        source("x", url)


def test_source_codes_are_unique() -> None:
    with pytest.raises(ValidationError):
        SourcesConfig(
            sources=[source("a", "https://a.hcmus.edu.vn/"), source("a", "https://b.hcmus.edu.vn/")]
        )


# --- checks -----------------------------------------------------------------------------------


def test_a_check_reads_each_enabled_source_once_and_waits_between_same_host_requests() -> None:
    cfg = SourcesConfig(
        min_delay_seconds=10,
        sources=[
            source("fit", "https://www.fit.hcmus.edu.vn/tin-tuc"),
            source("fit2", "https://www.fit.hcmus.edu.vn/su-kien"),
            source("off", "https://www.fit.hcmus.edu.vn/cu", enabled=False),
            source(
                "fbb",
                "https://fbb.hcmus.edu.vn/",
                pattern=r"^https://fbb\.hcmus\.edu\.vn/[a-z0-9-]+\.html$",
            ),
        ],
    )
    asked: list[str] = []
    waits: list[float] = []

    def download(url: str) -> DownloadedPage:
        asked.append(url)
        return page(FIT_LISTING, url)

    snaps = check_sources(NOW, config=cfg, download=download, sleep=waits.append)
    assert asked == [
        "https://www.fit.hcmus.edu.vn/tin-tuc",
        "https://www.fit.hcmus.edu.vn/su-kien",
        "https://fbb.hcmus.edu.vn/",
    ]
    assert waits == [10]  # only before the second request to www.fit.hcmus.edu.vn
    assert [s.code for s in snaps] == ["fit", "fit2", "fbb"]
    assert len(snaps[0].links) == 2 and snaps[0].error_vi is None and snaps[0].checked_at == NOW
    assert snaps[2].links == () and snaps[2].error_vi == NO_LINKS_VI


def test_a_failing_source_has_a_vietnamese_reason_and_never_stops_the_others() -> None:
    cfg = SourcesConfig(
        min_delay_seconds=0,
        sources=[
            source("robots", "https://a.hcmus.edu.vn/"),
            source("boom", "https://b.hcmus.edu.vn/"),
            source("pdf", "https://c.hcmus.edu.vn/"),
            source("ok", "https://www.fit.hcmus.edu.vn/tin-tuc"),
        ],
    )
    blocked = FetchResult(
        status=FetchStatus.BLOCKED,
        text=None,
        final_url=None,
        published_date=None,
        error_code="BLOCKED_URL",
        error_vi="Trang web này không cho phép đọc tự động theo robots.txt. Hãy dán nội dung thông báo.",
    )

    def download(url: str) -> DownloadedPage | FetchResult:
        if url.startswith("https://a."):
            return blocked
        if url.startswith("https://b."):
            raise RuntimeError("parser crashed")
        if url.startswith("https://c."):
            return DownloadedPage(body="%PDF", final_url=url, mime_type="application/pdf")
        return page(FIT_LISTING, url)

    snaps = {
        s.code: s for s in check_sources(NOW, config=cfg, download=download, sleep=lambda _: None)
    }
    assert "robots.txt" in (snaps["robots"].error_vi or "") and snaps["robots"].links == ()
    assert snaps["boom"].error_vi == FAILED_VI
    assert snaps["pdf"].error_vi == FAILED_VI
    assert len(snaps["ok"].links) == 2


def test_a_failed_check_keeps_the_last_good_links_and_shows_the_reason() -> None:
    cfg = SourcesConfig(
        min_delay_seconds=0, sources=[source("fit", "https://www.fit.hcmus.edu.vn/tin-tuc")]
    )
    record_snapshots(check_sources(NOW, config=cfg, download=lambda u: page(FIT_LISTING, u)))
    failed = FetchResult(
        status=FetchStatus.FAILED,
        text=None,
        final_url=None,
        published_date=None,
        error_code="FETCH_FAILED",
        error_vi="Không thể kết nối tới trang web. Hãy dán nội dung thông báo.",
    )
    later = datetime(2026, 11, 26, 6, 0, tzinfo=UTC)
    record_snapshots(check_sources(later, config=cfg, download=lambda u: failed))
    [snap] = latest_snapshots(cfg)
    assert snap.checked_at == later
    assert snap.error_vi is not None and "kết nối" in snap.error_vi
    assert len(snap.links) == 2


def test_latest_snapshots_follow_the_config_order_and_skip_disabled_sources() -> None:
    cfg = SourcesConfig(
        min_delay_seconds=0,
        sources=[source("b", "https://b.hcmus.edu.vn/"), source("a", "https://a.hcmus.edu.vn/")],
    )
    record_snapshots(reversed(check_sources(NOW, config=cfg, download=lambda u: page("", u))))
    assert [s.code for s in latest_snapshots(cfg)] == ["b", "a"]
    disabled = SourcesConfig(sources=[source("b", "https://b.hcmus.edu.vn/", enabled=False)])
    assert latest_snapshots(disabled) == []


# --- download_page ----------------------------------------------------------------------------


@respx.mock
def test_download_page_returns_the_raw_html_with_the_fetch_guards() -> None:
    url = "https://www.fit.hcmus.edu.vn/tin-tuc"
    respx.get("https://www.fit.hcmus.edu.vn/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url).mock(
        return_value=httpx.Response(
            200, text=FIT_LISTING, headers={"Content-Type": "text/html; charset=utf-8"}
        )
    )
    result = download_page(url, resolver=_PUBLIC_RESOLVER)
    assert isinstance(result, DownloadedPage)
    assert result.final_url == url and result.mime_type == "text/html"
    assert "/tin-tuc/d/hoi-thao-ai" in result.body


@respx.mock
def test_download_page_respects_robots_txt() -> None:
    url = "https://fbb.hcmus.edu.vn/"
    respx.get("https://fbb.hcmus.edu.vn/robots.txt").mock(
        return_value=httpx.Response(
            200, text="User-agent: *\nDisallow: /\n", headers={"Content-Type": "text/plain"}
        )
    )
    result = download_page(url, resolver=_PUBLIC_RESOLVER)
    assert isinstance(result, FetchResult) and result.status == FetchStatus.BLOCKED


def test_download_page_never_reads_social_media() -> None:
    result = download_page("https://www.facebook.com/fit.hcmus", resolver=_PUBLIC_RESOLVER)
    assert isinstance(result, FetchResult) and result.status == FetchStatus.UNSUPPORTED


def test_the_listing_check_never_fetches_articles_or_calls_the_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading the listing pages is network only: articles and the pipeline wait for auto-publish."""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the listing check must not fetch articles or run the pipeline")

    monkeypatch.setattr(sources, "fetch_url", forbidden)
    monkeypatch.setattr(sources._pipeline, "process_raw_announcement_in_session", forbidden)
    listing = page(
        '<a href="/tin-tuc/d/hoi-thao">Hội thảo AI cho sinh viên năm nhất</a>',
        "https://www.fit.hcmus.edu.vn/tin-tuc",
    )
    found = sources.refresh_sources(
        NOW, config=FIT_ONLY, download=lambda url: listing, sleep=no_sleep
    )
    assert found == 1


def test_auto_publish_switched_off_opens_no_session_and_fetches_nothing() -> None:
    config = FIT_ONLY.model_copy(update={"auto_publish": AutoPublishConfig(enabled=False)})

    def no_session() -> object:
        raise AssertionError("no database session when auto-publish is off")

    assert sources.auto_publish_new_links(no_session, config=config) == 0


def test_auto_publish_never_accepts_low_confidence() -> None:
    with pytest.raises(ValidationError):
        AutoPublishConfig(min_confidence=ConfidenceLevel.LOW)


def test_the_config_file_auto_publishes_from_medium_ten_per_run() -> None:
    """Team decision 27/11/2026 (option B)."""
    rule = load_sources_config().auto_publish
    assert (rule.enabled, rule.max_per_run, rule.min_confidence) == (
        True,
        10,
        ConfidenceLevel.MEDIUM,
    )


# --- check hours and hidden links (2026-12-08) -------------------------------------------------


def test_run_at_hours_are_whole_hours_once_each_and_sorted() -> None:
    cfg = sources.SourcesConfig.model_validate({"run_at_hours": [17, 7, 13]})
    assert cfg.run_at_hours == [7, 13, 17]
    for bad in ([], [24], [-1], [7, 7]):
        with pytest.raises(ValidationError):
            sources.SourcesConfig.model_validate({"run_at_hours": bad})


def test_run_hours_vi_joins_the_hours_in_vietnamese() -> None:
    assert sources.run_hours_vi([7, 13, 17]) == "7:00, 13:00 và 17:00"
    assert sources.run_hours_vi([8]) == "8:00"


def _row(*outcomes: tuple[str, str | None], fetch_error: str | None = None) -> RawAnnouncement:
    return RawAnnouncement(
        submitted_by=None,
        fetch_error=fetch_error,
        outcome=[{"kind": k, "activity_id": None, "message_vi": m} for k, m in outcomes],
    )


@pytest.mark.parametrize(
    ("outcomes", "hidden"),
    [
        ([("not_activity", "Văn bản là bài viết tổng kết.")], True),
        ([("failed", "Không tự đăng: Hoạt động đã diễn ra.")], True),
        ([("failed", "Không tự đăng: AI chưa đủ tự tin (mức thấp).")], True),
        ([("failed", "Không tự đăng: Thông báo hủy hoặc dời lịch cần người xác nhận.")], False),
        ([("failed", "Trang web này không cho phép đọc tự động theo robots.txt.")], False),
        (
            [
                ("failed", "Không tự đăng: Hoạt động đã diễn ra."),
                ("failed", "Không tự đăng: Thông báo hủy hoặc dời lịch cần người xác nhận."),
            ],
            False,
        ),
        ([], False),
    ],
)
def test_only_final_refusals_hide_a_link(outcomes: list[tuple[str, str]], hidden: bool) -> None:
    state = sources._state_of(_row(*outcomes))
    assert state.kind == "auto_skipped"
    assert state.hidden is hidden
