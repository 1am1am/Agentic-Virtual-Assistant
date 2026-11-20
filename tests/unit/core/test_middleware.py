"""app/core/middleware.py and app/core/templating.py: request ID, localhost redirect, error pages.

No database: only GET routes and a patched ``ping_db``. Login redirects and CSRF are in test_deps.py.
"""

import re
from http.cookies import SimpleCookie

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.core import security
from app.core.errors import NotFoundError, ValidationError
from app.core.middleware import REQUEST_ID_HEADER, login_url
from app.core.security import SESSION_COOKIE_NAME, SessionData
from app.core.templating import csrf_context, templates
from app.main import create_app

KEY = "k" * 32
GENERIC_500_VI = "Đã xảy ra lỗi không mong muốn. Vui lòng thử lại sau."
HTMX = {"HX-Request": "true"}


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr("app.main.ping_db", lambda: True)
    application = create_app(Settings(_env_file=None, secret_key=KEY))

    @application.get("/boom")
    def boom() -> None:
        raise RuntimeError("SECRET-xyz boom")

    @application.get("/missing")
    def missing() -> None:
        raise NotFoundError()

    @application.get("/invalid")
    def invalid() -> None:
        raise ValidationError(details={"title": "Tiêu đề không được để trống."})

    @application.get("/xss")
    def xss() -> None:
        raise NotFoundError("<script>alert(1)</script>")

    @application.get("/num")
    def num(n: int) -> dict[str, int]:
        return {"n": n}

    @application.post("/post-only")
    def post_only() -> dict[str, bool]:
        return {"ok": True}

    return application


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app, follow_redirects=False, raise_server_exceptions=False)


# ------------------------------------------------------------------------- request ID


def test_every_response_has_a_32_hex_request_id(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers[REQUEST_ID_HEADER])


def test_request_ids_are_unique_per_request(client: TestClient) -> None:
    ids = {client.get("/health").headers[REQUEST_ID_HEADER] for _ in range(5)}
    assert len(ids) == 5


def test_an_incoming_request_id_is_ignored(client: TestClient) -> None:
    response = client.get("/health", headers={REQUEST_ID_HEADER: "evil\r\nX-Injected: 1"})
    assert "evil" not in response.headers[REQUEST_ID_HEADER]
    assert "x-injected" not in response.headers


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/missing", 404),
        ("/does-not-exist", 404),
        ("/invalid", 422),
        ("/num?n=abc", 422),
        ("/post-only", 405),
        ("/boom", 500),
        ("/static/does-not-exist.css", 404),
    ],
)
def test_request_id_is_on_error_responses_and_shown_in_the_page(
    client: TestClient, path: str, status: int
) -> None:
    response = client.get(path)
    assert response.status_code == status
    request_id = response.headers[REQUEST_ID_HEADER]
    assert re.fullmatch(r"[0-9a-f]{32}", request_id)
    assert request_id in response.text  # "Mã yêu cầu: <id>" so a user can quote it


def test_request_id_is_on_the_localhost_redirect(app: FastAPI) -> None:
    response = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False).get("/x")
    assert response.status_code == 307
    assert REQUEST_ID_HEADER in response.headers


# ------------------------------------------------------------------- localhost redirect


def test_127_0_0_1_redirects_to_localhost_keeping_port_path_and_query(app: FastAPI) -> None:
    http = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
    response = http.get("/activities/abc?x=1&y=a%20b")
    assert response.status_code == 307
    assert response.headers["location"] == "http://localhost:8000/activities/abc?x=1&y=a%20b"


def test_a_post_to_127_0_0_1_is_redirected_with_307_so_the_method_is_kept(app: FastAPI) -> None:
    http = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
    response = http.post("/post-only")
    assert response.status_code == 307
    assert response.headers["location"] == "http://localhost:8000/post-only"


def test_health_is_not_redirected_so_container_health_checks_work(app: FastAPI) -> None:
    http = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
    assert http.get("/health").status_code == 200


@pytest.mark.parametrize("host", ["http://localhost:8000", "http://testserver"])
def test_other_hosts_are_not_redirected(app: FastAPI, host: str) -> None:
    http = TestClient(app, base_url=host, follow_redirects=False)
    assert http.get("/health").status_code == 200


def test_the_redirect_target_never_comes_from_the_host_header(app: FastAPI) -> None:
    """Only the literal host 127.0.0.1 redirects, and always to the fixed host 'localhost'."""
    http = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
    response = http.get("/x", headers={"Host": "127.0.0.1:8000"})
    assert response.headers["location"].startswith("http://localhost:8000/")
    other = TestClient(app, base_url="http://evil.example", follow_redirects=False)
    assert other.get("/health").status_code == 200  # not a redirect to anywhere


# --------------------------------------------------------------------------- error pages


def test_app_error_page_has_message_status_and_a_home_link(client: TestClient) -> None:
    response = client.get("/missing")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert NotFoundError.DEFAULT_MESSAGE_VI in response.text
    assert "<html" in response.text
    assert 'href="/"' in response.text


def test_validation_app_error_lists_the_field_messages(client: TestClient) -> None:
    response = client.get("/invalid")
    assert response.status_code == 422
    assert "Tiêu đề không được để trống." in response.text


def test_htmx_gets_a_fragment_not_a_page(client: TestClient) -> None:
    response = client.get("/missing", headers=HTMX)
    assert response.status_code == 404
    assert NotFoundError.DEFAULT_MESSAGE_VI in response.text
    assert "<html" not in response.text
    assert 'role="alert"' in response.text


def test_error_message_is_escaped(client: TestClient) -> None:
    response = client.get("/xss")
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;" in response.text


def test_unknown_path_and_wrong_method_have_vietnamese_messages(client: TestClient) -> None:
    assert NotFoundError.DEFAULT_MESSAGE_VI in client.get("/nope").text
    wrong_method = client.get("/post-only")
    assert "không được hỗ trợ" in wrong_method.text
    assert "POST" in wrong_method.headers["allow"]


def test_request_validation_error_never_echoes_the_submitted_value(client: TestClient) -> None:
    response = client.get("/num?n=SECRET-abc")
    assert response.status_code == 422
    assert "SECRET-abc" not in response.text
    assert "SECRET-abc" not in response.headers.get("location", "")
    assert "còn thiếu hoặc không hợp lệ" in response.text


def test_unexpected_exception_is_a_generic_500_without_the_exception_text(
    client: TestClient,
) -> None:
    response = client.get("/boom")
    assert response.status_code == 500
    assert GENERIC_500_VI in response.text
    assert "SECRET-xyz" not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text


def test_error_pages_still_render_when_secret_key_is_missing() -> None:
    """Rendering an error must not depend on a healthy configuration."""
    bare = create_app(Settings(_env_file=None))
    response = TestClient(bare, raise_server_exceptions=False).get("/nope")
    assert response.status_code == 404
    assert NotFoundError.DEFAULT_MESSAGE_VI in response.text


def test_api_docs_are_switched_off(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# ------------------------------------------------------------------------------- helpers


def test_login_url_encodes_the_return_path() -> None:
    assert login_url(None) == "/login"
    assert login_url("") == "/login"
    assert login_url("/tracker") == "/login?next=%2Ftracker"
    assert login_url("/tracker?a=1&b=2") == "/login?next=%2Ftracker%3Fa%3D1%26b%3D2"


# --------------------------------------------------------------------------- templating


def _request(app: FastAPI, cookie_value: str | None = None, session: SessionData | None = None):
    headers = []
    if cookie_value is not None:
        headers.append((b"cookie", f"{SESSION_COOKIE_NAME}={cookie_value}".encode()))
    scope: dict[str, object] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "query_string": b"",
        "app": app,
    }
    request = Request(scope)
    if session is not None:
        request.state.session = session
    return request


def test_csrf_context_prefers_the_session_set_on_the_request(app: FastAPI) -> None:
    request = _request(app, session=SessionData(csrf="s" * 43))
    assert csrf_context(request) == {"csrf_token": "s" * 43, "csrf_field_name": "csrf_token"}


def test_csrf_context_reads_the_cookie(app: FastAPI) -> None:
    response = Response()
    data = security.issue_session(response, Settings(_env_file=None, secret_key=KEY))
    value = SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME].value
    assert csrf_context(_request(app, cookie_value=value))["csrf_token"] == data.csrf


def test_csrf_context_is_empty_without_a_valid_session(app: FastAPI) -> None:
    assert csrf_context(_request(app))["csrf_token"] == ""
    assert csrf_context(_request(app, cookie_value="garbage"))["csrf_token"] == ""


def test_csrf_context_does_not_crash_without_a_secret_key() -> None:
    bare = create_app(Settings(_env_file=None))
    assert csrf_context(_request(bare, cookie_value="x"))["csrf_token"] == ""


def test_templates_escape_html_in_files_and_in_strings() -> None:
    """Starlette's environment uses select_autoescape: .html files and string templates escape."""
    assert templates.env.from_string("{{ value }}").render(value="<b>") == "&lt;b&gt;"
    page = templates.get_template("error.html").render(
        fragment=True, message_vi="<b>x</b>", details=[], request_id="r"
    )
    assert "&lt;b&gt;x&lt;/b&gt;" in page
