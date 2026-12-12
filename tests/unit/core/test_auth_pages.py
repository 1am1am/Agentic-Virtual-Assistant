"""auth/login.html, auth/register.html and dev/llm_logs.html on top of base.html. No database needed.

Owner: M1 | Layer: test | Task: T1.7 chunk D
Part 1 renders the templates with the shared Jinja environment. Part 2 fetches /login and /register through the
real routes (they need no database) to prove the layout, the CSRF token and the session cookie work together.
The markup that the PostgreSQL tests (test_auth_routes, test_auth_flow, test_llm_logs_page) read is pinned here too.
"""

import json
import re
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app import main as main_module
from app.config import Settings
from app.core.templating import templates
from app.main import create_app
from app.web.filters import register_filters

XSS = "<script>alert(1)</script>"
TOKEN = "tok-123"
KEY = "k" * 32
TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]*)"')
ALERT_RE = re.compile(r'<p role="alert">(.*?)</p>', re.S)


@pytest.fixture(autouse=True)
def _filters_registered() -> None:
    register_filters(templates.env)


def render(name: str, **context: object) -> str:
    context = {"csrf_token": TOKEN, "csrf_field_name": "csrf_token"} | context
    return templates.env.get_template(name).render(**context)


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def login(**context: object) -> str:
    return render("auth/login.html", **({"email": "", "next": "", "error_vi": None} | context))


def register(**context: object) -> str:
    base = {"email": "", "display_name": "", "next": "", "errors": {}}
    return render("auth/register.html", **(base | context))


def on_the_layout(html: str) -> None:
    page = soup(html)
    assert page.html["lang"] == "vi"
    assert (
        page.find("link", href=re.compile(r"^/static/css/app\.css\?v=[0-9a-f]{10,12}$")) is not None
    )
    assert page.find("a", class_="skip-link") is not None
    assert page.find(id="content").find("main") is not None  # the page brings the only <main>
    assert len(page.find_all("main")) == 1


# --------------------------------------------------------------------------- login


def test_login_is_on_the_layout_with_its_title() -> None:
    html = login()
    on_the_layout(html)
    page = soup(html)
    assert page.title.get_text() == "Đăng nhập - CampusQuest"
    assert page.find("h1").get_text() == "Đăng nhập"
    assert page.find(class_="auth-page") is not None


def test_login_form_fields_and_the_csrf_token_the_tests_read() -> None:
    html = login(email="khang@example.com")
    assert TOKEN_RE.search(html).group(1) == TOKEN
    form = soup(html).find("form", action="/login")
    assert form["method"] == "post"
    assert form.find("input", attrs={"name": "email"})["value"] == "khang@example.com"
    assert form.find("input", attrs={"name": "email"})["autocomplete"] == "username"
    password = form.find("input", attrs={"name": "password"})
    assert password["type"] == "password" and not password.has_attr("value")
    assert form.find("button").get_text() == "Đăng nhập"


def test_anonymous_login_page_shows_public_header_and_no_logout_form() -> None:
    page = soup(login())
    assert page.select_one("#site-nav") is not None
    assert page.select_one(".site-user") is None
    assert page.select_one('.site-tools a[href^="/login"]') is not None
    assert page.select_one('.site-tools a[href="/register"]') is not None
    assert [f["action"] for f in page.find_all("form")] == ["/login"]


def test_login_error_keeps_the_exact_alert_paragraph() -> None:
    html = login(error_vi="Email hoặc mật khẩu không đúng.")
    assert ALERT_RE.search(html).group(1) == "Email hoặc mật khẩu không đúng."
    assert soup(html).find(class_="form-errors").find("p", role="alert") is not None


def test_login_without_an_error_has_no_alert() -> None:
    assert ALERT_RE.search(login()) is None
    assert soup(login()).find(class_="form-errors") is None


def test_login_keeps_a_safe_next_in_the_hidden_field_and_the_register_link() -> None:
    html = login(next="/tracker")
    assert 'name="next" value="/tracker"' in html
    assert 'href="/register?next=/tracker"' in html
    query = login(next="/tracker?tab=1&x=2")
    assert 'href="/register?next=/tracker%3Ftab%3D1%26x%3D2"' in query


def test_login_without_next_has_no_next_field_and_a_plain_register_link() -> None:
    html = login(next="")
    assert 'name="next"' not in html
    assert 'href="/register"' in html


def test_login_escapes_email_error_and_next() -> None:
    html = login(email='"><script>alert(1)</script>', error_vi=XSS, next=XSS)
    assert XSS not in html
    assert "&lt;script&gt;" in html


# --------------------------------------------------------------------------- register


def test_register_is_on_the_layout_and_has_no_error_box_by_default() -> None:
    html = register()
    on_the_layout(html)
    page = soup(html)
    assert page.title.get_text() == "Đăng ký - CampusQuest"
    assert page.find(class_="form-errors") is None
    assert page.find(attrs={"aria-invalid": True}) is None
    assert TOKEN_RE.search(html).group(1) == TOKEN


def test_register_keeps_email_and_display_name_but_never_the_password() -> None:
    html = register(email="khang@example.com", display_name="Khang")
    page = soup(html)
    assert page.find("input", attrs={"name": "email"})["value"] == "khang@example.com"
    assert page.find("input", attrs={"name": "display_name"})["value"] == "Khang"
    assert not page.find("input", attrs={"name": "password"}).has_attr("value")
    assert page.find("input", attrs={"name": "password"})["autocomplete"] == "new-password"


def test_register_errors_get_a_summary_and_an_inline_message_per_field() -> None:
    errors = {"email": "Email không hợp lệ.", "password": "Mật khẩu quá ngắn."}
    page = soup(register(errors=errors))
    summary = page.find(class_="form-errors")
    assert summary["role"] == "alert"
    assert [li.get_text(" ", strip=True) for li in summary.find_all("li")] == [
        "Email : Email không hợp lệ.",
        "Mật khẩu : Mật khẩu quá ngắn.",
    ]
    assert page.find(id="email-error").get_text() == "Email không hợp lệ."
    assert page.find(id="password-error").get_text() == "Mật khẩu quá ngắn."
    assert page.find(id="display-name-error") is None


def test_inputs_with_an_error_are_marked_and_linked_to_their_message() -> None:
    page = soup(register(errors={"email": "Sai.", "display_name": "Dài quá.", "password": "Ngắn."}))
    for field, message_id in [
        ("email", "email-error"),
        ("display_name", "display-name-error"),
        ("password", "password-error"),
    ]:
        field_input = page.find("input", attrs={"name": field})
        assert field_input["aria-invalid"] == "true"
        assert field_input["aria-describedby"] == message_id
        assert page.find(id=message_id) is not None


def test_a_field_without_an_error_is_not_marked() -> None:
    page = soup(register(errors={"email": "Sai."}))
    other = page.find("input", attrs={"name": "password"})
    assert not other.has_attr("aria-invalid") and not other.has_attr("aria-describedby")


def test_only_the_summary_is_an_alert_so_nothing_is_announced_twice() -> None:
    page = soup(register(errors={"email": "Sai.", "password": "Ngắn."}))
    assert len(page.find_all(attrs={"role": "alert"})) == 1
    assert page.find(id="email-error").get("role") is None


def test_register_keeps_next_and_links_to_login() -> None:
    html = register(next="/tracker")
    assert 'name="next" value="/tracker"' in html
    assert 'href="/login?next=/tracker"' in html
    assert 'name="next"' not in register(next="")


def test_register_escapes_everything() -> None:
    html = register(
        email=XSS,
        display_name=XSS,
        next=XSS,
        errors={"email": XSS, "display_name": XSS, "password": XSS},
    )
    assert XSS not in html
    assert "&lt;script&gt;" in html


# --------------------------------------------------------------------------- /dev/llm-logs


def row(n: int, **overrides: object) -> SimpleNamespace:
    data = {
        "created_at": f"2026-11-24 10:{n:02d}:00+00:00",
        "purpose": "extraction",
        "model_id": "model-a",
        "prompt_version": "extraction/v1",
        "cache_hit": False,
        "latency_ms": 100 + n,
        "status": "ok",
        "error": None,
    }
    return SimpleNamespace(**(data | overrides))


def logs(rows: list[SimpleNamespace], page: int = 1, has_next: bool = False) -> str:
    return render("dev/llm_logs.html", rows=rows, page=page, has_next=has_next)


def test_log_page_is_on_the_layout() -> None:
    html = logs([row(1)])
    on_the_layout(html)
    page = soup(html)
    assert page.title.get_text() == "Nhật ký gọi LLM - CampusQuest"
    assert page.find("h1").get_text() == "Nhật ký gọi LLM"
    assert page.find(id="content").find("a", href="/").get_text() == "Về trang chủ"


def test_log_table_scrolls_inside_its_own_container_without_inline_style() -> None:
    html = logs([row(1)])
    assert soup(html).find(class_="table-scroll").find("table") is not None
    assert "style=" not in html


def test_log_cells_are_plain_td_with_the_raw_values_in_column_order() -> None:
    html = logs([row(1, cache_hit=True, error="boom", prompt_version=None)])
    cells = re.findall(r"<td>(.*?)</td>", html)
    assert cells == [
        "2026-11-24 10:01:00+00:00",
        "extraction",
        "model-a",
        "—",
        "Có",
        "101",
        "ok",
        "boom",
    ]


def test_log_header_has_the_eight_columns() -> None:
    headers = [th.get_text() for th in soup(logs([row(1)])).find_all("th")]
    assert headers == [
        "Thời gian",
        "Mục đích",
        "Mô hình",
        "Phiên bản prompt",
        "Cache",
        "Độ trễ (ms)",
        "Trạng thái",
        "Lỗi",
    ]


def test_log_values_are_escaped() -> None:
    html = logs([row(1, error=XSS, model_id="<b>boom</b>")])
    assert XSS not in html and "<b>boom</b>" not in html
    assert "&lt;script&gt;" in html


def test_empty_log_says_so_with_the_shared_empty_state() -> None:
    page = soup(logs([]))
    assert page.find(class_="empty-state-title").get_text() == "Chưa có lượt gọi LLM nào."
    assert page.find("table") is None


def test_log_pagination_links_follow_page_and_has_next() -> None:
    first = logs([row(1)], page=1, has_next=True)
    assert "?page=2" in first and "?page=0" not in first
    assert soup(first).find("a", rel="prev") is None
    middle = soup(logs([row(1)], page=2, has_next=True))
    assert middle.find("a", rel="prev")["href"] == "/dev/llm-logs?page=1"
    assert middle.find("a", rel="next")["href"] == "/dev/llm-logs?page=3"
    last = logs([row(1)], page=2, has_next=False)
    assert "?page=1" in last and "?page=3" not in last
    assert soup(last).find("a", rel="next") is None


def test_a_single_log_page_has_no_pagination_nav() -> None:
    assert soup(logs([row(1)], page=1, has_next=False)).find("nav", class_="pagination") is None


# --------------------------------------------------------------------------- through the real routes


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(main_module, "ping_db", lambda: True)
    return TestClient(create_app(Settings(_env_file=None, secret_key=KEY)), follow_redirects=False)


@pytest.mark.parametrize(("path", "title"), [("/login", "Đăng nhập"), ("/register", "Đăng ký")])
def test_the_real_auth_pages_use_the_layout_and_start_a_session(
    client: TestClient, path: str, title: str
) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "cq_session" in response.headers["set-cookie"]
    html = response.text
    on_the_layout(html)
    assert soup(html).title.get_text() == f"{title} - CampusQuest"
    token = TOKEN_RE.search(html).group(1)
    assert token
    assert json_header(html) == token  # the same token is on <body hx-headers>
    page = soup(html)
    assert page.select_one("#site-nav") is not None
    assert page.select_one(".site-user") is None  # not logged in
    assert page.select_one('form[action="/logout"]') is None


def json_header(html: str) -> str:
    return json.loads(soup(html).body["hx-headers"])["X-CSRF-Token"]


def test_the_register_link_with_a_next_survives_the_real_route(client: TestClient) -> None:
    html = client.get("/login", params={"next": "/tracker"}).text
    assert 'name="next" value="/tracker"' in html
    assert 'href="/register?next=/tracker"' in html
    assert 'name="next"' not in client.get("/login", params={"next": "https://evil.example/"}).text
