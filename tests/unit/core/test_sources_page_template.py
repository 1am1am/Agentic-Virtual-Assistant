"""/sources card layout: ``ingestion/sources.html`` rendered with the shared Jinja environment.
No database needed.

Owner: M1 (test of an M9 page, scope widened for the UI task of 2026-12-07) | Layer: test
The page lists links nobody has sent yet as cards (one POST form each) and the processed ones in
a compact list. The strings pinned here are the ones ``tests/integration/test_sources_page.py``
and ``tests/integration/test_auto_publish.py`` read; if you change one, change those tests in the
same PR.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from bs4 import BeautifulSoup, Tag

from app.core.templating import templates
from app.modules.ingestion.sources import LinkState, SourceLink, SourceSnapshot
from app.web.filters import register_filters

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "app" / "web" / "templates" / "ingestion" / "sources.html"
STATIC_CSS = ROOT / "app" / "web" / "static" / "css"

TOKEN = "tok-123"
XSS = "<script>alert(1)</script>"
ACTIVITY_ID = UUID("11111111-2222-3333-4444-555555555555")
OPEN_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/hoi-thao-ai"
SKIPPED_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/cuoc-thi-lap-trinh"
SENT_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/tham-quan-vng"
APPROVED_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/talkshow"
APPROVED_ID = UUID("66666666-7777-8888-9999-000000000000")
PUBLISHED_URL = "https://www.fit.hcmus.edu.vn/tin-tuc/d/hien-mau"
SKIP_REASON = "Không tự đăng: AI chưa đủ tự tin (mức thấp)."
CHECKED_AT = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _filters_registered() -> None:
    register_filters(templates.env)  # create_app does this in production


def snapshot(
    *links: SourceLink,
    code: str = "fit",
    name: str = "Khoa Công nghệ Thông tin",
    error_vi: str | None = None,
) -> SourceSnapshot:
    return SourceSnapshot(
        code=code,
        name=name,
        listing_url="https://www.fit.hcmus.edu.vn/tin-tuc",
        checked_at=CHECKED_AT,
        links=tuple(links),
        error_vi=error_vi,
    )


def render(
    snapshots: list[SourceSnapshot],
    states: dict[str, LinkState] | None = None,
    *,
    auto_publish: bool = True,
    channel: str = "web",
    view: str = "todo",
    facebook_groups: list[tuple[str | None, list[SimpleNamespace]]] | None = None,
    facebook_names: dict[str, str] | None = None,
    facebook_page: int = 1,
    facebook_page_count: int = 1,
) -> str:
    """Render the page like the route does; `show_regulation_footer=False` skips the database."""
    groups = facebook_groups or []
    return templates.env.get_template("ingestion/sources.html").render(
        snapshots=snapshots,
        states=states or {},
        run_hours_vi="7:00, 13:00 và 19:00",
        auto_publish=auto_publish,
        channel=channel,
        view=view,
        facebook_groups=groups,
        facebook_total=sum(len(items) for _, items in groups),
        facebook_names=facebook_names or {},
        facebook_page=facebook_page,
        facebook_page_count=facebook_page_count,
        is_authenticated=True,
        csrf_token=TOKEN,
        csrf_field_name="csrf_token",
        current_path="/sources",
        show_regulation_footer=False,
    )


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def mixed_page() -> str:
    """One source: an open link, a skipped one, a sent one not approved yet, a sent one an admin
    approved and an auto-published one."""
    return render(
        [
            snapshot(
                SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"),
                SourceLink(SKIPPED_URL, "Cuộc thi lập trình sinh viên"),
                SourceLink(SENT_URL, "Tham quan công ty VNG"),
                SourceLink(APPROVED_URL, "Talkshow nghề nghiệp", "https://img.example/talk.jpg"),
                SourceLink(PUBLISHED_URL, "Ngày hội hiến máu", "https://img.example/mau.jpg"),
            )
        ],
        {
            SKIPPED_URL: LinkState("auto_skipped", reason_vi=SKIP_REASON),
            SENT_URL: LinkState("sent"),
            APPROVED_URL: LinkState("sent", activity_id=APPROVED_ID, published=True),
            PUBLISHED_URL: LinkState("auto_published", activity_id=ACTIVITY_ID, published=True),
        },
    )


def cards(page: BeautifulSoup) -> list[Tag]:
    return page.select("ul.source-cards > li.source-card")


def test_status_tabs_show_only_pending_and_processed_totals() -> None:
    page = soup(mixed_page())
    tabs = page.select("[data-source-tab]")
    assert [tab.get_text(strip=False) for tab in tabs] == ["Chưa xử lý (2)", "Đã xử lý (2)"]
    assert [tab["aria-pressed"] for tab in tabs] == ["true", "false"]
    assert not page.select(".source-done-details")


def test_each_open_link_is_one_card_with_exactly_one_post_form() -> None:
    page = soup(mixed_page())
    found = cards(page)
    assert [c.select_one("h3 a")["href"] for c in found] == [OPEN_URL, SKIPPED_URL]
    for card in found:
        forms = card.find_all("form")
        assert len(forms) == 1
        assert forms[0]["method"] == "post" and forms[0]["action"] == "/submit/url"
    # The integration tests count these: one per open link, none for processed ones.
    assert mixed_page().count('action="/submit/url"') == 2


def test_a_card_posts_the_csrf_token_and_the_url_and_labels_its_button() -> None:
    card = cards(soup(mixed_page()))[0]
    form = card.find("form")
    assert form.select_one('input[name="csrf_token"]')["value"] == TOKEN
    assert form.select_one('input[name="url"]')["value"] == OPEN_URL
    button = form.find("button")
    assert button.get_text(strip=True) == "Gửi bài"
    assert button["type"] == "submit"
    # The button names its article for screen readers: aria-describedby points at the title link.
    target = card.find(id=button["aria-describedby"])
    assert target is not None and target.name == "a"
    # Exact attribute order the integration tests read.
    assert f'name="url" value="{OPEN_URL}"' in mixed_page()
    assert 'name="csrf_token" value="' in mixed_page()


def test_card_ids_are_unique_across_sources() -> None:
    other = SourceLink("https://hcmus.edu.vn/tin/mot", "Thông báo học bổng mùa đông")
    html = render(
        [
            snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12")),
            snapshot(other, code="hcmus", name="Trường ĐH KHTN"),
        ]
    )
    ids = [a["id"] for a in soup(html).select(".source-card__title a")]
    assert len(ids) == 2 and len(set(ids)) == 2


def test_the_reason_shows_only_for_a_link_the_app_read_but_did_not_publish() -> None:
    found = cards(soup(mixed_page()))
    assert found[0].select_one(".source-card__reason") is None
    reason = found[1].select_one(".source-card__reason")
    assert reason is not None
    assert SKIP_REASON in reason.get_text()
    assert reason.find("svg") is not None  # an icon with the text, never colour alone


def test_only_published_links_are_listed_as_processed_with_their_image_and_no_form() -> None:
    """Approved or published only (2026-12-10): a sent link waiting for review is not listed."""
    page = soup(mixed_page())
    done = page.select("ul.source-done > li")
    assert [li.select_one("h3 a")["href"] for li in done] == [APPROVED_URL, PUBLISHED_URL]
    assert all(li.find("form") is None for li in done)
    assert [li.img["src"] for li in done] == [
        "https://img.example/talk.jpg",
        "https://img.example/mau.jpg",
    ]
    text = page.select_one("ul.source-done").get_text(" ", strip=True)
    assert "Đã duyệt" in text and "Đã tự đăng" in text
    assert "Đã có người gửi" not in text
    assert page.find(string="Đã xử lý") is not None
    assert f'<a href="/activities/{APPROVED_ID}">Đã duyệt</a>' in mixed_page()
    assert SENT_URL not in mixed_page()


def test_the_published_link_markup_is_the_one_the_integration_test_reads() -> None:
    assert f'<a href="/activities/{ACTIVITY_ID}">Đã tự đăng</a>' in mixed_page()


def test_a_title_from_the_web_is_escaped_never_markup() -> None:
    html = render([snapshot(SourceLink(OPEN_URL, f"{XSS} Hội thảo AI"))])
    assert XSS not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Hội thảo AI" in html


def test_before_the_first_check_the_page_says_so_and_what_happens_next() -> None:
    html = render([])
    assert "Chưa đọc được trang nguồn nào" in html
    assert "Danh sách sẽ có sau lần kiểm tra đầu tiên" in html
    assert soup(html).select_one(".empty-state") is not None
    assert cards(soup(html)) == []


def test_a_source_that_could_not_be_read_shows_its_reason_and_no_card_grid() -> None:
    reason = "Trang web này không cho phép đọc tự động theo robots.txt."
    page = soup(render([snapshot(error_vi=reason, code="hcmus", name="Trường ĐH KHTN")]))
    status = page.select_one('.source-tray [role="status"]')
    assert status is not None and reason in status.get_text()
    assert cards(page) == []
    assert page.select_one("ul.source-done") is None


def test_a_source_with_only_processed_links_says_so_instead_of_an_empty_grid() -> None:
    html = render(
        [snapshot(SourceLink(SENT_URL, "Tham quan công ty VNG"))],
        {SENT_URL: LinkState("sent", activity_id=APPROVED_ID, published=True)},
    )
    page = soup(html)
    assert cards(page) == []
    assert page.select_one('[data-source-tab="todo"] [data-count]').text == "0"
    assert len(page.select("ul.source-done > li")) == 1


def test_the_intro_names_the_check_hours_and_follows_the_auto_publish_setting() -> None:
    on = soup(render([], auto_publish=True)).select_one("main > header").get_text(" ", strip=True)
    off = soup(render([], auto_publish=False)).select_one("main > header").get_text(" ", strip=True)
    hours = "Cập nhật nguồn lúc 7:00, 13:00 và 19:00 hằng ngày."
    assert hours in on and hours in off
    assert "CampusQuest tự đăng các bài có đủ thông tin về hoạt động" in on
    assert "tự đăng các bài có đủ thông tin" not in off
    assert "Thông báo mới từ trang của Trường và Khoa" in on


def test_heading_outline_is_one_h1_an_h2_per_source_and_an_h3_per_card() -> None:
    page = soup(
        render(
            [
                snapshot(
                    SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"),
                    SourceLink(SKIPPED_URL, "Cuộc thi lập trình sinh viên"),
                ),
                snapshot(code="hcmus", name="Trường ĐH KHTN", error_vi="Không đọc được."),
            ]
        )
    )
    assert len(page.find_all("h1")) == 1
    assert len(page.find_all("h2")) == 2
    assert len(page.find_all("h3")) == 2 == len(cards(page))
    # Each tray is named by its own h2.
    for section in page.select("section.cq-tray"):
        assert section["aria-labelledby"] == section.find("h2")["id"]


def test_every_external_link_opens_safely() -> None:
    page = soup(mixed_page())
    external = [a for a in page.select("main a[target]")]
    assert external, "the page has external links"
    for anchor in external:
        assert anchor["target"] == "_blank"
        assert anchor["rel"] == [
            "noopener",
            "noreferrer",
        ]  # Frontend §5 also lists nofollow; the integration test pins this value


def test_the_check_time_is_shown_in_vietnam_time() -> None:
    html = render([snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"))])
    assert "Kiểm tra lúc" in html
    assert "Thứ Năm, 26/11/2026 · 10:00" in html  # 03:00 UTC is 10:00 in Ho Chi Minh City
    assert 'datetime="2026-11-26T03:00:00+00:00"' in html


def test_the_page_links_its_own_stylesheet_and_that_file_exists() -> None:
    html = render([])
    assert '<link rel="stylesheet" href="/static/css/sources.css?v=' in html
    assert (STATIC_CSS / "sources.css").is_file()


def test_the_old_list_styles_are_gone() -> None:
    assert "source-links" not in TEMPLATE.read_text(encoding="utf-8")
    assert "source-links" not in (STATIC_CSS / "app.css").read_text(encoding="utf-8")
    assert "source-links" not in (STATIC_CSS / "sources.css").read_text(encoding="utf-8")


def test_the_template_keeps_exactly_one_post_form_and_never_uses_safe() -> None:
    """test_web_and_templates.py (verification) counts 12 POST forms over the M9 templates."""
    source = TEMPLATE.read_text(encoding="utf-8")
    forms = re.findall(r"<form\b[^>]*method=[\"']post[\"']", source, flags=re.IGNORECASE)
    assert len(forms) == 1
    assert "|safe" not in source and "| safe" not in source
    assert "csrf_token" in source


def _rule_body(css: str, selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{(.*?)\}", css, flags=re.DOTALL)
    assert match is not None, f"no rule for {selector}"
    return match.group(1)


def test_the_send_button_is_compact_but_never_below_the_shared_tap_height() -> None:
    """A teammate asked for a smaller button. Width and text may shrink; the height may not.

    app.css gives every button ``min-block-size: var(--cq-tap)`` (DESIGN.md, Frontend §8: touch
    targets of at least 40 px). The card rule must not set any height of its own.
    """
    sources = (STATIC_CSS / "sources.css").read_text(encoding="utf-8")
    body = _rule_body(sources, ".source-card .source-card__form button")
    assert "font-size: var(--cq-text-sm)" in body
    assert "inline-size: auto" in body
    assert not re.search(r"(?:^|[;{\s])(?:min-|max-)?(?:block-size|height)\s*:", body)

    app = (STATIC_CSS / "app.css").read_text(encoding="utf-8")
    global_rule = next(
        line for line in app.splitlines() if line.startswith('button, [role="button"], input:not(')
    )
    assert "min-block-size: var(--cq-tap)" in global_rule
    tap = re.search(r"--cq-tap:\s*([\d.]+)rem", app)
    assert tap is not None and float(tap.group(1)) >= 2.5  # 2.5rem = 40 px


def test_a_hidden_link_has_no_card_and_is_not_listed() -> None:
    """Not an activity, past event or low confidence: no send form (2026-12-08) and, since
    2026-12-10, not in the processed list either (only approved or published links are)."""
    html = render(
        [
            snapshot(
                SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"),
                SourceLink(SKIPPED_URL, "Cuộc thi lập trình sinh viên"),
            )
        ],
        {SKIPPED_URL: LinkState("auto_skipped", reason_vi=SKIP_REASON, hidden=True)},
    )
    page = soup(html)
    assert [c.select_one("h3 a")["href"] for c in cards(page)] == [OPEN_URL]
    assert html.count('action="/submit/url"') == 1
    assert page.select_one("ul.source-done") is None
    assert SKIPPED_URL not in html
    assert "Đã ẩn" not in html


# --- Web / Facebook tabs (2026-12-14) --------------------------------------------------------------

FB_ACTIVITY_ID = UUID("77777777-8888-9999-aaaa-bbbbbbbbbbbb")
FB_POST = "https://www.facebook.com/osa.hcmus/posts/123"


def fb_item(title: str = "Tập huấn AI cho sinh viên") -> SimpleNamespace:
    activity = SimpleNamespace(id=FB_ACTIVITY_ID, title=title, start_at=CHECKED_AT)
    return SimpleNamespace(
        activity=activity, page_id="osa.hcmus", post_url=FB_POST, received_at=CHECKED_AT
    )


def tab_row(page: BeautifulSoup) -> list[tuple[str, str]]:
    """(href or "button", text) of every tab in the one tab row."""
    group = page.select_one(".source-tabs")
    return [
        (tab.get("href", "button"), " ".join(tab.get_text(" ", strip=True).split()))
        for tab in group.select(":scope > :is(a, button)")
    ]


def test_facebook_is_a_tab_right_next_to_the_web_tabs() -> None:
    page = soup(
        render(
            [snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"))],
            facebook_groups=[("osa.hcmus", [fb_item()])],
        )
    )
    assert tab_row(page) == [
        ("button", "Chưa xử lý ( 1 )"),
        ("button", "Đã xử lý ( 0 )"),
        ("/sources?tab=facebook", "Facebook (1)"),
    ]
    assert page.select_one("nav.source-channels") is None  # no second row of tabs
    # The web tab is unchanged: its cards, no Facebook list.
    assert cards(page) and page.select_one(".source-facebook-list") is None


def test_view_done_opens_on_the_processed_tab() -> None:
    html = render([snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"))], view="done")
    pressed = [t["data-source-tab"] for t in soup(html).select('[aria-pressed="true"]')]
    assert pressed == ["done"]


def test_on_the_facebook_tab_the_web_tabs_are_links_back() -> None:
    page = soup(
        render(
            [snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"))],
            channel="facebook",
            facebook_groups=[("osa.hcmus", [fb_item()])],
        )
    )
    assert tab_row(page) == [
        ("/sources", "Chưa xử lý (1)"),
        ("/sources?view=done", "Đã xử lý (0)"),
        ("/sources?tab=facebook", "Facebook (1)"),
    ]
    assert page.select_one('.source-tabs a[aria-current="page"]')["href"] == "/sources?tab=facebook"
    assert page.select_one("#sources-search-input") is None


def test_the_facebook_tab_lists_published_activities_by_fanpage() -> None:
    page = soup(
        render(
            [snapshot(SourceLink(OPEN_URL, "Hội thảo AI ngày 3/12"))],
            channel="facebook",
            facebook_groups=[("osa.hcmus", [fb_item()])],
        )
    )
    assert cards(page) == [] and page.select_one('form[action="/submit/url"]') is None
    tray = page.select_one("section.source-tray--facebook")
    assert tray is not None and tray.find("h2").get_text(strip=True) == "osa.hcmus"
    assert tray["aria-labelledby"] == tray.find("h2")["id"]
    (row,) = tray.select("ul.source-facebook-list > li")
    assert row.select_one("h3 a")["href"] == f"/activities/{FB_ACTIVITY_ID}"
    original = row.select_one(f'a[href="{FB_POST}"]')
    assert original is not None and original["rel"] == ["noopener", "noreferrer"]
    assert "Thứ Năm, 26/11/2026 · 10:00" in row.get_text(" ", strip=True)


def test_a_fanpage_shows_the_name_an_admin_set() -> None:
    page = soup(
        render(
            [],
            channel="facebook",
            facebook_groups=[("osa.hcmus", [fb_item()])],
            facebook_names={"osa.hcmus": "Phòng Công tác Sinh viên"},
        )
    )
    tray = page.select_one("section.source-tray--facebook")
    assert tray.find("h2").get_text(strip=True) == "Phòng Công tác Sinh viên"
    assert tray.select_one('a[href="https://www.facebook.com/osa.hcmus"]') is not None


def test_the_facebook_tab_pages_through_fanpages() -> None:
    page = soup(
        render(
            [],
            channel="facebook",
            facebook_groups=[("osa.hcmus", [fb_item()])],
            facebook_page=2,
            facebook_page_count=3,
        )
    )
    pager = page.select_one("nav.source-pager")
    assert pager is not None
    assert [(a.get("href"), a.get("aria-label")) for a in pager.select("a")] == [
        ("/sources?tab=facebook&page=1", "Trang trước"),
        ("/sources?tab=facebook&page=1", "Trang 1"),
        ("/sources?tab=facebook&page=3", "Trang 3"),
        ("/sources?tab=facebook&page=3", "Trang sau"),
    ]
    assert pager.select_one('[aria-current="page"]').get_text(strip=True) == "2"

    many_pages = soup(
        render(
            [],
            channel="facebook",
            facebook_groups=[("osa.hcmus", [fb_item()])],
            facebook_page=3,
            facebook_page_count=6,
        )
    )
    many_pager = many_pages.select_one("nav.source-pager")
    assert many_pager is not None
    assert [(a.get("href"), a.get("aria-label")) for a in many_pager.select("a")] == [
        ("/sources?tab=facebook&page=2", "Trang trước"),
        ("/sources?tab=facebook&page=1", "Trang 1"),
        ("/sources?tab=facebook&page=6", "Trang 6"),
        ("/sources?tab=facebook&page=4", "Trang sau"),
    ]
    jump_inp = many_pager.select_one('form.pagination-jump input[name="page"]')
    assert jump_inp is not None and jump_inp["placeholder"] == "…" and jump_inp.get("value") is None
    assert many_pager.select_one('form.pagination-jump input[name="tab"]')["value"] == "facebook"
    assert many_pager.select_one(".pagination-meta").get_text(strip=True) == "Trang 3 / 6"

    one_page = soup(render([], channel="facebook", facebook_groups=[("osa.hcmus", [fb_item()])]))
    assert one_page.select_one("nav.source-pager") is None


def test_an_empty_facebook_tab_says_so() -> None:
    html = render([], channel="facebook")
    assert "Chưa có hoạt động từ Facebook" in html
    assert "<span>Facebook</span> (0)" in html
