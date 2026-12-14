"""base.html, error.html and the flash macro: rendered with the real shared Jinja environment. No database needed.

Owner: M1 | Layer: test | Task: T1.7 chunk B
The tests call ``templates.env`` directly (no request), so every context value is passed by hand; the
templates treat a missing value as "off". Child pages are simulated with an overlay environment.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, DictLoader, Environment

from app.core.templating import TEMPLATES_DIR, templates
from app.web.filters import register_filters

XSS = "<script>alert(1)</script>"
TOKEN = "tok-123"
REGULATION_OFFICIAL = SimpleNamespace(
    name="Quy chế ĐRL 2026", code="drl-2026", is_test_fixture=False
)
REGULATION_TEST = SimpleNamespace(name="Quy chế thử", code="TEST", is_test_fixture=True)


@pytest.fixture(autouse=True)
def _filters_registered() -> None:
    register_filters(templates.env)  # create_app does this in production


@pytest.fixture
def regulation(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, object]]:
    """Let a test choose what the ``regulation_footer()`` global returns; count the calls."""
    state: dict[str, object] = {"value": None, "calls": 0}

    def fake() -> object:
        state["calls"] = int(state["calls"]) + 1  # type: ignore[call-overload]
        return state["value"]

    monkeypatch.setitem(templates.env.globals, "regulation_footer", fake)
    yield state


def render(name: str = "base.html", env: Environment | None = None, **context: object) -> str:
    return (env or templates.env).get_template(name).render(**context)


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def overlay(**sources: str) -> Environment:
    """An environment where the given template sources win over the real files (shares filters and globals)."""
    loader = ChoiceLoader([DictLoader(sources), templates.env.loader])  # type: ignore[list-item]
    return templates.env.overlay(loader=loader)


AUTHED = {"is_authenticated": True, "csrf_token": TOKEN, "csrf_field_name": "csrf_token"}
NAV = [
    ("Khám phá", "/activities"),
    ("Gợi ý", "/recommendations"),
    ("Nguồn", "/sources"),
    ("Theo dõi", "/tracker"),
    ("Lịch", "/calendar"),
]


# --------------------------------------------------------------------------- document skeleton


def test_page_skeleton_is_vietnamese_responsive_and_loads_only_local_files() -> None:
    html = render()
    page = soup(html)
    assert page.html["lang"] == "vi"
    assert 'name="viewport"' in html and "width=device-width" in html
    hrefs = [link["href"] for link in page.find_all("link", rel="stylesheet")]
    assert [h.split("?", 1)[0] for h in hrefs] == [
        "/static/vendor/pico.min.css",
        "/static/css/app.css",
    ]
    favicon = page.find("link", rel="icon")
    assert favicon is not None
    assert favicon["href"].startswith("/static/favicon.svg?v=")
    assert re.fullmatch(r"/static/css/app\.css\?v=[0-9a-f]{10,12}", hrefs[1])
    sources = [tag["src"] for tag in page.find_all("script", src=True)]
    assert [s.split("?", 1)[0] for s in sources] == [
        "/static/vendor/htmx.min.js",
        "/static/js/app.js",
    ]
    assert re.fullmatch(r"/static/js/app\.js\?v=[0-9a-f]{10,12}", sources[1])
    assert all(tag.has_attr("defer") for tag in page.find_all("script", src=True))
    assert not any("http" in (tag.get("src") or "") for tag in page.find_all(["script", "img"]))
    assert not any("http" in (tag.get("href") or "") for tag in page.find_all("link"))
    external_links = [tag["href"] for tag in page.find_all("a", href=True) if "http" in tag["href"]]
    assert set(external_links) <= {"https://discord.gg/RQs7QsduWG"}


def test_the_layout_has_no_main_element_so_pages_bring_their_own() -> None:
    assert "<main" not in render()


def test_skip_link_comes_first_and_points_at_the_content_wrapper() -> None:
    page = soup(render())
    first = page.body.find("a")
    assert first["class"] == ["skip-link"] and first["href"] == "#content"
    assert page.find(id="content") is not None


def test_pico_is_forced_to_the_light_theme_the_css_was_checked_on() -> None:
    assert soup(render()).html["data-theme"] == "light"


# --------------------------------------------------------------------------- HTMX and CSRF wiring


def test_csrf_header_is_set_on_the_body_for_every_htmx_request() -> None:
    body = soup(render(**AUTHED)).body
    assert json.loads(body["hx-headers"]) == {"X-CSRF-Token": TOKEN}


def test_csrf_header_is_empty_but_valid_json_without_a_session() -> None:
    assert json.loads(soup(render()).body["hx-headers"]) == {"X-CSRF-Token": ""}


def test_a_hostile_token_cannot_break_out_of_the_attribute() -> None:
    hostile = "x'\"><script>alert(1)</script>"
    html = render(csrf_token=hostile)
    assert XSS not in html
    assert json.loads(soup(html).body["hx-headers"]) == {"X-CSRF-Token": hostile}


def test_htmx_swaps_error_responses_and_refuses_script_tags() -> None:
    meta = soup(render()).find("meta", attrs={"name": "htmx-config"})
    config = json.loads(meta["content"])
    assert config["allowScriptTags"] is False
    handling = {entry["code"]: entry for entry in config["responseHandling"]}
    assert handling["[45].."]["swap"] is True  # 422 form errors and error fragments are shown
    assert handling["[23].."]["swap"] is True
    assert handling["204"]["swap"] is False


# --------------------------------------------------------------------------- navigation and user menu


def test_guests_get_the_public_header_and_account_links() -> None:
    page = soup(render(current_path="/activities/123"))
    brand = page.select_one("header .site-brand")
    assert brand.get_text(strip=True) == "CampusQuest"
    assert brand["href"] == "/"
    login = page.select_one('.site-tools a[href^="/login"]')
    assert login["href"] == "/login?next=/activities/123"
    assert page.select_one('.site-tools a[href="/register"]') is not None
    assert page.select_one(".site-user, form[method='post']") is None
    assert page.select_one("header form[role='search']") is None


@pytest.mark.parametrize("context", [{}, AUTHED])
def test_header_links_match_the_five_main_sections(context: dict[str, object]) -> None:
    nav = soup(render(**context)).select_one("#site-nav")
    links = [
        (a.get_text(strip=True), a["href"]) for a in nav.select("li:not(.site-drawer-signup) a")
    ]
    assert links == NAV


@pytest.mark.parametrize(
    ("path", "active"),
    [
        ("/activities", "Khám phá"),
        ("/activities/00000000-0000-0000-0000-000000000001", "Khám phá"),
        ("/recommendations", "Gợi ý"),
        ("/sources", "Nguồn"),
        ("/tracker", "Theo dõi"),
        ("/calendar", "Lịch"),
        ("/calendar/oauth/callback", "Lịch"),
    ],
)
def test_the_current_section_is_marked_for_screen_readers_too(path: str, active: str) -> None:
    nav = soup(render(current_path=path, **AUTHED)).find("nav")
    current = [a.get_text(strip=True) for a in nav.find_all("a", attrs={"aria-current": "page"})]
    assert current == [active]


@pytest.mark.parametrize("path", ["/", "/profile", "/submit", "/activitiesX", "/submitted", ""])
def test_no_link_is_marked_on_other_pages_or_for_a_lookalike_prefix(path: str) -> None:
    nav = soup(render(current_path=path, **AUTHED)).find("nav")
    assert nav.find_all("a", attrs={"aria-current": True}) == []


def test_user_menu_has_a_post_logout_form_with_the_csrf_field() -> None:
    menu = soup(render(user_display_name="Nguyễn Minh Anh", user_initials="MA", **AUTHED)).find(
        "details", class_="site-user"
    )
    summary = menu.find("summary")
    assert summary["aria-label"] == "Tài khoản"
    assert menu.select_one(".site-user-head button") is None
    assert summary.find(class_="cq-avatar").get_text(strip=True) == "MA"
    labels = [a.get_text(strip=True) for a in menu.find_all("a")]
    assert labels == [
        "Hồ sơ",
        "Điểm rèn luyện",
        "Bài viết của tôi",
        "Tài khoản",
        "Quy định điểm rèn luyện",
    ]
    assert menu.find("a", href="/submissions").get_text(strip=True) == "Bài viết của tôi"
    assert menu.find("a", href="/tasks") is None
    assert menu.find("a", href="/account").get_text(strip=True) == "Tài khoản"
    assert menu.find("a", href="/notifications") is None
    form = menu.find("form")
    assert form["method"] == "post" and form["action"] == "/logout"
    field = form.find("input", attrs={"type": "hidden"})
    assert field["name"] == "csrf_token" and field["value"] == TOKEN
    assert form.find("button").get_text(strip=True) == "Đăng xuất"


def test_bell_and_open_tasks_slots_include_the_owners_components_when_logged_in() -> None:
    env = overlay(
        **{
            "components/bell.html": '<span id="bell-slot">chuông</span>',
            "components/open_tasks.html": '<span id="tasks-slot">việc</span>',
        }
    )
    logged_in = soup(render(env=env, **AUTHED))
    assert logged_in.select_one("header .site-brand")["href"] == "/"
    assert logged_in.select_one("#notice-preview .notice-all")["href"] == "/notifications"
    tools = logged_in.find(class_="site-tools")
    assert tools.find(id="tasks-slot") and tools.find(id="bell-slot")
    anonymous = soup(render(env=env))
    assert anonymous.find(id="bell-slot") is None and anonymous.find(id="tasks-slot") is None


def test_the_empty_owner_stubs_render_nothing_and_do_not_break_the_page() -> None:
    html = render(**AUTHED)  # the real, still empty bell.html and open_tasks.html
    assert "site-tools" in html


# --------------------------------------------------------------------------- footer and TEST banner


def test_test_regulation_shows_the_banner_and_the_footer_line(
    regulation: dict[str, object],
) -> None:
    regulation["value"] = REGULATION_TEST
    page = soup(render(**AUTHED))
    banner = page.find(class_="banner-danger")
    assert banner["role"] == "status"
    assert "Dữ liệu quy định thử nghiệm" in banner.get_text()
    footer = page.find("footer").get_text(" ", strip=True)
    assert "Quy định điểm rèn luyện đang áp dụng: Quy chế thử (TEST)" in footer


def test_official_regulation_has_no_banner(regulation: dict[str, object]) -> None:
    regulation["value"] = REGULATION_OFFICIAL
    page = soup(render(**AUTHED))
    assert page.find(class_="banner") is None
    assert "Quy chế ĐRL 2026 (drl-2026)" in page.find("footer").get_text(" ", strip=True)


def test_no_active_regulation_is_said_plainly(regulation: dict[str, object]) -> None:
    regulation["value"] = None
    footer = soup(render(**AUTHED)).find("footer").get_text(" ", strip=True)
    assert "Chưa có quy định điểm rèn luyện đang áp dụng." in footer


def test_anonymous_pages_do_not_show_the_regulation_line(regulation: dict[str, object]) -> None:
    regulation["value"] = REGULATION_OFFICIAL
    footer = soup(render()).find("footer").get_text(" ", strip=True)
    assert "Quy chế ĐRL 2026" not in footer and "Chưa có quy định" not in footer


def test_footer_links_privacy_and_terms_for_anonymous_and_logged_in_users(
    regulation: dict[str, object],
) -> None:
    regulation["value"] = None
    for context in ({}, AUTHED):
        footer = soup(render(**context)).find("footer")
        links = {a["href"]: a.get_text(strip=True) for a in footer.find_all("a")}
        assert links["/about"] == "Giới thiệu"
        assert footer.select_one(".site-footer-discord")["href"] == "https://discord.gg/RQs7QsduWG"
        assert links["/privacy"] == "Quyền riêng tư"
        assert links["/terms"] == "Điều khoản"


def test_about_page_renders_for_guests_without_touching_regulation(
    regulation: dict[str, object],
) -> None:
    html = render("legal/about.html")
    page = soup(html)
    assert "Về CampusQuest" in page.title.get_text()
    assert page.find("a", href="/activities") is not None
    assert page.find("a", href="/privacy") is not None
    assert regulation["calls"] == 0


def test_a_page_can_skip_the_regulation_lookup(regulation: dict[str, object]) -> None:
    render(show_regulation_footer=False, **AUTHED)
    assert regulation["calls"] == 0
    render(**AUTHED)
    assert regulation["calls"] == 1


def test_a_hostile_regulation_name_is_escaped(regulation: dict[str, object]) -> None:
    regulation["value"] = SimpleNamespace(name=XSS, code="x", is_test_fixture=False)
    html = render(**AUTHED)
    assert XSS not in html and "&lt;script&gt;" in html


def test_the_layout_works_when_the_global_is_not_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(templates.env.globals, "regulation_footer", raising=False)
    assert "Chưa có quy định điểm rèn luyện đang áp dụng." in render(**AUTHED)


# --------------------------------------------------------------------------- flash and the page blocks


def test_flash_region_is_a_polite_live_region_with_the_network_messages() -> None:
    region = soup(render()).find(id="flash-region")
    assert region["aria-live"] == "polite"
    assert region["data-network-error"] == "Mất kết nối. Kiểm tra mạng rồi thử lại."
    assert region["data-timeout"] == "Tải lâu hơn dự kiến. Bạn thử lại nhé."
    assert region.get_text(strip=True) == ""


def test_flash_messages_are_rendered_in_the_layout() -> None:
    messages = [{"level": "success", "text": "Đã lưu."}, {"level": "error", "text": "Lỗi rồi."}]
    region = soup(render(flash_messages=messages)).find(id="flash-region")
    assert [m["role"] for m in region.find_all(class_="flash")] == ["status", "alert"]


def test_a_script_in_a_flash_message_is_escaped() -> None:
    html = render(flash_messages=[{"level": "info", "text": XSS}])
    assert XSS not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_a_child_page_fills_the_blocks() -> None:
    env = overlay(
        **{
            "page.html": (
                '{% extends "base.html" %}'
                "{% block title %}Danh mục - CampusQuest{% endblock %}"
                '{% block head %}<link rel="stylesheet" href="/static/css/catalog.css">{% endblock %}'
                '{% block content %}<main class="container"><h1>{{ heading }}</h1></main>{% endblock %}'
                '{% block scripts %}<script src="/static/js/page.js"></script>{% endblock %}'
            )
        }
    )
    page = soup(render("page.html", env=env, heading=XSS))
    assert page.title.get_text() == "Danh mục - CampusQuest"
    assert page.find("link", href="/static/css/catalog.css")
    assert (
        page.find(id="content").find("main").find("h1").get_text() == XSS
    )  # parsed back: it was escaped
    assert page.body.find_all("script", src=True)[-1]["src"] == "/static/js/page.js"
    assert len(page.find_all("main")) == 1


def test_base_alone_renders_nothing_in_fragment_mode() -> None:
    assert render(fragment=True).strip() == ""


def test_no_template_of_the_layout_uses_the_safe_filter() -> None:
    names = ["base.html", "error.html", "components/flash.html"]
    for name in names:
        source = re.sub(
            r"\{#.*?#\}", "", (TEMPLATES_DIR / name).read_text(encoding="utf-8"), flags=re.S
        )
        assert not re.search(r"\|\s*safe\b|Markup\(", source), name


# --------------------------------------------------------------------------- flash macro


def flash_html(messages: object) -> str:
    env = overlay(
        **{"t.html": '{% from "components/flash.html" import flash %}{{ flash(messages) }}'}
    )
    return render("t.html", env=env, messages=messages)


@pytest.mark.parametrize(
    ("level", "role", "prefix", "icon"),
    [
        ("success", "status", "Thành công", "check"),
        ("info", "status", "Thông tin", "info"),
        ("warning", "status", "Cảnh báo", "alert"),
        ("error", "alert", "Lỗi", "x"),
    ],
)
def test_each_level_has_a_role_an_icon_and_a_hidden_prefix(
    level: str, role: str, prefix: str, icon: str
) -> None:
    box = soup(flash_html([{"level": level, "text": "Nội dung"}])).find(class_="flash")
    assert box["role"] == role
    assert box["class"] == ["flash", f"flash-{level}"]
    icon_box = box.find(class_="flash-icon")
    assert icon_box["aria-hidden"] == "true"
    svg = icon_box.find("svg")
    assert f"cq-icon-{icon}" in svg["class"]
    assert icon_box.get_text(strip=True) == ""  # an SVG, never a glyph
    assert box.find(class_="visually-hidden").get_text() == f"{prefix}: "
    assert box.find(class_="flash-text").get_text() == "Nội dung"


def test_flash_accepts_objects_and_plain_strings() -> None:
    page = soup(flash_html([SimpleNamespace(level="warning", text="Một"), "Hai"]))
    boxes = page.find_all(class_="flash")
    assert [b["class"][1] for b in boxes] == ["flash-warning", "flash-info"]
    assert [b.find(class_="flash-text").get_text() for b in boxes] == ["Một", "Hai"]


@pytest.mark.parametrize("messages", [None, [], ()])
def test_flash_with_nothing_renders_nothing(messages: object) -> None:
    assert flash_html(messages).strip() == ""


def test_a_hostile_level_never_reaches_a_class_name() -> None:
    html = flash_html([{"level": 'x" onclick="alert(1)', "text": "ok"}])
    assert "onclick" not in html
    assert soup(html).find(class_="flash")["class"] == ["flash", "flash-info"]


def test_a_message_without_text_does_not_crash() -> None:
    assert soup(flash_html([{"level": "info"}])).find(class_="flash") is not None


def test_flash_macro_text_is_escaped_for_every_form_of_message() -> None:
    html = flash_html(
        [{"level": "error", "text": XSS}, XSS, SimpleNamespace(level="info", text=XSS)]
    )
    assert XSS not in html
    assert html.count("&lt;script&gt;") == 3


# --------------------------------------------------------------------------- error.html


def error_context(**overrides: object) -> dict[str, object]:
    context: dict[str, object] = {
        "fragment": False,
        "status": 404,
        "message_vi": "Không tìm thấy nội dung.",
        "details": [],
        "request_id": "abc123def456",
    }
    return context | overrides


def test_error_page_shows_message_details_request_id_and_a_way_home(
    regulation: dict[str, object],
) -> None:
    page = soup(
        render("error.html", **error_context(details=["Trường A sai.", "Trường B sai."], **AUTHED))
    )
    main = page.find("main", class_="container")
    assert main.find("h1").get_text() == "Đã xảy ra lỗi"
    assert main.find(role="alert").get_text() == "Không tìm thấy nội dung."
    assert [li.get_text() for li in main.find_all("li")] == ["Trường A sai.", "Trường B sai."]
    assert "Mã yêu cầu: abc123def456" in main.get_text()
    assert main.find("a", href="/").get_text() == "Về trang chủ"
    assert page.title.get_text() == "Đã xảy ra lỗi - CampusQuest"
    assert page.find(
        "link", href=re.compile(r"^/static/css/app\.css\?v=[0-9a-f]{10,12}$")
    )  # it is on the base layout


def test_error_page_does_not_touch_the_regulation_lookup(regulation: dict[str, object]) -> None:
    html = render("error.html", **error_context(**AUTHED))
    assert regulation["calls"] == 0
    assert "Chưa có quy định điểm rèn luyện đang áp dụng." not in html


def test_error_page_keeps_notifications_link_without_polling() -> None:
    page = soup(render("error.html", **error_context(status=503, **AUTHED)))
    bell = page.find(id="notification-bell")
    assert bell["href"] == "/notifications"
    assert not bell.has_attr("hx-get")
    assert "chưa đọc" not in bell.get_text()


def test_error_page_survives_a_failing_regulation_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise RuntimeError("database is down")

    monkeypatch.setitem(templates.env.globals, "regulation_footer", broken)
    assert "Mã yêu cầu" in render("error.html", **error_context(**AUTHED))


def test_error_page_escapes_message_and_details() -> None:
    html = render("error.html", **error_context(message_vi=XSS, details=[XSS]))
    assert XSS not in html
    assert html.count("&lt;script&gt;") == 2


def test_error_fragment_is_just_the_box() -> None:
    html = render("error.html", **error_context(fragment=True, details=["Chi tiết."]))
    box = soup(html).find(class_="error-message")
    assert box["role"] == "alert"
    assert "<html" not in html and "<body" not in html and "site-header" not in html
    assert "Không tìm thấy nội dung." in box.get_text()
    assert "Mã yêu cầu: abc123def456" in box.get_text()
    assert box.find("li").get_text() == "Chi tiết."
    assert box.find("button") is None  # nothing to retry without a request


def test_error_fragment_escapes_everything() -> None:
    html = render("error.html", **error_context(fragment=True, message_vi=XSS, details=[XSS]))
    assert XSS not in html
    assert html.count("&lt;script&gt;") == 2


def fake_request(method: str, path: str, query: str = "") -> SimpleNamespace:
    return SimpleNamespace(method=method, url=SimpleNamespace(path=path, query=query))


def test_failed_get_fragment_offers_a_retry_into_the_same_place() -> None:
    html = render(
        "error.html",
        **error_context(
            fragment=True, status=503, request=fake_request("GET", "/partials/bell", "a=1&b=2")
        ),
    )
    button = soup(html).find("button")
    assert button.get_text() == "Thử lại"
    assert button["hx-get"] == "/partials/bell?a=1&b=2"
    assert button["hx-target"] == "closest .error-message" and button["hx-swap"] == "outerHTML"


def test_retry_without_a_query_string_has_no_question_mark() -> None:
    html = render(
        "error.html",
        **error_context(fragment=True, status=500, request=fake_request("GET", "/partials/x")),
    )
    assert soup(html).find("button")["hx-get"] == "/partials/x"


@pytest.mark.parametrize(
    ("method", "status"), [("POST", 503), ("GET", 404), ("GET", 422), ("DELETE", 500)]
)
def test_no_retry_for_posts_or_client_errors(method: str, status: int) -> None:
    html = render(
        "error.html",
        **error_context(fragment=True, status=status, request=fake_request(method, "/partials/x")),
    )
    assert soup(html).find("button") is None


def test_a_hostile_retry_path_is_escaped_in_the_attribute() -> None:
    html = render(
        "error.html",
        **error_context(
            fragment=True, status=503, request=fake_request("GET", '/p"><script>alert(1)</script>')
        ),
    )
    assert XSS not in html
    assert soup(html).find("button")["hx-get"] == '/p"><script>alert(1)</script>'


def test_templates_directory_constant_points_at_the_real_folder() -> None:
    assert (Path(TEMPLATES_DIR) / "base.html").is_file()
