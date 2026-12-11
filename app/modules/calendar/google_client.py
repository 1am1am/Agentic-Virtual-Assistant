"""GoogleCalendarClient protocol, RealGoogleClient, FakeGoogleClient. The ONLY place that calls Google APIs.

Owner: M7 | Layer: L2 | Status: implemented (T7.6; Plan 6; change e-mail)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlencode

import httpx

from app.config import Settings, get_settings
from app.contracts.calendar import CalendarInfo
from app.contracts.common import FrozenModel, Interval
from app.contracts.enums import IntervalKind
from app.core import timeutil
from app.core.errors import (
    CalendarAuthExpiredError,
    CalendarNotConfiguredError,
    CalendarUnavailableError,
)
from app.modules.calendar.oauth import (
    CALENDAR_LIST_SCOPE,
    EVENT_SYNC_SCOPES,
    EVENTS_SCOPE,
    SCOPES,
)

logger = logging.getLogger(__name__)

_DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "calendar" / "default.json"
)
_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
_REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
FAKE_PRIMARY_EMAIL = "sinh.vien.test@example.test"  # FakeGoogleClient.primary_calendar_email

_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_RETRY_DELAYS = (0.5, 1.5)
_MAX_CALENDARS_PER_QUERY = 50
_SAFE_REASON_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class CalendarEventConflictError(Exception):
    """Google answered 409 when inserting an event whose id already exists."""


class CalendarEventGoneError(Exception):
    """Google answered 404/410 when patching an event that no longer exists."""


class CalendarNotFoundError(Exception):
    """The calendar itself no longer exists (the student deleted the CampusQuest calendar)."""


class GoogleTokens(FrozenModel):
    """OAuth tokens returned by Google authorization code exchange or refresh."""

    refresh_token: str
    access_token: str
    scopes: list[str]
    expires_at: datetime


class GoogleCalendarClient(Protocol):
    """Client interface for Google OAuth2 + Calendar Free/Busy (docs/03 §7)."""

    def authorization_url(
        self, state: str, code_challenge: str, scopes: Sequence[str] | None = None
    ) -> str: ...

    def exchange_code(self, code: str, code_verifier: str) -> GoogleTokens: ...

    def refresh(self, refresh_token: str) -> GoogleTokens: ...

    def list_calendars(self, access_token: str) -> list[CalendarInfo]: ...

    def free_busy(
        self, access_token: str, calendar_ids: list[str], start: datetime, end: datetime
    ) -> list[Interval]: ...

    def revoke(self, token: str) -> None: ...

    def create_calendar(self, access_token: str, summary: str, time_zone: str) -> str: ...

    def delete_calendar(self, access_token: str, calendar_id: str) -> None: ...

    def insert_event(
        self, access_token: str, calendar_id: str, event_id: str, body: dict[str, Any]
    ) -> None: ...

    def patch_event(
        self,
        access_token: str,
        calendar_id: str,
        event_id: str,
        body: dict[str, Any],
        *,
        send_updates: str | None = None,
    ) -> str: ...

    def delete_event(self, access_token: str, calendar_id: str, event_id: str) -> None: ...

    def primary_calendar_email(self, access_token: str) -> str | None: ...


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_iso_utc(raw: str) -> datetime:
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return dt.astimezone(UTC)


def _parse_hhmm(raw: str) -> dt_time:
    hour_str, minute_str = raw.split(":", 1)
    return dt_time(int(hour_str), int(minute_str))


def _safe_reason_token(value: object) -> str | None:
    if isinstance(value, str) and _SAFE_REASON_RE.fullmatch(value):
        return value
    return None


def _first_error_reason(errors_obj: object) -> str | None:
    if isinstance(errors_obj, list) and errors_obj:
        first = errors_obj[0]
        if isinstance(first, dict):
            return _safe_reason_token(first.get("reason"))
    return None


def _safe_error_reason(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return "invalid_json"
    if not isinstance(payload, dict):
        return "unknown"
    err = payload.get("error")
    direct = _safe_reason_token(err)
    if direct is not None:
        return direct
    if isinstance(err, dict):
        reason = _first_error_reason(err.get("errors")) or _safe_reason_token(err.get("status"))
        if reason is not None:
            return reason
    return "unknown"


class FakeGoogleClient:
    """Offline deterministic Google Calendar client backed by ``tests/fixtures/calendar/default.json``."""

    def __init__(self, fixture_path: Path = _DEFAULT_FIXTURE, public_base_url: str | None = None):
        self._fixture_path = fixture_path
        self._public_base_url = public_base_url
        self.revoked_tokens: list[str] = []
        self.calendars: dict[str, str] = {}
        self.events: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.update_modes: list[tuple[str, str | None]] = []  # (event_id, sendUpdates) per patch
        self._calendar_counter = 0

    def _load_fixture(self) -> dict[str, Any]:
        return json.loads(self._fixture_path.read_text(encoding="utf-8"))

    def authorization_url(
        self, state: str, code_challenge: str, scopes: Sequence[str] | None = None
    ) -> str:
        del code_challenge
        code = "fake-code-events" if scopes and EVENTS_SCOPE in scopes else "fake-code"
        query = urlencode({"code": code, "state": state})
        if self._public_base_url:
            base = self._public_base_url.rstrip("/")
            return f"{base}/calendar/oauth/callback?{query}"
        return f"/calendar/oauth/callback?{query}"

    def exchange_code(self, code: str, code_verifier: str) -> GoogleTokens:
        del code_verifier
        if code == "denied":
            raise CalendarUnavailableError("Bạn chưa cấp quyền Google Calendar.")
        if code == "error":
            raise CalendarUnavailableError()
        if code == "no_refresh":
            raise CalendarAuthExpiredError(
                "Google không cấp refresh token. Vui lòng kết nối lại và đồng ý quyền."
            )
        if code == "no_freebusy":
            return GoogleTokens(
                refresh_token="fake-refresh-token",
                access_token="fake-access-token",
                scopes=[CALENDAR_LIST_SCOPE],
                expires_at=timeutil.now() + timedelta(hours=1),
            )
        scopes = EVENT_SYNC_SCOPES if code == "fake-code-events" else SCOPES
        return GoogleTokens(
            refresh_token="fake-refresh-token",
            access_token="fake-access-token",
            scopes=list(scopes),
            expires_at=timeutil.now() + timedelta(hours=1),
        )

    def refresh(self, refresh_token: str) -> GoogleTokens:
        if refresh_token in ("expired", "expired-refresh-token"):
            raise CalendarAuthExpiredError()
        if refresh_token in ("unavailable", "unavailable-refresh-token"):
            raise CalendarUnavailableError()
        return GoogleTokens(
            refresh_token=refresh_token,
            access_token="fake-access-token",
            scopes=list(SCOPES),
            expires_at=timeutil.now() + timedelta(hours=1),
        )

    def list_calendars(self, access_token: str) -> list[CalendarInfo]:
        if access_token == "expired":
            raise CalendarAuthExpiredError()
        data = self._load_fixture()
        return [
            CalendarInfo(
                id=str(item["id"]),
                name=str(item["name"]),
                primary=bool(item.get("primary", False)),
            )
            for item in data.get("calendars", [])
        ]

    def free_busy(
        self, access_token: str, calendar_ids: list[str], start: datetime, end: datetime
    ) -> list[Interval]:
        if access_token == "expired":
            raise CalendarAuthExpiredError()
        if not calendar_ids:
            return []
        start_utc = _as_utc(start)
        end_utc = _as_utc(end)
        if end_utc <= start_utc:
            return []

        selected = set(calendar_ids)
        data = self._load_fixture()
        entries = [e for e in data.get("intervals", []) if e.get("calendar_id") in selected]
        if not entries:
            return []

        start_local = start_utc.astimezone(timeutil.LOCAL_TZ).date()
        end_local = end_utc.astimezone(timeutil.LOCAL_TZ).date()
        monday = start_local - timedelta(days=start_local.weekday())

        result: list[Interval] = []
        while monday <= end_local:
            for entry in entries:
                day = monday + timedelta(days=int(entry["weekday_offset"]))
                t_start = _parse_hhmm(str(entry["start_time"]))
                t_end = _parse_hhmm(str(entry["end_time"]))
                block_start = datetime.combine(day, t_start, timeutil.LOCAL_TZ).astimezone(UTC)
                block_end = datetime.combine(day, t_end, timeutil.LOCAL_TZ).astimezone(UTC)
                if block_end <= block_start:
                    continue
                if block_start < end_utc and start_utc < block_end:
                    result.append(
                        Interval(
                            start=block_start,
                            end=block_end,
                            kind=IntervalKind.GOOGLE,
                            label=None,
                        )
                    )
            monday += timedelta(days=7)

        return sorted(result, key=lambda i: (i.start, i.end))

    def revoke(self, token: str) -> None:
        self.revoked_tokens.append(token)

    @staticmethod
    def _check_token(access_token: str) -> None:
        if access_token == "expired":
            raise CalendarAuthExpiredError()

    def create_calendar(self, access_token: str, summary: str, time_zone: str) -> str:
        del time_zone
        self._check_token(access_token)
        self._calendar_counter += 1
        calendar_id = f"cq-fake-{self._calendar_counter}@group.calendar.google.com"
        self.calendars[calendar_id] = summary
        self.calls.append(("create_calendar", calendar_id))
        return calendar_id

    def delete_calendar(self, access_token: str, calendar_id: str) -> None:
        self._check_token(access_token)
        self.calls.append(("delete_calendar", calendar_id))
        self.calendars.pop(calendar_id, None)
        for key in [k for k in self.events if k[0] == calendar_id]:
            del self.events[key]

    def insert_event(
        self, access_token: str, calendar_id: str, event_id: str, body: dict[str, Any]
    ) -> None:
        self._check_token(access_token)
        self.calls.append(("insert_event", event_id))
        if calendar_id not in self.calendars:
            raise CalendarNotFoundError()
        if (calendar_id, event_id) in self.events:
            raise CalendarEventConflictError()
        self.events[(calendar_id, event_id)] = {**body, "status": "confirmed"}

    def patch_event(
        self,
        access_token: str,
        calendar_id: str,
        event_id: str,
        body: dict[str, Any],
        *,
        send_updates: str | None = None,
    ) -> str:
        self._check_token(access_token)
        self.calls.append(("patch_event", event_id))
        self.update_modes.append((event_id, send_updates))
        existing = self.events.get((calendar_id, event_id))
        if existing is None:
            raise CalendarEventGoneError()
        existing.update(body)
        return str(existing["status"])

    def primary_calendar_email(self, access_token: str) -> str | None:
        self._check_token(access_token)
        return FAKE_PRIMARY_EMAIL

    def delete_event(self, access_token: str, calendar_id: str, event_id: str) -> None:
        self._check_token(access_token)
        self.calls.append(("delete_event", event_id))
        existing = self.events.get((calendar_id, event_id))
        if existing is not None:
            existing["status"] = "cancelled"

    def user_delete_event(self, calendar_id: str, event_id: str) -> None:
        """Test helper: the student deletes the event on their phone (status becomes cancelled)."""
        existing = self.events.get((calendar_id, event_id))
        if existing is not None:
            existing["status"] = "cancelled"


class RealGoogleClient:
    """HTTP client calling Google OAuth2 and Calendar v3 REST APIs."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http_client: httpx.Client | None = None,
        retry_delays: tuple[float, ...] = _RETRY_DELAYS,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._http_client = http_client
        self._retry_delays = retry_delays

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        attempts = len(self._retry_delays) + 1
        for attempt in range(attempts):
            try:
                if self._http_client is not None:
                    response = self._http_client.request(
                        method, url, headers=headers, params=params, data=data, json=json_body
                    )
                else:
                    with httpx.Client(timeout=15.0) as client:
                        response = client.request(
                            method, url, headers=headers, params=params, data=data, json=json_body
                        )
            except httpx.HTTPError as exc:
                logger.warning("google calendar request error (%s)", type(exc).__name__)
                if attempt < len(self._retry_delays):
                    time.sleep(self._retry_delays[attempt])
                    continue
                raise CalendarUnavailableError() from None

            if response.status_code in _RETRYABLE_STATUSES and attempt < len(self._retry_delays):
                time.sleep(self._retry_delays[attempt])
                continue
            return response
        raise CalendarUnavailableError()

    def authorization_url(
        self, state: str, code_challenge: str, scopes: Sequence[str] | None = None
    ) -> str:
        params = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes or SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if scopes is not None:
            params["include_granted_scopes"] = "true"
        return f"{_AUTH_ENDPOINT}?{urlencode(params)}"

    def _parse_token_response(
        self,
        response: httpx.Response,
        *,
        fallback_refresh_token: str | None = None,
        default_scopes: list[str] | None = None,
    ) -> GoogleTokens:
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if response.status_code >= 400:
            err = payload.get("error") if isinstance(payload, dict) else None
            if err == "invalid_grant" or response.status_code == 401:
                raise CalendarAuthExpiredError()
            logger.warning(
                "google token endpoint returned status=%s reason=%s",
                response.status_code,
                _safe_error_reason(response),
            )
            raise CalendarUnavailableError()

        access_token = payload.get("access_token")
        refresh_token = payload.get("refresh_token") or fallback_refresh_token
        if not isinstance(access_token, str) or not access_token:
            raise CalendarUnavailableError()
        if not isinstance(refresh_token, str) or not refresh_token:
            raise CalendarAuthExpiredError(
                "Google không trả refresh token. Vui lòng kết nối lại và cấp quyền."
            )
        expires_in = int(payload.get("expires_in") or 3600)
        if "scope" in payload and isinstance(payload["scope"], str):
            scopes = [s for s in payload["scope"].split() if s]
        else:
            scopes = list(default_scopes) if default_scopes is not None else []
        return GoogleTokens(
            refresh_token=refresh_token,
            access_token=access_token,
            scopes=scopes,
            expires_at=timeutil.now() + timedelta(seconds=expires_in),
        )

    def exchange_code(self, code: str, code_verifier: str) -> GoogleTokens:
        response = self._request(
            "POST",
            _TOKEN_ENDPOINT,
            data={
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
        )
        return self._parse_token_response(response, default_scopes=list(SCOPES))

    def refresh(self, refresh_token: str) -> GoogleTokens:
        response = self._request(
            "POST",
            _TOKEN_ENDPOINT,
            data={
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
            },
        )
        return self._parse_token_response(
            response, fallback_refresh_token=refresh_token, default_scopes=[]
        )

    def list_calendars(self, access_token: str) -> list[CalendarInfo]:
        items: list[CalendarInfo] = []
        page_token: str | None = None
        headers = {"Authorization": f"Bearer {access_token}"}
        while True:
            params: dict[str, Any] = {"minAccessRole": "freeBusyReader"}
            if page_token:
                params["pageToken"] = page_token
            response = self._request(
                "GET", f"{_CALENDAR_API_BASE}/users/me/calendarList", headers=headers, params=params
            )
            if response.status_code == 401:
                raise CalendarAuthExpiredError()
            if response.status_code >= 400:
                logger.warning(
                    "google calendarList failed status=%s reason=%s",
                    response.status_code,
                    _safe_error_reason(response),
                )
                raise CalendarUnavailableError()
            try:
                payload = response.json()
            except ValueError:
                raise CalendarUnavailableError() from None
            for raw in payload.get("items", []):
                cid = raw.get("id")
                if not isinstance(cid, str) or not cid:
                    continue
                items.append(
                    CalendarInfo(
                        id=cid,
                        name=str(raw.get("summary") or "Lịch Google"),
                        primary=bool(raw.get("primary", False)),
                    )
                )
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return items

    def _query_free_busy_chunk(
        self,
        access_token: str,
        calendar_ids: list[str],
        start: datetime,
        end: datetime,
        *,
        allow_split: bool,
    ) -> list[Interval]:
        headers = {"Authorization": f"Bearer {access_token}"}
        body = {
            "timeMin": _as_utc(start).isoformat().replace("+00:00", "Z"),
            "timeMax": _as_utc(end).isoformat().replace("+00:00", "Z"),
            "timeZone": "Asia/Ho_Chi_Minh",
            "items": [{"id": cid} for cid in calendar_ids],
        }
        response = self._request(
            "POST", f"{_CALENDAR_API_BASE}/freeBusy", headers=headers, json_body=body
        )
        if response.status_code == 401:
            raise CalendarAuthExpiredError()
        if response.status_code == 400 and allow_split and (end - start) > timedelta(days=31):
            midpoint = start + (end - start) / 2
            first = self._query_free_busy_chunk(
                access_token, calendar_ids, start, midpoint, allow_split=False
            )
            second = self._query_free_busy_chunk(
                access_token, calendar_ids, midpoint, end, allow_split=False
            )
            return sorted([*first, *second], key=lambda i: (i.start, i.end))
        if response.status_code >= 400:
            logger.warning(
                "google freeBusy failed status=%s reason=%s",
                response.status_code,
                _safe_error_reason(response),
            )
            raise CalendarUnavailableError()
        try:
            payload = response.json()
        except ValueError:
            raise CalendarUnavailableError() from None

        calendars = payload.get("calendars")
        if not isinstance(calendars, dict):
            raise CalendarUnavailableError()

        intervals: list[Interval] = []
        for cid in calendar_ids:
            cal_data = calendars.get(cid)
            if not isinstance(cal_data, dict):
                logger.warning("google freeBusy missing calendar entry")
                raise CalendarUnavailableError()
            if cal_data.get("errors"):
                reason = _first_error_reason(cal_data.get("errors")) or "unknown"
                logger.warning("google freeBusy calendar error reason=%s", reason)
                raise CalendarUnavailableError()
            for block in cal_data.get("busy", []):
                try:
                    b_start = _parse_iso_utc(str(block["start"]))
                    b_end = _parse_iso_utc(str(block["end"]))
                except (KeyError, TypeError, ValueError):
                    raise CalendarUnavailableError() from None
                if b_start >= b_end:
                    raise CalendarUnavailableError()
                intervals.append(
                    Interval(start=b_start, end=b_end, kind=IntervalKind.GOOGLE, label=None)
                )
        return intervals

    def free_busy(
        self, access_token: str, calendar_ids: list[str], start: datetime, end: datetime
    ) -> list[Interval]:
        if not calendar_ids:
            return []
        start_utc = _as_utc(start)
        end_utc = _as_utc(end)
        if end_utc <= start_utc:
            return []
        collected: list[Interval] = []
        for idx in range(0, len(calendar_ids), _MAX_CALENDARS_PER_QUERY):
            chunk = calendar_ids[idx : idx + _MAX_CALENDARS_PER_QUERY]
            collected.extend(
                self._query_free_busy_chunk(
                    access_token, chunk, start_utc, end_utc, allow_split=True
                )
            )
        return sorted(collected, key=lambda i: (i.start, i.end))

    def revoke(self, token: str) -> None:
        response = self._request("POST", _REVOKE_ENDPOINT, data={"token": token})
        if response.status_code > 400:
            logger.warning(
                "google revoke failed status=%s reason=%s",
                response.status_code,
                _safe_error_reason(response),
            )
            raise CalendarUnavailableError()

    def _check_event_response(
        self, response: httpx.Response, *, ok_statuses: frozenset[int] = frozenset()
    ) -> None:
        """Map an events/calendars response to our errors; return when the call succeeded."""
        status = response.status_code
        if status < 400 or status in ok_statuses:
            return
        if status == 401:
            raise CalendarAuthExpiredError()
        logger.warning(
            "google calendar write failed status=%s reason=%s",
            status,
            _safe_error_reason(response),
        )
        raise CalendarUnavailableError()

    def create_calendar(self, access_token: str, summary: str, time_zone: str) -> str:
        response = self._request(
            "POST",
            f"{_CALENDAR_API_BASE}/calendars",
            headers={"Authorization": f"Bearer {access_token}"},
            json_body={"summary": summary, "timeZone": time_zone},
        )
        self._check_event_response(response)
        try:
            calendar_id = response.json()["id"]
        except (ValueError, KeyError, TypeError):
            raise CalendarUnavailableError() from None
        if not isinstance(calendar_id, str) or not calendar_id:
            raise CalendarUnavailableError()
        return calendar_id

    def delete_calendar(self, access_token: str, calendar_id: str) -> None:
        response = self._request(
            "DELETE",
            f"{_CALENDAR_API_BASE}/calendars/{quote(calendar_id, safe='')}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        self._check_event_response(response, ok_statuses=frozenset({404, 410}))

    def insert_event(
        self, access_token: str, calendar_id: str, event_id: str, body: dict[str, Any]
    ) -> None:
        response = self._request(
            "POST",
            f"{_CALENDAR_API_BASE}/calendars/{quote(calendar_id, safe='')}/events",
            headers={"Authorization": f"Bearer {access_token}"},
            json_body={**body, "id": event_id},
        )
        if response.status_code == 409:
            raise CalendarEventConflictError()
        if response.status_code == 404:
            raise CalendarNotFoundError()
        self._check_event_response(response)

    def patch_event(
        self,
        access_token: str,
        calendar_id: str,
        event_id: str,
        body: dict[str, Any],
        *,
        send_updates: str | None = None,
    ) -> str:
        response = self._request(
            "PATCH",
            f"{_CALENDAR_API_BASE}/calendars/{quote(calendar_id, safe='')}/events/{event_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"sendUpdates": send_updates} if send_updates else None,
            json_body=body,
        )
        if response.status_code in (404, 410):
            raise CalendarEventGoneError()
        self._check_event_response(response)
        try:
            return str(response.json().get("status", "confirmed"))
        except (ValueError, AttributeError):
            return "confirmed"

    def primary_calendar_email(self, access_token: str) -> str | None:
        """The student's Google account address (the id of the primary calendar), or ``None``.

        ``None`` when the scope for the calendar list was not granted (403/404) or the id is not
        an address. The address goes only into the attendee list of an event; it is never stored.
        """
        response = self._request(
            "GET",
            f"{_CALENDAR_API_BASE}/users/me/calendarList/primary",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if response.status_code in (403, 404):
            return None
        self._check_event_response(response)
        try:
            calendar_id = response.json().get("id")
        except (ValueError, AttributeError):
            return None
        if isinstance(calendar_id, str) and "@" in calendar_id:
            return calendar_id
        return None

    def delete_event(self, access_token: str, calendar_id: str, event_id: str) -> None:
        response = self._request(
            "DELETE",
            f"{_CALENDAR_API_BASE}/calendars/{quote(calendar_id, safe='')}/events/{event_id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        self._check_event_response(response, ok_statuses=frozenset({404, 410}))


_client_override: GoogleCalendarClient | None = None


def set_client(client: GoogleCalendarClient | None) -> None:
    """Test helper to inject a custom GoogleCalendarClient; pass ``None`` to restore."""
    global _client_override
    _client_override = client


def _build_real_client(settings: Settings) -> RealGoogleClient:
    client_id = settings.google_oauth_client_id.strip()
    client_secret = settings.google_oauth_client_secret.get_secret_value().strip()
    redirect_uri = settings.google_oauth_redirect_uri.strip()
    if not client_id or not client_secret or not redirect_uri:
        raise CalendarNotConfiguredError()
    return RealGoogleClient(
        client_id=client_id, client_secret=client_secret, redirect_uri=redirect_uri
    )


def get_client() -> GoogleCalendarClient:
    """Return ``FakeGoogleClient`` or ``RealGoogleClient`` based on ``GOOGLE_CALENDAR_MODE``."""
    if _client_override is not None:
        return _client_override
    settings = get_settings()
    if settings.google_calendar_mode == "fake":
        return FakeGoogleClient()
    return _build_real_client(settings)
