"""Route tests for /calendar, OAuth callback, /partials/add-to-calendar, and .ics download."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.contracts.common import CurrentUser
from app.contracts.enums import ParticipationStatus
from app.core.deps import csrf_protect, get_db, require_user
from app.core.templating import templates
from app.main import create_app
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
    empty = client.get("/calendar")
    assert empty.status_code == 200
    assert "Chưa kết nối" in empty.text
    assert '<main class="container">' in empty.text

    start = client.post("/calendar/connect", data={"next": "/calendar"})
    assert start.status_code == 303
    cb_url = urlsplit(start.headers["location"])
    cb = client.get(f"{cb_url.path}?{cb_url.query}")
    assert cb.status_code == 303 and cb.headers["location"] == "/calendar?notice=connected"

    connected = client.get("/calendar?notice=connected")
    assert connected.status_code == 200
    assert "Đang hoạt động" in connected.text
    assert "Lịch Google" in connected.text
    assert "Lịch học cá nhân" in connected.text

    select_resp = client.post(
        "/calendar/calendars", data={"calendar_ids": ["hoc-tap@group.calendar.google.com"]}
    )
    assert select_resp.status_code == 303
    assert select_resp.headers["location"] == "/calendar?notice=calendars_saved"

    htmx_sync = client.post("/calendar/sync", headers={"HX-Request": "true"})
    assert htmx_sync.status_code == 200
    assert htmx_sync.headers.get("HX-Trigger") == "calendarChanged"
    assert "<html" not in htmx_sync.text

    disc = client.post("/calendar/disconnect")
    assert disc.status_code == 303
    assert "Chưa kết nối" in client.get("/calendar").text


def test_oauth_callback_denied_and_invalid_state(web_setup) -> None:
    client, _, _ = web_setup
    bad = client.get("/calendar/oauth/callback?code=x&state=bad")
    assert bad.status_code == 422

    start = client.post("/calendar/connect", data={"next": "/calendar"})
    state = urlsplit(start.headers["location"]).query.split("state=")[1].split("&")[0]
    denied = client.get(f"/calendar/oauth/callback?error=access_denied&state={state}")
    assert denied.status_code == 303 and denied.headers["location"] == "/calendar?notice=denied"
    page = client.get("/calendar?notice=denied")
    assert "Bạn chưa cấp quyền" in page.text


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
