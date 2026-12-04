"""Production OAuth config audit and Google token revocation (invalid_grant) tests (Plan 2)."""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.contracts.common import CurrentUser
from app.contracts.enums import CalendarStatus
from app.core.deps import csrf_protect, get_db, require_user
from app.core.errors import CalendarAuthExpiredError
from app.core.templating import templates
from app.main import create_app
from app.modules.calendar import google_client, oauth, service
from tests.unit.calendar.conftest import CalEnv, vn

TOKEN_URL = "https://oauth2.googleapis.com/token"
PROD_REDIRECT_URI = "https://campusquest.example.id.vn/calendar/oauth/callback"


def _real_client() -> google_client.RealGoogleClient:
    return google_client.RealGoogleClient(
        client_id="prod-cid",
        client_secret="prod-csec",
        redirect_uri=PROD_REDIRECT_URI,
        retry_delays=(0.0,),
    )


def _make_app_client(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, CurrentUser]:
    user = CurrentUser(id=cal_env.user(), email="sv@example.com", display_name="Sinh viên")
    settings = Settings(
        _env_file=None,
        secret_key="p" * 32,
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
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[csrf_protect] = lambda: None
    return TestClient(app, follow_redirects=False), user


def test_real_client_uses_configured_https_redirect_uri_and_minimal_scopes(
    cal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    del cal_env
    monkeypatch.setenv("GOOGLE_CALENDAR_MODE", "real")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "prod-cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "prod-csec")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", PROD_REDIRECT_URI)
    get_settings.cache_clear()

    client = google_client.get_client()
    assert isinstance(client, google_client.RealGoogleClient)
    auth_url = client.authorization_url("state-1", "challenge-1")
    qs = parse_qs(urlsplit(auth_url).query)
    assert qs["redirect_uri"] == [PROD_REDIRECT_URI]
    assert "localhost" not in auth_url
    assert qs["scope"][0].split() == [oauth.FREEBUSY_SCOPE, oauth.CALENDAR_LIST_SCOPE]

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "acc-prod",
                    "refresh_token": "ref-prod",
                    "expires_in": 3600,
                    "scope": " ".join(oauth.SCOPES),
                },
            )
        )
        client.exchange_code("code-1", "ver-1")
        body = parse_qs(route.calls[0].request.content.decode("utf-8"))
        assert body["redirect_uri"] == [PROD_REDIRECT_URI]


def test_real_google_client_refresh_on_invalid_grant_raises_auth_expired(cal_clock) -> None:
    del cal_clock
    client = _real_client()
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                400,
                json={
                    "error": "invalid_grant",
                    "error_description": "Token has been expired or revoked.",
                },
            )
        )
        with pytest.raises(CalendarAuthExpiredError):
            client.refresh("revoked-refresh-token")


def test_real_google_client_exchange_code_invalid_grant_and_callback_redirect(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _real_client()
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        with pytest.raises(CalendarAuthExpiredError):
            client.exchange_code("revoked-code", "ver-1")

    web, _ = _make_app_client(cal_env, monkeypatch)
    start = web.post("/calendar/connect", data={"next": "/calendar/settings"})
    assert start.status_code == 303
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    assert oauth.OAUTH_COOKIE_NAME in web.cookies

    google_client.set_client(_real_client())
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        cb = web.get(f"/calendar/oauth/callback?code=revoked-code&state={state}")

    assert cb.status_code == 303
    assert cb.headers["location"] == "/calendar/settings?notice=oauth_error"
    set_cookie = "\n".join(cb.headers.get_list("set-cookie"))
    assert f"{oauth.OAUTH_COOKIE_NAME}=" in set_cookie
    assert "Max-Age=0" in set_cookie


def test_service_sync_busy_intervals_invalid_grant_marks_expired_and_keeps_intervals(
    cal_env: CalEnv, db
) -> None:
    uid = cal_env.user()
    _, state, verifier = service.start_oauth(uid)
    service.finish_oauth(db, uid, "fake-code", state, state, verifier)
    before = service.list_busy_intervals(db, uid, vn(2026, 11, 12, 0, 0), vn(2027, 1, 15, 0, 0))
    assert len(before) > 0

    google_client.set_client(_real_client())
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        result = service.sync_busy_intervals(db, uid)

    assert result.ok is False
    assert result.error_code == CalendarAuthExpiredError.CODE
    assert result.interval_count == len(before)
    conn = service.get_connection(db, uid)
    assert conn is not None and conn.status == CalendarStatus.EXPIRED
    assert conn.busy_interval_count == len(before)
    after = service.list_busy_intervals(db, uid, vn(2026, 11, 12, 0, 0), vn(2027, 1, 15, 0, 0))
    assert after == before


def test_get_calendar_list_calendars_invalid_grant_marks_expired_and_renders_banner(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    web, user = _make_app_client(cal_env, monkeypatch)
    start = web.post("/calendar/connect", data={"next": "/calendar/settings"})
    cb_url = urlsplit(start.headers["location"])
    assert web.get(f"{cb_url.path}?{cb_url.query}").status_code == 303

    google_client.set_client(_real_client())
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        page = web.get("/calendar/settings")

    assert page.status_code == 200
    assert "Kết nối Google Calendar đã hết hạn — Kết nối lại." in page.text
    assert "Kết nối lại Google Calendar" in page.text
    assert "@student.hcmus.edu.vn" in page.text
    with cal_env.session() as db:
        conn = service.get_connection(db, user.id)
        assert conn is not None and conn.status == CalendarStatus.EXPIRED


def test_post_calendar_sync_invalid_grant_redirects_html_and_htmx(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    web, _ = _make_app_client(cal_env, monkeypatch)
    start = web.post("/calendar/connect", data={"next": "/calendar/settings"})
    cb_url = urlsplit(start.headers["location"])
    assert web.get(f"{cb_url.path}?{cb_url.query}").status_code == 303

    google_client.set_client(_real_client())
    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        html_sync = web.post("/calendar/sync")

    assert html_sync.status_code == 303
    assert html_sync.headers["location"] == "/calendar/settings?notice=expired"

    with respx.mock(assert_all_called=True) as mock:
        mock.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        htmx_sync = web.post("/calendar/sync", headers={"HX-Request": "true"})

    assert htmx_sync.status_code == 200
    assert htmx_sync.headers["HX-Redirect"] == "/calendar/settings?notice=expired"


def test_calendar_settings_shows_school_workspace_fallback_notice(
    cal_env: CalEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    web, _ = _make_app_client(cal_env, monkeypatch)
    page = web.get("/calendar/settings")
    assert page.status_code == 200
    assert "@student.hcmus.edu.vn" in page.text
    assert 'href="/profile"' in page.text
