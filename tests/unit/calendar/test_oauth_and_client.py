"""Tests for OAuth state/PKCE, FakeGoogleClient, and RealGoogleClient (respx)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import respx

from app.core import timeutil
from app.core.errors import CalendarAuthExpiredError, CalendarUnavailableError
from app.modules.calendar import google_client, oauth
from tests.unit.calendar.conftest import vn


def test_pkce_and_state_roundtrip() -> None:
    state = oauth.generate_state()
    verifier = oauth.generate_code_verifier()
    challenge = oauth.make_code_challenge(verifier)
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected
    assert oauth.verify_state(state, state) is True
    assert oauth.verify_state(state, "other") is False
    assert oauth.verify_state("", "") is False


def test_oauth_cookie_roundtrip_expiry_and_tamper(cal_clock) -> None:
    secret = "k" * 32
    payload = oauth.OAuthStatePayload(
        state="state-123", code_verifier="ver-123", user_id=uuid4(), next_path="/calendar"
    )
    cookie = oauth.encode_oauth_cookie(payload, secret)
    assert oauth.decode_oauth_cookie(cookie, secret) == payload
    assert oauth.decode_oauth_cookie(cookie + "x", secret) is None
    assert oauth.decode_oauth_cookie(None, secret) is None

    cal_clock.set(timeutil.now() + timedelta(seconds=oauth.OAUTH_COOKIE_MAX_AGE + 10))
    assert oauth.decode_oauth_cookie(cookie, secret) is None


def test_fake_google_client_includes_s9_saturday_block() -> None:
    client = google_client.FakeGoogleClient(public_base_url="http://localhost:8000")
    auth = client.authorization_url("s1", "c1")
    assert auth == "http://localhost:8000/calendar/oauth/callback?code=fake-code&state=s1"

    relative_client = google_client.FakeGoogleClient()
    assert relative_client.authorization_url("s1", "c1") == (
        "/calendar/oauth/callback?code=fake-code&state=s1"
    )

    tokens = client.exchange_code("fake-code", "v1")
    assert oauth.FREEBUSY_SCOPE in tokens.scopes
    calendars = client.list_calendars(tokens.access_token)
    assert any(c.id == "primary" and c.primary for c in calendars)

    start = vn(2026, 11, 16, 0, 0).astimezone(UTC)
    end = vn(2026, 11, 23, 0, 0).astimezone(UTC)
    busy = client.free_busy(tokens.access_token, ["primary"], start, end)
    local_slots = [
        (i.start.astimezone(timeutil.LOCAL_TZ), i.end.astimezone(timeutil.LOCAL_TZ)) for i in busy
    ]
    assert (vn(2026, 11, 21, 7, 0), vn(2026, 11, 21, 12, 0)) in local_slots


def test_real_google_client_exchange_refresh_freebusy_and_revoke(cal_clock) -> None:
    del cal_clock
    client = google_client.RealGoogleClient(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://localhost:8000/calendar/oauth/callback",
        retry_delays=(0.0,),
    )
    url = client.authorization_url("st", "chal")
    assert "access_type=offline" in url
    assert "prompt=consent" in url
    assert "code_challenge_method=S256" in url
    assert "include_granted_scopes" not in url

    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "access_token": "acc-1",
                        "refresh_token": "ref-1",
                        "expires_in": 3600,
                        "scope": " ".join(oauth.SCOPES),
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "access_token": "acc-2",
                        "expires_in": 3600,
                    },
                ),
            ]
        )
        mock.get("https://www.googleapis.com/calendar/v3/users/me/calendarList").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "sv@gmail.com", "summary": "Chính", "primary": True},
                        {"id": "hk3@group", "summary": "Lịch ĐH HK3"},
                    ]
                },
            )
        )
        mock.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
            return_value=httpx.Response(
                200,
                json={
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": "2026-11-21T07:00:00+07:00",
                                    "end": "2026-11-21T12:00:00+07:00",
                                }
                            ]
                        }
                    }
                },
            )
        )
        mock.post("https://oauth2.googleapis.com/revoke").mock(return_value=httpx.Response(200))

        tokens = client.exchange_code("code-1", "ver-1")
        assert tokens.refresh_token == "ref-1"
        refreshed = client.refresh("ref-1")
        assert refreshed.refresh_token == "ref-1" and refreshed.access_token == "acc-2"
        cals = client.list_calendars(refreshed.access_token)
        assert [c.name for c in cals] == ["Chính", "Lịch ĐH HK3"]
        intervals = client.free_busy(
            refreshed.access_token,
            ["primary"],
            datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
            datetime(2026, 11, 25, 0, 0, tzinfo=UTC),
        )
        assert len(intervals) == 1
        assert intervals[0].start == datetime(2026, 11, 21, 0, 0, tzinfo=UTC)
        assert intervals[0].label is None
        client.revoke("ref-1")


def test_real_google_client_errors_and_split_60_days(cal_clock) -> None:
    del cal_clock
    client = google_client.RealGoogleClient(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://localhost:8000/calendar/oauth/callback",
        retry_delays=(0.0,),
    )
    with respx.mock() as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(400, json={"error": "invalid_grant"})
        )
        with pytest.raises(CalendarAuthExpiredError):
            client.refresh("old-ref")

    # Calendar errors must NEVER be treated as free; 400 over 60 days splits into two 30-day queries
    with respx.mock() as mock:
        route = mock.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
            side_effect=[
                httpx.Response(400, json={"error": {"message": "time range too long"}}),
                httpx.Response(
                    200,
                    json={
                        "calendars": {
                            "primary": {
                                "busy": [
                                    {
                                        "start": "2026-11-21T00:00:00Z",
                                        "end": "2026-11-21T02:00:00Z",
                                    }
                                ]
                            }
                        }
                    },
                ),
                httpx.Response(200, json={"calendars": {"primary": {"busy": []}}}),
            ]
        )
        items = client.free_busy(
            "acc",
            ["primary"],
            datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
            datetime(2027, 1, 11, 0, 0, tzinfo=UTC),
        )
        assert len(items) == 1
        assert route.call_count == 3

    with respx.mock() as mock:
        mock.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
            return_value=httpx.Response(
                200, json={"calendars": {"primary": {"errors": [{"reason": "notFound"}]}}}
            )
        )
        with pytest.raises(CalendarUnavailableError):
            client.free_busy(
                "acc",
                ["primary"],
                datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
                datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
            )


def test_real_google_client_scopes_rfc3339_and_safe_error_logging(
    cal_clock, caplog: pytest.LogCaptureFixture
) -> None:
    del cal_clock
    client = google_client.RealGoogleClient(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://localhost:8000/calendar/oauth/callback",
        retry_delays=(0.0,),
    )
    caplog.set_level(logging.WARNING, logger="app.modules.calendar.google_client")

    with respx.mock() as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "access_token": "acc-empty",
                        "refresh_token": "ref-1",
                        "expires_in": 3600,
                        "scope": "",
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "access_token": "acc-refresh",
                        "expires_in": 3600,
                    },
                ),
            ]
        )
        exchanged = client.exchange_code("code-1", "ver-1")
        assert exchanged.scopes == []
        refreshed = client.refresh("ref-1")
        assert refreshed.scopes == []

    with respx.mock() as mock:
        fb_route = mock.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
            return_value=httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
        )
        client.free_busy(
            "secret-access-token",
            ["primary"],
            datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
            datetime(2026, 11, 13, 0, 0, tzinfo=UTC),
        )
        sent_body = json.loads(fb_route.calls[0].request.content.decode("utf-8"))
        assert sent_body["timeMin"].endswith("Z")
        assert sent_body["timeMax"].endswith("Z")

    with respx.mock() as mock:
        mock.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                400,
                json={"error": "invalid_client", "error_description": "DO_NOT_LOG_DESC"},
            )
        )
        with pytest.raises(CalendarUnavailableError):
            client.exchange_code("bad-code", "ver")

        mock.get("https://www.googleapis.com/calendar/v3/users/me/calendarList").mock(
            return_value=httpx.Response(
                403,
                json={
                    "error": {
                        "errors": [{"reason": "accessNotConfigured", "message": "DO_NOT_LOG_MSG"}],
                        "status": "PERMISSION_DENIED",
                    }
                },
            )
        )
        with pytest.raises(CalendarUnavailableError):
            client.list_calendars("secret-access-token")

        mock.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
            return_value=httpx.Response(
                200,
                json={
                    "calendars": {"student.secret@gmail.com": {"errors": [{"reason": "notFound"}]}}
                },
            )
        )
        with pytest.raises(CalendarUnavailableError):
            client.free_busy(
                "secret-access-token",
                ["student.secret@gmail.com"],
                datetime(2026, 11, 12, 0, 0, tzinfo=UTC),
                datetime(2026, 11, 13, 0, 0, tzinfo=UTC),
            )

    messages = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reason=invalid_client" in messages
    assert "reason=accessNotConfigured" in messages
    assert "reason=notFound" in messages
    assert "DO_NOT_LOG_DESC" not in messages
    assert "DO_NOT_LOG_MSG" not in messages
    assert "secret-access-token" not in messages
    assert "student.secret@gmail.com" not in messages
