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
from app.models.calendar import CalendarEventLink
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


@pytest.mark.parametrize(
    "origin",
    [
        "/calendar?month=2026-12&layers=tracked,busy&day=2026-12-13",
        "/recommendations?campus=online&period=week",
    ],
)
def test_calendar_settings_preserve_origin_through_oauth_and_disconnect(web_setup, origin) -> None:
    client, _, _ = web_setup
    page = client.get("/calendar/settings", params={"next": origin})
    html = BeautifulSoup(page.text, "html.parser")
    assert html.select_one("a.cq-return")["href"] == origin
    hidden = html.select_one('form[action="/calendar/connect"] input[name="next"]')
    assert hidden["value"] == origin
    start = client.post("/calendar/connect", data={"next": hidden["value"]})
    callback = client.get(start.headers["location"])
    assert callback.status_code == 303
    assert callback.headers["location"] == origin

    page = client.get("/calendar/settings", params={"next": origin})
    form = BeautifulSoup(page.text, "html.parser").select_one(
        'form[action^="/calendar/disconnect"]'
    )
    result = client.post(form["action"])
    assert result.status_code == 303
    redirect = urlsplit(result.headers["location"])
    assert redirect.path == "/calendar/settings"
    assert parse_qs(redirect.query) == {"notice": ["disconnected"], "next": [origin]}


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
    assert "Tạm thời chưa thể kết nối Google Calendar" in page.text
    assert 'href="/profile#busy-slots"' in page.text
    assert "CALENDAR_TOKEN_KEY" not in page.text
    assert 'action="/calendar/connect"' not in page.text

    assert client.post("/calendar/connect", data={"next": "/calendar/settings"}).status_code == 503

    cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert cb.status_code == 303
    assert cb.headers["location"] == "/calendar/settings?notice=not_configured"
    notice_page = client.get("/calendar/settings?notice=not_configured")
    assert notice_page.status_code == 200
    assert "CALENDAR_TOKEN_KEY" not in notice_page.text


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


# ----------------------------------------------------------------- automatic event sync (P6.5)


@pytest.fixture
def sync_web(web_setup, monkeypatch: pytest.MonkeyPatch):
    """web_setup + a recorded backfill and a push that never leaves the process."""
    client, users, env = web_setup
    google_client.set_client(
        google_client.FakeGoogleClient()
    )  # one shared fake; conftest resets it
    backfills: list = []
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "resync_calendar_events",
        lambda db, uid: backfills.append(uid) or 0,
    )
    pushes: list = []
    monkeypatch.setattr(
        calendar_web.service,
        "push_pending_events",
        lambda now, *, user_id=None, limit=200: pushes.append(user_id) or 0,
    )
    return client, users, env, backfills, pushes


def _follow(client: TestClient, response) -> object:
    url = urlsplit(response.headers["location"])
    return client.get(f"{url.path}?{url.query}")


def _connect(client: TestClient) -> None:
    start = client.post("/calendar/connect", data={"next": "/calendar/settings"})
    assert _follow(client, start).status_code == 303


def test_enable_without_a_connection_asks_to_connect_first(sync_web) -> None:
    client, *_ = sync_web
    resp = client.post("/calendar/event-sync/enable")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar/settings?notice=connect_first"


def test_enable_runs_the_extra_consent_then_creates_the_calendar_and_backfills(sync_web) -> None:
    client, users, _, backfills, pushes = sync_web
    _connect(client)
    client.post("/calendar/calendars", data={"calendar_ids": ["hoc-tap@group.calendar.google.com"]})

    start = client.post("/calendar/event-sync/enable")
    assert start.status_code == 303
    assert start.headers["location"].startswith("/calendar/oauth/callback?")
    assert "code=fake-code-events" in start.headers["location"]
    assert backfills == []  # nothing happens before the consent comes back

    done = _follow(client, start)
    assert done.status_code == 303
    assert done.headers["location"] == "/calendar/settings?notice=event_sync_on"
    assert backfills == [users.alice.id] and pushes == [users.alice.id]

    fake = google_client.get_client()
    assert len(fake.calendars) >= 1
    page = client.get("/calendar/settings?notice=event_sync_on")
    assert "Đang bật" in page.text
    # the busy-time calendar choice survives the second consent
    assert "hoc-tap@group.calendar.google.com" in page.text


def test_enable_with_the_scope_already_granted_skips_oauth(sync_web) -> None:
    client, users, _, backfills, _ = sync_web
    _connect(client)
    first = client.post("/calendar/event-sync/enable")
    _follow(client, first)
    client.post("/calendar/event-sync/disable", data={"delete_calendar": "0"})
    again = client.post("/calendar/event-sync/enable")
    assert again.status_code == 303
    assert again.headers["location"] == "/calendar/settings?notice=event_sync_on"
    assert backfills[-1] == users.alice.id


def test_disable_with_and_without_deleting_the_google_calendar(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))
    fake = google_client.get_client()
    created = set(fake.calendars)
    assert created

    keep = client.post("/calendar/event-sync/disable", data={"delete_calendar": "0"})
    assert keep.headers["location"] == "/calendar/settings?notice=event_sync_off"
    assert created <= set(fake.calendars)  # the calendar is kept

    client.post("/calendar/event-sync/enable")
    drop = client.post("/calendar/event-sync/disable", data={"delete_calendar": "1"})
    assert drop.headers["location"] == "/calendar/settings?notice=event_sync_off"
    assert not any(cid in fake.calendars for cid in created if cid.startswith("cq"))


def test_disconnect_can_delete_the_app_calendar_too(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))
    fake = google_client.get_client()
    before = len(fake.calendars)
    resp = client.post("/calendar/disconnect", data={"delete_calendar": "1"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar/settings?notice=disconnected"
    assert len(fake.calendars) < before
    assert "Chưa kết nối" in client.get("/calendar/settings").text


def test_settings_card_shows_state_retry_and_never_leaks_ids_or_tokens(sync_web) -> None:
    from sqlalchemy import select

    from app.models.calendar import CalendarConnection

    client, users, env, *_ = sync_web
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))
    session = env.session()
    row = session.scalar(
        select(CalendarConnection).where(CalendarConnection.user_id == users.alice.id)
    )
    app_calendar_id, token = (
        row.app_calendar_id,
        bytes(row.encrypted_refresh_token).decode("latin-1"),
    )
    row.event_sync_error = "push_failed"
    session.commit()
    session.close()

    page = client.get("/calendar/settings")
    assert page.status_code == 200
    assert "Thử lại" in page.text
    assert app_calendar_id not in page.text
    assert token not in page.text
    assert "fake-refresh" not in page.text

    retry = client.post("/calendar/event-sync/retry")
    assert retry.headers["location"] == "/calendar/settings?notice=event_sync_retry"


def _partial_html(client, users, env, monkeypatch, *, state=None, **over) -> str:
    """Render the add-to-calendar partial for a fake participation; optionally seed one link."""
    fields = {
        "title": "Workshop",
        "start_at": vn(2026, 11, 28, 8),
        "end_at": vn(2026, 11, 28, 10),
        "start_has_time": True,
        **over,
    }
    act = make_activity(**fields)
    pid = uuid4()
    monkeypatch.setattr(
        calendar_web.tracker_service,
        "get_participation",
        lambda db, uid, p: type(
            "P",
            (),
            {
                "id": pid,
                "activity": act,
                "status": ParticipationStatus.PLANNED,
                "selected_session_ids": [],
            },
        )(),
    )
    monkeypatch.setattr(calendar_web.catalog_service, "get_activity", lambda db, aid, **kw: act)
    if state is not None:
        session = env.session()
        session.add(
            CalendarEventLink(
                user_id=users.current.id,
                activity_id=act.id,
                session_key="-",
                google_event_id="a" * 52,
                state=state,
            )
        )
        session.commit()
        session.close()
    return client.get(f"/partials/add-to-calendar/{pid}").text


def _sync_on(client) -> None:
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))


def test_partial_offers_the_manual_buttons_when_sync_is_off_or_has_no_link(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    off = _partial_html(client, users, env, monkeypatch)
    assert "calendar.google.com/calendar/render" in off
    _sync_on(client)
    none = _partial_html(client, users, env, monkeypatch)
    assert "calendar.google.com/calendar/render" in none
    assert "Đã tự đồng bộ" not in none


def test_partial_says_synced_and_keeps_the_ics_link(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, state="synced")
    assert "Đã tự đồng bộ vào lịch CampusQuest" in html
    assert "Tải .ics" in html
    assert "calendar.google.com/calendar/render" not in html


def test_partial_says_pending_while_the_push_is_waiting(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, state="pending_upsert")
    assert "Đang chờ đồng bộ" in html
    assert "Đã tự đồng bộ" not in html
    assert "Tải .ics" in html


def test_partial_offers_the_button_again_after_the_student_deleted_the_event(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, state="user_deleted")
    assert "Bạn đã xóa sự kiện này" in html
    assert "calendar.google.com/calendar/render" in html


def test_partial_for_a_cancelled_activity_without_an_event(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, status="cancelled")
    assert "Hoạt động đã bị hủy nên không thêm vào lịch" in html
    for text in ("Đã tự đồng bộ", "Tải .ics", "Thêm vào Google Calendar"):
        assert text not in html


def test_partial_for_a_cancelled_activity_with_a_synced_event(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, status="cancelled", state="synced")
    assert "đã được đánh dấu [Đã hủy]" in html
    assert "Tải .ics" not in html
    assert "Đã tự đồng bộ" not in html


def test_partial_for_a_cancelled_activity_when_sync_is_off(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    html = _partial_html(client, users, env, monkeypatch, status="cancelled")
    assert "Hoạt động đã bị hủy" in html
    assert "calendar.google.com" not in html
    assert "Tải .ics" not in html


_UNDATED = {"start_at": None, "end_at": None, "start_has_time": False}
_UNDATED_TEXT = "Chưa rõ thời gian nên chưa thể thêm vào lịch"


def test_undated_activity_is_never_shown_as_synced_with_sync_on(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, **_UNDATED)
    assert _UNDATED_TEXT in html
    assert "Đã tự đồng bộ" not in html
    assert "disabled" in html


def test_undated_activity_is_disabled_with_sync_off(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    html = _partial_html(client, users, env, monkeypatch, **_UNDATED)
    assert _UNDATED_TEXT in html
    assert "Đã tự đồng bộ" not in html
    assert "calendar.google.com/calendar/render" not in html


def test_activity_that_loses_its_date_stops_showing_as_synced(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    # a stale link left over from when the activity still had a date
    html = _partial_html(client, users, env, monkeypatch, state="synced", **_UNDATED)
    assert _UNDATED_TEXT in html
    assert "Đã tự đồng bộ" not in html


def test_undated_multi_session_activity_is_never_shown_as_synced(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    html = _partial_html(client, users, env, monkeypatch, state="synced", sessions=[], **_UNDATED)
    assert "Đã tự đồng bộ" not in html
    assert _UNDATED_TEXT in html


def test_event_sync_routes_need_csrf_and_are_per_user(web_setup) -> None:
    client, users, env = web_setup
    from fastapi.testclient import TestClient as _TC

    app = client.app
    del app.dependency_overrides[csrf_protect]
    for path in ("enable", "disable", "retry"):
        # no session / no token: the CSRF guard refuses before the handler runs
        assert client.post(f"/calendar/event-sync/{path}").status_code in (303, 401, 403, 422)
    app.dependency_overrides[csrf_protect] = lambda: None

    _connect(client)
    users.current = users.bob
    page = client.get("/calendar/settings")
    assert "Chưa kết nối" in page.text  # Bob sees nothing of Alice's sync
    assert isinstance(client, _TC)


# ---- reminder settings card (Plan 7 F3) ----------------------------------------------------


def _reminder_form(*rows: tuple[str, str, str, str, str]) -> dict[str, list[str]]:
    return {
        key: [row[i] for row in rows]
        for i, key in enumerate(("kind", "amount", "unit", "days_before", "at_time"))
    }


_ONE_DAY = ("before", "1", "day", "0", "08:00")
_UNUSED = ("", "", "hour", "0", "08:00")


def _stored_rules(env: CalEnv, user_id):
    from sqlalchemy import select

    from app.models.calendar import CalendarConnection

    session = env.session()
    try:
        return session.scalar(
            select(CalendarConnection.reminder_rules).where(CalendarConnection.user_id == user_id)
        )
    finally:
        session.close()


def test_reminder_card_is_hidden_without_a_connection_and_shows_defaults_after(sync_web) -> None:
    client, *_ = sync_web
    assert "Nhắc lịch" not in client.get("/calendar/settings").text
    _connect(client)
    page = client.get("/calendar/settings")
    assert (
        "Nhắc lịch" in page.text and "1 tuần trước" in page.text and "06:30 cùng ngày" in page.text
    )
    assert "<script" not in page.text.split('id="reminders"', 1)[1].split("</section>", 1)[0]
    assert "Khôi phục mặc định" not in page.text  # already default


def test_saving_valid_reminders_stores_them_and_says_sync_is_off(sync_web) -> None:
    client, users, env, backfills, pushes = sync_web
    _connect(client)
    resp = client.post("/calendar/reminders", data=_reminder_form(_ONE_DAY, _UNUSED))
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar/settings?notice=reminders_saved_sync_off"
    assert _stored_rules(env, users.alice.id) == [{"kind": "before", "minutes": 1440}]
    assert backfills == [] and pushes == []
    page = client.get("/calendar/settings")
    assert "Khôi phục mặc định" in page.text


def test_saving_the_default_set_stores_null(sync_web) -> None:
    client, users, env, *_ = sync_web
    _connect(client)
    client.post("/calendar/reminders", data=_reminder_form(_ONE_DAY))
    defaults = (
        ("before", "1", "week", "0", "08:00"),
        ("before", "1", "day", "0", "08:00"),
        ("at", "", "hour", "0", "06:30"),
        ("before", "1", "hour", "0", "08:00"),
    )
    client.post("/calendar/reminders", data=_reminder_form(*defaults))
    assert _stored_rules(env, users.alice.id) is None


def test_five_weeks_is_refused_with_a_message_and_keeps_the_input(sync_web) -> None:
    client, users, env, *_ = sync_web
    _connect(client)
    resp = client.post(
        "/calendar/reminders", data=_reminder_form(("before", "5", "week", "0", "08:00"))
    )
    assert resp.status_code == 400
    assert "Xa nhất 4 tuần trước hoạt động." in resp.text
    assert 'value="5"' in resp.text
    assert _stored_rules(env, users.alice.id) is None


def test_saving_no_reminder_at_all_is_refused(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    resp = client.post("/calendar/reminders", data=_reminder_form(_UNUSED, _UNUSED))
    assert resp.status_code == 400
    assert "Chọn ít nhất 1 mốc nhắc" in resp.text


def test_duplicate_rows_are_refused(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    resp = client.post(
        "/calendar/reminders",
        data=_reminder_form(_ONE_DAY, ("before", "24", "hour", "0", "08:00")),
    )
    assert resp.status_code == 400
    assert "Mốc này trùng với mốc phía trên." in resp.text


def test_saving_with_sync_on_requeues_and_pushes(sync_web) -> None:
    client, users, _, backfills, pushes = sync_web
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))
    backfills.clear()
    pushes.clear()
    resp = client.post("/calendar/reminders", data=_reminder_form(_ONE_DAY))
    assert resp.headers["location"] == "/calendar/settings?notice=reminders_saved"
    assert backfills == [users.alice.id] and pushes == [users.alice.id]


def test_reset_goes_back_to_the_defaults(sync_web) -> None:
    client, users, env, backfills, _ = sync_web
    _connect(client)
    _follow(client, client.post("/calendar/event-sync/enable"))
    client.post("/calendar/reminders", data=_reminder_form(_ONE_DAY))
    backfills.clear()
    resp = client.post("/calendar/reminders/reset")
    assert resp.headers["location"] == "/calendar/settings?notice=reminders_reset"
    assert _stored_rules(env, users.alice.id) is None
    assert backfills == [users.alice.id]


def test_reminder_routes_without_a_connection_ask_to_connect_first(sync_web) -> None:
    client, *_ = sync_web
    for path in ("/calendar/reminders", "/calendar/reminders/reset"):
        resp = client.post(path, data=_reminder_form(_ONE_DAY))
        assert resp.headers["location"] == "/calendar/settings?notice=connect_first"


def test_reminder_routes_need_csrf_and_a_login(web_setup) -> None:
    client, users, env = web_setup
    app = client.app
    del app.dependency_overrides[csrf_protect]
    for path in ("/calendar/reminders", "/calendar/reminders/reset"):
        assert client.post(path).status_code in (303, 401, 403, 422)
    app.dependency_overrides[csrf_protect] = lambda: None
    del app.dependency_overrides[require_user]
    for path in ("/calendar/reminders", "/calendar/reminders/reset"):
        assert client.post(path).status_code in (303, 401, 403)


# ---- default-reminder notice (Plan 7c F4) ---------------------------------------------------


def _at_row(days: int, hh_mm: str) -> tuple[str, str, str, str, str]:
    return ("at", "", "hour", str(days), hh_mm)


def _save_rules(client, *rows: tuple[str, str, str, str, str]) -> None:
    resp = client.post("/calendar/reminders", data=_reminder_form(*rows))
    assert resp.status_code == 303


_NOTICE = "tự nhắc theo mặc định"


def test_notice_when_every_custom_reminder_is_after_the_start(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    _save_rules(client, _at_row(0, "09:00"), _at_row(0, "10:00"))
    html = _partial_html(client, users, env, monkeypatch, state="synced")
    assert "mọi mốc đều sau giờ bắt đầu" in html
    assert "<strong>mặc định</strong>" in html
    assert "1 tuần trước; 1 ngày trước; 06:30 cùng ngày; 1 giờ trước" in html
    assert "/calendar/settings#reminders" in html


def test_notice_lists_only_the_defaults_that_apply(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    _save_rules(client, _at_row(0, "07:00"))
    html = _partial_html(
        client, users, env, monkeypatch, state="pending_upsert", start_at=vn(2026, 11, 28, 6, 45)
    )
    assert "<strong>mặc định</strong>" in html
    assert "1 tuần trước; 1 ngày trước; 1 giờ trước; 06:30 cùng ngày" in html
    assert "Đang chờ đồng bộ" in html


def test_notice_for_an_all_day_activity(sync_web, monkeypatch: pytest.MonkeyPatch) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    _save_rules(client, _at_row(0, "07:00"))
    html = _partial_html(
        client,
        users,
        env,
        monkeypatch,
        state="synced",
        start_at=vn(2026, 11, 28),
        end_at=None,
        start_has_time=False,
    )
    assert "diễn ra cả ngày" in html
    assert "09:00, 7 ngày trước; 09:00 hôm trước" in html


def test_no_notice_when_one_reminder_still_applies(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    _save_rules(client, _at_row(1, "20:00"), _at_row(0, "07:00"))
    html = _partial_html(
        client,
        users,
        env,
        monkeypatch,
        state="synced",
        start_at=vn(2026, 11, 28),
        end_at=None,
        start_has_time=False,
    )
    assert _NOTICE not in html
    _save_rules(client, _at_row(0, "09:00"))
    late_day = _partial_html(
        client, users, env, monkeypatch, state="synced", start_at=vn(2026, 11, 28, 14)
    )
    assert _NOTICE not in late_day


def test_no_notice_for_default_rules_sync_off_or_cancelled(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    default = _partial_html(client, users, env, monkeypatch, state="synced")
    assert _NOTICE not in default
    _save_rules(client, _at_row(0, "09:00"))
    cancelled = _partial_html(client, users, env, monkeypatch, state="synced", status="cancelled")
    assert _NOTICE not in cancelled
    no_link = _partial_html(client, users, env, monkeypatch)
    assert _NOTICE not in no_link


def test_notice_names_the_sessions_that_fall_back(
    sync_web, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, users, env, *_ = sync_web
    _sync_on(client)
    _save_rules(client, _at_row(0, "09:00"), _at_row(0, "10:00"))
    early = make_session(vn(2026, 11, 28, 7), vn(2026, 11, 28, 8), label="Sáng")
    late = make_session(vn(2026, 11, 28, 15), vn(2026, 11, 28, 16), label="Chiều")
    html = _partial_html(client, users, env, monkeypatch, state="synced", sessions=[early, late])
    assert "(áp dụng cho: Sáng)" in html
    assert "áp dụng cho: Sáng, Chiều" not in html
    assert "áp dụng cho: Chiều" not in html


def test_settings_card_always_explains_the_rule(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    page = client.get("/calendar/settings")
    assert "Mốc trùng giờ bắt đầu vẫn được nhắc" in page.text
    assert "Hoạt động bắt đầu trước" not in page.text
    assert "hoạt động cả ngày (chưa rõ giờ)" not in page.text


def test_settings_card_warns_when_all_rules_are_same_day_fixed(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    _save_rules(client, _at_row(0, "09:00"), _at_row(0, "07:30"))
    page = client.get("/calendar/settings")
    assert "Hoạt động bắt đầu trước 07:30 sẽ được nhắc theo mặc định" in page.text
    assert "hoạt động cả ngày (chưa rõ giờ) sẽ được nhắc theo mặc định" in page.text


def test_settings_card_warns_about_all_day_when_rules_stay_in_the_event_day(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    _save_rules(client, ("before", "1", "hour", "0", "08:00"), _at_row(0, "07:30"))
    page = client.get("/calendar/settings")
    assert "hoạt động cả ngày (chưa rõ giờ) sẽ được nhắc theo mặc định" in page.text
    assert "Hoạt động bắt đầu trước" not in page.text
    _save_rules(client, ("before", "1", "day", "0", "08:00"))
    assert "chưa rõ giờ) sẽ được nhắc" not in client.get("/calendar/settings").text


def test_failed_save_rerenders_the_card_with_the_hint(sync_web) -> None:
    client, *_ = sync_web
    _connect(client)
    resp = client.post("/calendar/reminders", data=_reminder_form(_UNUSED))
    assert resp.status_code == 400
    assert "Mốc trùng giờ bắt đầu vẫn được nhắc" in resp.text
