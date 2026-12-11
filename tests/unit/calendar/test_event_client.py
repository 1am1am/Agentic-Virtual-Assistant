"""Plan 6 / F1: Google Calendar event + app-calendar client (Real via respx, Fake in memory)."""

from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs, urlparse

import pytest
import respx

from app.core.errors import CalendarAuthExpiredError, CalendarUnavailableError
from app.modules.calendar import google_client
from app.modules.calendar.oauth import EVENT_SYNC_SCOPES, EVENTS_SCOPE, SCOPES

API = "https://www.googleapis.com/calendar/v3"
CAL = "cq@group.calendar.google.com"
CAL_Q = "cq%40group.calendar.google.com"
EVENT_ID = "a" * 52
TOKEN = "secret-access-token"


def _real() -> google_client.RealGoogleClient:
    return google_client.RealGoogleClient(
        client_id="cid",
        client_secret="csecret",
        redirect_uri="http://localhost/calendar/oauth/callback",
        retry_delays=(),
    )


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def test_event_sync_scopes_extend_base_scopes() -> None:
    assert (*SCOPES, EVENTS_SCOPE) == EVENT_SYNC_SCOPES
    assert EVENTS_SCOPE not in SCOPES


def test_real_auth_url_with_event_scopes_includes_granted_scopes() -> None:
    url = _real().authorization_url("st", "chal", EVENT_SYNC_SCOPES)
    query = _query(url)
    assert query["include_granted_scopes"] == ["true"]
    assert set(query["scope"][0].split()) == set(EVENT_SYNC_SCOPES)
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]


def test_real_auth_url_default_scopes_unchanged() -> None:
    query = _query(_real().authorization_url("st", "chal"))
    assert "include_granted_scopes" not in query
    assert set(query["scope"][0].split()) == set(SCOPES)


@respx.mock
def test_create_calendar_returns_id() -> None:
    route = respx.post(f"{API}/calendars").respond(200, json={"id": CAL})
    assert _real().create_calendar(TOKEN, "CampusQuest", "Asia/Ho_Chi_Minh") == CAL
    assert json.loads(route.calls[0].request.content) == {
        "summary": "CampusQuest",
        "timeZone": "Asia/Ho_Chi_Minh",
    }


@respx.mock
def test_insert_event_sends_id_in_body() -> None:
    route = respx.post(f"{API}/calendars/{CAL_Q}/events").respond(200, json={})
    _real().insert_event(TOKEN, CAL, EVENT_ID, {"summary": "Hop"})
    assert json.loads(route.calls[0].request.content) == {"summary": "Hop", "id": EVENT_ID}


@respx.mock
def test_insert_event_409_is_conflict() -> None:
    respx.post(f"{API}/calendars/{CAL_Q}/events").respond(409, json={})
    with pytest.raises(google_client.CalendarEventConflictError):
        _real().insert_event(TOKEN, CAL, EVENT_ID, {})


@respx.mock
def test_insert_event_404_is_calendar_not_found() -> None:
    respx.post(f"{API}/calendars/{CAL_Q}/events").respond(404, json={})
    with pytest.raises(google_client.CalendarNotFoundError):
        _real().insert_event(TOKEN, CAL, EVENT_ID, {})


@respx.mock
def test_patch_event_returns_status_and_410_is_gone() -> None:
    url = f"{API}/calendars/{CAL_Q}/events/{EVENT_ID}"
    respx.patch(url).respond(200, json={"status": "confirmed"})
    assert _real().patch_event(TOKEN, CAL, EVENT_ID, {"status": "confirmed"}) == "confirmed"
    respx.patch(url).respond(410, json={})
    with pytest.raises(google_client.CalendarEventGoneError):
        _real().patch_event(TOKEN, CAL, EVENT_ID, {})


@respx.mock
@pytest.mark.parametrize("status", [404, 410])
def test_delete_event_and_calendar_tolerate_missing(status: int) -> None:
    respx.delete(f"{API}/calendars/{CAL_Q}/events/{EVENT_ID}").respond(status)
    respx.delete(f"{API}/calendars/{CAL_Q}").respond(status)
    _real().delete_event(TOKEN, CAL, EVENT_ID)
    _real().delete_calendar(TOKEN, CAL)


@respx.mock
def test_401_is_auth_expired_and_5xx_429_unavailable() -> None:
    url = f"{API}/calendars/{CAL_Q}/events/{EVENT_ID}"
    respx.delete(url).respond(401)
    with pytest.raises(CalendarAuthExpiredError):
        _real().delete_event(TOKEN, CAL, EVENT_ID)
    for status in (429, 500, 400):
        respx.delete(url).respond(status, json={"error": {"message": "x"}})
        with pytest.raises(CalendarUnavailableError):
            _real().delete_event(TOKEN, CAL, EVENT_ID)


@respx.mock
def test_failures_never_log_token(caplog: pytest.LogCaptureFixture) -> None:
    respx.post(f"{API}/calendars/{CAL_Q}/events").respond(
        400, json={"error": {"message": TOKEN, "errors": [{"reason": "invalid"}]}}
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(CalendarUnavailableError):
        _real().insert_event(TOKEN, CAL, EVENT_ID, {})
    assert TOKEN not in caplog.text


def _fake() -> google_client.FakeGoogleClient:
    client = google_client.FakeGoogleClient.__new__(google_client.FakeGoogleClient)
    client.revoked_tokens = []
    client.calendars = {}
    client.events = {}
    client.calls = []
    client.update_modes = []
    client._calendar_counter = 0
    return client


def test_fake_reinsert_after_delete_conflicts_and_patch_revives() -> None:
    fake = _fake()
    cal = fake.create_calendar("tok", "CampusQuest", "Asia/Ho_Chi_Minh")
    assert cal.startswith("cq-fake-")
    fake.insert_event("tok", cal, EVENT_ID, {"summary": "A"})
    fake.delete_event("tok", cal, EVENT_ID)
    assert fake.events[(cal, EVENT_ID)]["status"] == "cancelled"
    with pytest.raises(google_client.CalendarEventConflictError):
        fake.insert_event("tok", cal, EVENT_ID, {"summary": "A"})
    assert fake.patch_event("tok", cal, EVENT_ID, {"status": "confirmed"}) == "confirmed"
    fake.user_delete_event(cal, EVENT_ID)
    assert fake.patch_event("tok", cal, EVENT_ID, {"summary": "B"}) == "cancelled"


def test_fake_errors_and_calendar_delete() -> None:
    fake = _fake()
    with pytest.raises(google_client.CalendarNotFoundError):
        fake.insert_event("tok", "missing", EVENT_ID, {})
    cal = fake.create_calendar("tok", "CampusQuest", "Asia/Ho_Chi_Minh")
    with pytest.raises(google_client.CalendarEventGoneError):
        fake.patch_event("tok", cal, EVENT_ID, {})
    with pytest.raises(CalendarAuthExpiredError):
        fake.create_calendar("expired", "x", "UTC")
    fake.insert_event("tok", cal, EVENT_ID, {})
    fake.delete_calendar("tok", cal)
    assert fake.calendars == {} and fake.events == {}


@respx.mock
def test_patch_event_sends_the_send_updates_parameter_only_when_asked() -> None:
    route = respx.patch(f"{API}/calendars/{CAL_Q}/events/{EVENT_ID}").respond(
        200, json={"status": "confirmed"}
    )
    _real().patch_event(TOKEN, CAL, EVENT_ID, {"summary": "A"}, send_updates="all")
    assert _query(str(route.calls[0].request.url)) == {"sendUpdates": ["all"]}
    _real().patch_event(TOKEN, CAL, EVENT_ID, {"summary": "A"})
    assert _query(str(route.calls[1].request.url)) == {}


@respx.mock
def test_primary_calendar_email_reads_the_primary_calendar_id() -> None:
    url = f"{API}/users/me/calendarList/primary"
    respx.get(url).respond(200, json={"id": "sinh.vien@gmail.com", "summary": "x"})
    assert _real().primary_calendar_email(TOKEN) == "sinh.vien@gmail.com"


@respx.mock
@pytest.mark.parametrize("status", [403, 404])
def test_primary_calendar_email_is_none_without_the_scope(status: int) -> None:
    respx.get(f"{API}/users/me/calendarList/primary").respond(status, json={})
    assert _real().primary_calendar_email(TOKEN) is None


@respx.mock
def test_primary_calendar_email_is_none_when_the_id_is_not_an_address() -> None:
    respx.get(f"{API}/users/me/calendarList/primary").respond(200, json={"id": "primary"})
    assert _real().primary_calendar_email(TOKEN) is None


@respx.mock
def test_primary_calendar_email_maps_401_and_5xx() -> None:
    url = f"{API}/users/me/calendarList/primary"
    respx.get(url).respond(401)
    with pytest.raises(CalendarAuthExpiredError):
        _real().primary_calendar_email(TOKEN)
    respx.get(url).respond(500, json={})
    with pytest.raises(CalendarUnavailableError):
        _real().primary_calendar_email(TOKEN)


def test_fake_records_send_updates_and_keeps_attendees() -> None:
    fake = _fake()
    cal = fake.create_calendar("tok", "CampusQuest", "Asia/Ho_Chi_Minh")
    fake.insert_event("tok", cal, EVENT_ID, {"summary": "A"})
    attendees = [{"email": "sinh.vien@example.test"}]
    fake.patch_event("tok", cal, EVENT_ID, {"attendees": attendees}, send_updates="all")
    fake.patch_event("tok", cal, EVENT_ID, {"summary": "B"})
    assert fake.update_modes == [(EVENT_ID, "all"), (EVENT_ID, None)]
    assert fake.events[(cal, EVENT_ID)]["attendees"] == attendees


def test_fake_primary_calendar_email_and_expired_token() -> None:
    fake = _fake()
    assert fake.primary_calendar_email("tok") == google_client.FAKE_PRIMARY_EMAIL
    with pytest.raises(CalendarAuthExpiredError):
        fake.primary_calendar_email("expired")
