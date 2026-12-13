"""Net effect of the pending change notifications of one activity (what a change email says).

Owner: M4 | Layer: L1 | Status: implemented
Private file of the package: only `mail.py` uses it.
Module doc: docs/modules/M04_Regulation_and_Notifications.md

Several revisions of one activity can wait for the same email. The student needs the end result,
not the history: for each field the FIRST old value and the LAST new value of the pending rows.
A field that ended where it started is dropped; if nothing is left the email is not sent.

A row is read from `payload.changes` (old -> new of each field, written by the tracker). Two other
kinds of row exist:
* a cancellation (`payload.field == status`, no changes): the email is only about the cancellation;
* a "legacy" row (no changes, or a payload that cannot be read): its own text is kept as it is, so
  an email is never lost because of an unexpected row.

Values are compared as JSON, with every aware ISO datetime turned into the same UTC instant, so
`...+07:00` and `...Z` do not count as a change. Only date-like values are written out ("đổi từ X
sang Y"); any other field gets a line that says it changed and points to the activity page.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import JsonValue

from app.contracts.enums import ActivityField
from app.contracts.notifications import NotificationPayload
from app.core.timeutil import to_local

_FIELDS_FILE = Path(__file__).resolve().parents[3] / "data" / "vocab" / "activity_fields.yaml"
# Vietnamese ActivityField labels (owner M1, IO-27), read once at import like the tracker does.
FIELD_LABELS: dict[str, str] = (
    yaml.safe_load(_FIELDS_FILE.read_text(encoding="utf-8")) or {} if _FIELDS_FILE.is_file() else {}
)

UNKNOWN_VI = "chưa rõ"
# Neutral on purpose: the stored rows do not say whether the student's Google event syncs itself.
CALENDAR_HINT_VI = "Nếu bạn đã thêm hoạt động vào Google Calendar, hãy kiểm tra lại sự kiện."


@dataclass(frozen=True)
class Item:
    """One pending notification, reduced to what the summary needs."""

    title_vi: str
    message_vi: str
    payload: NotificationPayload | None  # None: the stored payload could not be read


@dataclass(frozen=True)
class NetChange:
    """One field that really differs between before the first and after the last change."""

    field: ActivityField
    old: JsonValue
    new: JsonValue


@dataclass(frozen=True)
class Summary:
    """What an email has to say. Cancellation excludes everything else."""

    heading: str  # title_vi of the newest row: "Hoạt động đã thay đổi: <title>"
    cancellation: Item | None
    changes: tuple[NetChange, ...]
    legacy: tuple[Item, ...]

    @property
    def nothing_to_say(self) -> bool:
        """True when every change was undone by a later one: no email is due."""
        return self.cancellation is None and not self.changes and not self.legacy


def parse_payload(raw: object) -> NotificationPayload | None:
    """Read a stored payload; None when it is not a valid `NotificationPayload`.

    >>> parse_payload({"changes": []}) is not None
    True
    >>> parse_payload({"unknown_key": 1}) is None
    True
    """
    try:
        return NotificationPayload.model_validate(raw or {})
    except ValueError:  # pydantic's ValidationError is a ValueError
        return None


def _moment(text: str) -> datetime | None:
    """An aware ISO datetime as UTC; None for anything else (naive, not a date, other text).

    >>> _moment("2026-12-15T09:00:00+07:00") == _moment("2026-12-15T02:00:00Z")
    True
    >>> _moment("2026-12-15T09:00:00") is None, _moment("offline") is None
    (True, True)
    """
    if "T" not in text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _canonical(value: JsonValue) -> JsonValue:
    """The value with every aware datetime string written as the same UTC text.

    >>> _canonical({"start_at": "2026-12-15T09:00:00+07:00"}) == _canonical(
    ...     {"start_at": "2026-12-15T02:00:00Z"})
    True
    """
    if isinstance(value, str):
        moment = _moment(value)
        return moment.isoformat() if moment is not None else value
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    return value


def summarize(items: Sequence[Item]) -> Summary:
    """Combine the pending notifications of one activity, oldest first.

    A cancellation wins over everything. Otherwise: per field the first old and the last new
    value, dropped when equal; rows without usable changes are kept as legacy rows.
    """
    heading = items[-1].title_vi if items else ""
    first_old: dict[ActivityField, JsonValue] = {}
    last_new: dict[ActivityField, JsonValue] = {}
    legacy: list[Item] = []
    cancellation: Item | None = None
    for item in items:
        payload = item.payload
        if payload is not None and payload.changes:
            for change in payload.changes:
                first_old.setdefault(change.field, change.old)
                last_new[change.field] = change.new
        elif payload is not None and payload.field is ActivityField.STATUS:
            cancellation = item
        else:
            legacy.append(item)
    if cancellation is not None:
        return Summary(heading, cancellation, (), ())
    net = tuple(
        NetChange(field, first_old[field], last_new[field])
        for field in first_old
        if _canonical(first_old[field]) != _canonical(last_new[field])
    )
    return Summary(heading, None, net, tuple(legacy))


def _moment_text(value: JsonValue) -> str | None:
    """Local text of a start, end or deadline value; None when the value is not date-like.

    Accepts a datetime string or the dict the catalog stores for `start` (`start_at` plus
    `start_has_time`). A null value reads "chưa rõ".

    >>> _moment_text({"start_at": "2026-12-15T01:00:00+00:00", "start_has_time": True})
    '08:00 15/12/2026'
    >>> _moment_text({"start_at": "2026-12-14T17:00:00Z", "start_has_time": False})
    '15/12/2026'
    >>> _moment_text(None), _moment_text("offline"), _moment_text(["a"])
    ('chưa rõ', None, None)
    """
    if value is None:
        return UNKNOWN_VI
    has_time = True
    if isinstance(value, dict):
        has_time = value.get("start_has_time") is not False
        stamps = [item for key, item in value.items() if key.endswith("_at")]
        if len(stamps) != 1:
            return None
        value = stamps[0]
        if value is None:
            return UNKNOWN_VI
    if not isinstance(value, str):
        return None
    moment = _moment(value)
    if moment is None:
        return None
    local = to_local(moment)
    return f"{local:%H:%M %d/%m/%Y}" if has_time else f"{local:%d/%m/%Y}"


def change_line(change: NetChange) -> str:
    """One bullet line of the email for a net change.

    >>> change_line(NetChange(ActivityField.SESSIONS, [1], [2]))
    '- Các buổi: đã thay đổi (xem chi tiết trên trang hoạt động)'
    """
    label = FIELD_LABELS.get(change.field.value, change.field.value)
    old, new = _moment_text(change.old), _moment_text(change.new)
    if old is None or new is None:
        return f"- {label}: đã thay đổi (xem chi tiết trên trang hoạt động)"
    return f"- {label}: đổi từ {old} sang {new}"


def describe(summary: Summary) -> str:
    """The part of the email body that lists what changed (no greeting, no links).

    A single change reads like this:

    >>> start = {"start_at": "2026-12-15T01:00:00Z", "start_has_time": True}
    >>> later = {"start_at": "2026-12-15T02:00:00Z", "start_has_time": True}
    >>> print(describe(Summary("Hoạt động đã thay đổi: X", None,
    ...                        (NetChange(ActivityField.START, start, later),), ())))
    Hoạt động đã thay đổi: X
    Cập nhật:
    - Thời gian bắt đầu: đổi từ 08:00 15/12/2026 sang 09:00 15/12/2026
    Nếu bạn đã thêm hoạt động vào Google Calendar, hãy kiểm tra lại sự kiện.
    """
    if summary.cancellation is not None:
        cancelled = summary.cancellation
        return f"{cancelled.title_vi}\n{cancelled.message_vi}"
    blocks: list[str] = []
    if summary.changes:
        lines = "\n".join(change_line(change) for change in summary.changes)
        blocks.append(f"{summary.heading}\nCập nhật:\n{lines}\n{CALENDAR_HINT_VI}")
    blocks.extend(f"{item.title_vi}\n{item.message_vi}" for item in summary.legacy)
    return "\n\n".join(blocks)
