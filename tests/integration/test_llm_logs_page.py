"""GET /dev/llm-logs (T1.6 chunk D): flag, login, content, escaping, paging. Needs PostgreSQL.

Owner: M1 | Status: implemented (T1.6 chunk D)
Uses the fixtures of tests/integration/conftest.py. The route has no per-user data, so it needs no
AuthzCase; test_authz.py's sweep already proves it requires a login.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.models.platform import LLMCallLog, User
from tests.integration.conftest import SECRET_KEY

PATH = "/dev/llm-logs"
BASE_TIME = datetime(2026, 11, 19, 3, 0, 0, tzinfo=UTC)  # 10:00 in Asia/Ho_Chi_Minh


@pytest.fixture
def app_settings() -> Settings:
    """Overrides the conftest fixture: the log page is switched ON in this module."""
    return Settings(_env_file=None, secret_key=SECRET_KEY, show_llm_log_page=True)


def add_logs(session_factory: sessionmaker[Session], count: int, **overrides: object) -> None:
    """Insert `count` rows; row i is i minutes after BASE_TIME (higher i = newer)."""
    with session_factory() as db:
        for i in range(count):
            values: dict[str, object] = {
                "purpose": LLMPurpose.EXTRACTION.value,
                "model_id": "model-a",
                "prompt_version": "extraction/v1",
                "input_hash": "f" * 64,
                "cache_hit": False,
                "latency_ms": 100 + i,
                "status": LLMCallStatus.OK.value,
                "created_at": BASE_TIME + timedelta(minutes=i),
            }
            values.update(overrides)
            db.add(LLMCallLog(**values))
        db.commit()


def test_anonymous_visitor_is_redirected_to_login(make_client: Callable[..., TestClient]) -> None:
    response = make_client().get(PATH)
    assert response.status_code == 303 and response.headers["location"].startswith("/login")


@pytest.fixture
def flag_off_app(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    from app.core import deps
    from app.main import create_app

    monkeypatch.setattr(deps, "get_session_factory", lambda: session_factory)
    settings = Settings(_env_file=None, secret_key=SECRET_KEY, show_llm_log_page=False)
    return TestClient(create_app(settings), follow_redirects=False, raise_server_exceptions=False)


def test_flag_off_returns_404_after_login(
    flag_off_app: TestClient,
    session_factory: sessionmaker[Session],
) -> None:
    from app.core.security import hash_password

    add_logs(session_factory, 3)
    with session_factory() as db:
        db.add(User(email="dev@example.com", password_hash=hash_password("correct-horse-battery")))
        db.commit()
    token = re.search(r'name="csrf_token" value="([^"]*)"', flag_off_app.get("/login").text).group(
        1
    )
    login = flag_off_app.post(
        "/login",
        data={"csrf_token": token, "email": "dev@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 303
    response = flag_off_app.get(PATH)
    assert response.status_code == 404
    assert "model-a" not in response.text
    anonymous = TestClient(flag_off_app.app, follow_redirects=False, raise_server_exceptions=False)
    assert anonymous.get(PATH).status_code == 303


def test_empty_log_shows_a_message(login_as: Callable[..., TestClient]) -> None:
    response = login_as("dev@example.com").get(PATH)
    assert response.status_code == 200
    assert "Chưa có lượt gọi LLM nào." in response.text
    assert response.headers["cache-control"] == "no-store"


def test_rows_show_the_requested_columns_and_nothing_else(
    login_as: Callable[..., TestClient], session_factory: sessionmaker[Session]
) -> None:
    owner = uuid4()
    with session_factory() as db:
        db.add(User(id=owner, email="timetable-user@example.com", password_hash="x"))
        db.commit()
    add_logs(
        session_factory,
        1,
        purpose="timetable",
        prompt_version="timetable/v1",
        user_id=owner,
        cache_hit=True,
        status="error",
        error="ClientError (429)",
        input_hash="deadbeef" * 8,
    )
    html = login_as("dev@example.com").get(PATH).text
    headers = re.findall(r"<th>(.*?)</th>", html)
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
    cells = re.findall(r"<td>(.*?)</td>", html)
    assert cells == [
        "19/11/2026 10:00:00",
        "timetable",
        "model-a",
        "timetable/v1",
        "Có",
        "100",
        "error",
        "ClientError (429)",
    ]
    assert "deadbeef" not in html  # the input hash is not shown
    assert str(owner) not in html and "timetable-user@example.com" not in html


def test_missing_values_show_a_dash(
    login_as: Callable[..., TestClient], session_factory: sessionmaker[Session]
) -> None:
    add_logs(session_factory, 1, purpose="embedding", prompt_version=None)
    cells = re.findall(r"<td>(.*?)</td>", login_as("dev@example.com").get(PATH).text)
    assert cells[3] == "—" and cells[7] == "—"


def test_values_are_escaped(
    login_as: Callable[..., TestClient], session_factory: sessionmaker[Session]
) -> None:
    add_logs(session_factory, 1, model_id="<script>alert(1)</script>", error="<b>boom</b>")
    html = login_as("dev@example.com").get(PATH).text
    assert "<script>alert(1)</script>" not in html and "<b>boom</b>" not in html
    assert "&lt;script&gt;" in html


def test_newest_rows_come_first_and_pages_hold_50(
    login_as: Callable[..., TestClient], session_factory: sessionmaker[Session]
) -> None:
    add_logs(session_factory, 60)
    client = login_as("dev@example.com")
    first = client.get(PATH).text
    latencies = [int(x) for x in re.findall(r"<td>(\d+)</td>", first)]
    assert latencies == list(range(159, 109, -1))  # newest (i=59) first, 50 rows
    assert "?page=2" in first and "?page=0" not in first
    second = client.get(PATH, params={"page": 2}).text
    assert [int(x) for x in re.findall(r"<td>(\d+)</td>", second)] == list(range(109, 99, -1))
    assert "?page=1" in second and "?page=3" not in second


@pytest.mark.parametrize("page", ["0", "-1", "abc", "100001"])
def test_bad_page_numbers_are_rejected(login_as: Callable[..., TestClient], page: str) -> None:
    assert login_as("dev@example.com").get(PATH, params={"page": page}).status_code == 422
