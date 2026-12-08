"""Route tests for /calendar/settings, OAuth callback, /partials/add-to-calendar, and .ics download."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.contracts.common import CurrentUser
from app.contracts.enums import ParticipationStatus
from app.core.deps import csrf_protect, get_db, require_user
from app.core.errors import CalendarAuthExpiredError, CalendarUnavailableError
from app.core.templating import templates
from app.main import create_app
from app.modules.calendar import google_client
from app.modules.calendar import web as calendar_web
from tests.unit.calendar.conftest import CalEnv, make_activity, make_session, vn


class _Users:
    def __init__(self, env: CalEnv) -> None:
        self.alice = CurrentUser(id=env.user(), email="alice@example.com", display_name="Alice")
        self.bob = CurrentUser(id=env.user(), email="bob@example.com", display_name="Bob")
        self.current = self.alice


@pytest.fixture
def web_setup(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _Users, CalEnv]]:
    users = _Users(cal_env)
    settings = Settings(
        _env_file=None,
        secret_key="c" * 32,
        google_calendar_mode="fake",
        calendar_token_key=get_settings().calendar_token_key.get_secret_value(),
    )
    app = create_app(settings)
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)

    def _db() -> Iterator:
        session = cal_env.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_user] = lambda: users.current
    app.dependency_overrides[csrf_protect] = lambda: None
    client = TestClient(app, follow_redirects=False)
    yield client, users, cal_env


def test_calendar_page_connect_select_sync_and_disconnect(web_setup) -> None:
    client, _, _ = web_setup
    empty = client.get("/calendar/settings")
    assert empty.status_code == 200
    assert "Chưa kết nối" in empty.text
    assert 'href="/calendar"' in empty.text
    assert "Quay lại Lịch tháng" in empty.text
    assert '<main class="container">' in empty.text

    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    assert start.status_code == 303
    assert start.headers["location"].startswith("/calendar/oauth/callback?")
    cb_url = urlsplit(start.headers["location"])
    cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert cb.status_code == 303 and cb.headers["location"] == "/calendar/settings?notice=connected"

    connected = client.get("/calendar/settings?notice=connected")
    assert connected.status_code == 200
    assert "Đang hoạt động" in connected.text
    assert "Lịch Google" in connected.text
    assert "Lịch học cá nhân" in connected.text

    select_resp = client.post(
        "/calendar/calendars", data={"calendar_ids": ["hoc-tap@group.calendar.google.com"]}
    )
    assert select_resp.status_code == 303
    assert select_resp.headers["location"] == "/calendar/settings?notice=calendars_saved"

    htmx_sync = client.post("/calendar/sync", headers={"HX-Request": "true"})
    assert htmx_sync.status_code == 200
    assert htmx_sync.headers.get("HX-Trigger") == "calendarChanged"
    assert "<html" not in htmx_sync.text

    disc = client.post("/calendar/disconnect")
    assert disc.status_code == 303
    assert disc.headers["location"] == "/calendar/settings?notice=disconnected"
    assert "Chưa kết nối" in client.get("/calendar/settings").text


def test_oauth_callback_denied_invalid_state_and_custom_next(web_setup) -> None:
    client, _, _ = web_setup
    bad = client.get("/calendar/oauth/callback?code=x&state=bad")
    assert bad.status_code == 422

    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    state = urlsplit(start.headers["location"]).query.split("state=")[1].split("&")[0]
    denied = client.get(f"/calendar/oauth/callback?error=access_denied&state={state}")
    assert denied.status_code == 303
    assert denied.headers["location"] == "/calendar/settings?notice=denied"
    page = client.get("/calendar/settings?notice=denied")
    assert "Bạn chưa cấp quyền" in page.text

    # Custom safe_next targets like /onboarding?step=3 or /calendar stay supported.
    custom_start = client.post("/calendar/connect", data={"next": "/onboarding?step=3"})
    cb_url = urlsplit(custom_start.headers["location"])
    custom_cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert custom_cb.status_code == 303
    assert custom_cb.headers["location"] == "/onboarding?step=3"


def test_add_to_calendar_partial_and_ics_download(
    web_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, _ = web_setup
    s1 = make_session(
        vn(2026, 11, 25, 8, 0).astimezone(UTC), label="<script>alert(1)</script> Ca 1"
    )
    s2 = make_session(vn(2026, 11, 26, 8, 0).astimezone(UTC), label="Ca 2")
    act = make_activity(title="<script>alert(1)</script> Workshop", sessions=[s1, s2])
    pid = uuid4()
    selected: list = [s2.id]

    def get_p(db, uid, requested_pid):
        del db
        if uid != users.alice.id or requested_pid != pid:
            from app.core.errors import NotFoundError

            raise NotFoundError()
        return type(
            "P",
            (),
            {
                "id": pid,
                "activity": act,
                "status": ParticipationStatus.PLANNED,
                "selected_session_ids": selected,
            },
        )()

    monkeypatch.setattr(calendar_web.tracker_service, "get_participation", get_p)
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)

    partial = client.get(f"/partials/add-to-calendar/{pid}", headers={"HX-Request": "true"})
    assert partial.status_code == 200
    assert "<script>alert(1)</script>" not in partial.text
    assert "Ca+2" in partial.text
    assert "https://calendar.google.com/calendar/render?" in partial.text
    assert f"session_id={s2.id}" in partial.text
    assert "alice@example.com" not in partial.text

    selected[:] = []  # all sessions -> labels shown in HTML and XSS-escaped
    multi = client.get(f"/partials/add-to-calendar/{pid}", headers={"HX-Request": "true"})
    assert multi.status_code == 200
    assert "<script>alert(1)</script>" not in multi.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Ca 1" in multi.text
    assert "(Ca 2)" in multi.text

    users.current = users.bob
    assert client.get(f"/partials/add-to-calendar/{pid}").status_code == 404
    users.current = users.alice

    ics_resp = client.get(f"/activities/{act.id}/calendar.ics?session_id={s2.id}")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert f"{s2.id}@campusquest.local" in ics_resp.text


def test_tracker_offers_all_day_google_draft_for_the_selected_untimed_session(
    web_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = web_setup
    saturday = make_session(vn(2026, 12, 12, 0, 0).astimezone(UTC), has_time=False, label="Buổi 1")
    sunday = make_session(vn(2026, 12, 13, 8, 0).astimezone(UTC), label="Buổi 3")
    act = make_activity(title="Khóa đào tạo Agentic AI", sessions=[saturday, sunday])
    participation = SimpleNamespace(activity=act, selected_session_ids=[saturday.id])
    monkeypatch.setattr(
        calendar_web.tracker_service, "get_participation", lambda *args: participation
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda *args, **kwargs: act)

    response = client.get(f"/partials/add-to-calendar/{uuid4()}", headers={"HX-Request": "true"})
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    links = soup.select('a[href^="https://calendar.google.com/"]')
    assert len(links) == 1
    assert "cả ngày" in links[0].get_text(strip=True)
    assert soup.select_one("button[disabled]") is None
    params = parse_qs(urlsplit(links[0]["href"]).query)
    assert params["dates"] == ["20261212/20261213"]
    assert params["text"] == ["Khóa đào tạo Agentic AI — Buổi 1"]
    assert "chưa công bố giờ" in params["details"][0]
    assert "Chưa rõ giờ" in soup.get_text()


def test_add_to_calendar_disabled_when_time_unknown(
    web_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, _ = web_setup
    act = make_activity(title="Hoạt động chưa rõ giờ", start_at=None, start_has_time=False)
    pid = uuid4()
    fake_participation = type(
        "P",
        (),
        {
            "id": pid,
            "activity": act,
            "status": ParticipationStatus.PLANNED,
            "selected_session_ids": [],
        },
    )()
    monkeypatch.setattr(
        calendar_web.tracker_service, "get_participation", lambda db, uid, p_id: fake_participation
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)

    partial = client.get(f"/partials/add-to-calendar/{pid}")
    assert partial.status_code == 200
    assert "Chưa rõ thời gian nên chưa thể thêm vào lịch" in partial.text
    assert "disabled" in partial.text
    assert client.get(f"/activities/{act.id}/calendar.ics").status_code == 422


def test_missing_token_key_disables_connect_and_avoids_callback_503(
    web_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = web_setup
    # First obtain a valid OAuth cookie while configured, then clear CALENDAR_TOKEN_KEY
    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    assert start.status_code == 303
    cb_url = urlsplit(start.headers["location"])

    monkeypatch.setenv("CALENDAR_TOKEN_KEY", "")
    get_settings.cache_clear()

    page = client.get("/calendar/settings")
    assert page.status_code == 200
    assert "Chưa cấu hình Google Calendar" in page.text
    assert "CALENDAR_TOKEN_KEY" in page.text
    assert 'action="/calendar/connect"' not in page.text

    assert client.post("/calendar/connect", data={"next": "/calendar/settings"}).status_code == 503

    cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert cb.status_code == 303
    assert cb.headers["location"] == "/calendar/settings?notice=not_configured"
    notice_page = client.get("/calendar/settings?notice=not_configured")
    assert notice_page.status_code == 200
    assert "CALENDAR_TOKEN_KEY" in notice_page.text


def test_oauth_callback_reports_sync_failure_and_missing_scope(web_setup) -> None:
    client, _, _ = web_setup

    class FailingSyncClient(google_client.FakeGoogleClient):
        def free_busy(self, access_token, calendar_ids, start, end):
            del access_token, calendar_ids, start, end
            raise CalendarUnavailableError()

    google_client.set_client(FailingSyncClient())
    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    cb_url = urlsplit(start.headers["location"])
    cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert cb.status_code == 303
    assert cb.headers["location"] == "/calendar/settings?notice=connected_sync_failed"
    page = client.get("/calendar/settings?notice=connected_sync_failed")
    assert "chưa đồng bộ được lịch bận lúc này" in page.text

    # Reconnect cleanly then verify granular consent missing_freebusy returns notice=denied
    google_client.set_client(None)
    client.post("/calendar/disconnect")
    start2 = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    state2 = urlsplit(start2.headers["location"]).query.split("state=")[1].split("&")[0]
    denied_scope = client.get(f"/calendar/oauth/callback?code=no_freebusy&state={state2}")
    assert denied_scope.status_code == 303
    assert denied_scope.headers["location"] == "/calendar/settings?notice=denied"
    assert "Chưa kết nối" in client.get("/calendar/settings").text


def test_htmx_sync_expiry_triggers_hx_redirect(web_setup) -> None:
    client, _, _ = web_setup
    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    cb_url = urlsplit(start.headers["location"])
    client.get(f"{cb_url.path}?{cb_url.query}")

    class ExpiredClient(google_client.FakeGoogleClient):
        def refresh(self, refresh_token: str):
            del refresh_token
            raise CalendarAuthExpiredError()

    google_client.set_client(ExpiredClient())
    resp = client.post("/calendar/sync", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert resp.headers.get("HX-Redirect") == "/calendar/settings?notice=expired"
    expired_page = client.get("/calendar/settings?notice=expired")
    assert "Đã hết hạn" in expired_page.text
