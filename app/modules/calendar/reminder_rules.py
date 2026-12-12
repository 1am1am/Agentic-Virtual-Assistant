"""Reminder rules of the CampusQuest calendar events: defaults, custom rules, Google minutes (Plan 7).

Owner: M7 (written by M8) | Layer: L2 | Status: implemented (Plan 7 F1)
Pure code: no database, no Google call. A rule is either "before X minutes" or "at HH:MM, N days
before the start". ``to_override_minutes`` turns the rules into the ``minutes`` list Google wants in
``reminders.overrides``. Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Literal

from app.core import timeutil

logger = logging.getLogger(__name__)

KIND_BEFORE = "before"
KIND_AT = "at"

MAX_RULES = 5  # Google allows at most 5 override reminders per event
MAX_MINUTES = 40320  # Google's limit: 4 weeks
MAX_DAYS_BEFORE = 27  # a fixed-time rule must stay within MAX_MINUTES
ALL_DAY_FALLBACK_MINUTES = 900  # 09:00 the day before an all-day event
ALL_DAY_REMIND_AT = time(9, 0)


@dataclass(frozen=True)
class ReminderRule:
    """One reminder: ``before`` uses ``minutes``; ``at`` uses ``days_before`` and ``at_time``."""

    kind: Literal["before", "at"]
    minutes: int | None = None
    days_before: int | None = None
    at_time: time | None = None


DEFAULT_RULES: tuple[ReminderRule, ...] = (
    ReminderRule(KIND_BEFORE, minutes=10080),  # 1 week before
    ReminderRule(KIND_BEFORE, minutes=1440),  # 1 day before
    ReminderRule(KIND_AT, days_before=0, at_time=time(6, 30)),  # 06:30 on the same day
    ReminderRule(KIND_BEFORE, minutes=60),  # 1 hour before
)


def _minutes_for(rule: ReminderRule, start_local: datetime, all_day: bool) -> int | None:
    """Minutes before the start for one rule, or ``None`` when the rule does not apply."""
    if rule.kind == KIND_BEFORE:
        if rule.minutes is None:
            return None
        if not all_day:
            return rule.minutes
        if rule.minutes < 1440:
            return None
        return (rule.minutes // 1440) * 1440 - 540  # 09:00, that many whole days before
    if rule.at_time is None or rule.days_before is None:
        return None
    if all_day:
        if rule.days_before < 1:
            return None
        return rule.days_before * 1440 - (rule.at_time.hour * 60 + rule.at_time.minute)
    target = datetime.combine(
        start_local.date() - timedelta(days=rule.days_before),
        rule.at_time,
        tzinfo=timeutil.LOCAL_TZ,
    )
    return int((start_local - target).total_seconds() // 60)


def _collect(
    rules: tuple[ReminderRule, ...] | list[ReminderRule], start_local: datetime, all_day: bool
) -> list[int]:
    """Valid minutes of ``rules`` for one event, furthest first, deduplicated (not yet capped)."""
    found: set[int] = set()
    for rule in rules:
        minutes = _minutes_for(rule, start_local, all_day)
        if minutes is not None and 0 <= minutes <= MAX_MINUTES:
            found.add(minutes)
    return sorted(found, reverse=True)


def resolve_override_minutes(
    rules: tuple[ReminderRule, ...] | list[ReminderRule], *, start_local: datetime, all_day: bool
) -> tuple[list[int], bool]:
    """``(minutes, used_default)`` for one event (Plan 7c).

    A reminder at the start (0 minutes) is kept; one after the start, or more than 4 weeks before
    it, is dropped for this event only. When nothing is left and the rules are not the defaults,
    the default rules are used instead and ``used_default`` is True.
    """
    result = _collect(rules, start_local, all_day)[:MAX_RULES]
    if result:
        return result, False
    if tuple(rules) != DEFAULT_RULES:
        fallback = _collect(DEFAULT_RULES, start_local, all_day)[:MAX_RULES]
        if fallback:
            return fallback, True
    if all_day:
        return [ALL_DAY_FALLBACK_MINUTES], False
    return [], False


def to_override_minutes(
    rules: tuple[ReminderRule, ...] | list[ReminderRule], *, start_local: datetime, all_day: bool
) -> list[int]:
    """Google ``minutes`` values, furthest first, at most 5, deduplicated.

    See ``resolve_override_minutes``: reminders after the start are dropped, and when all of them
    drop out the default reminders are used.
    """
    return resolve_override_minutes(rules, start_local=start_local, all_day=all_day)[0]


def default_labels(*, start_local: datetime, all_day: bool) -> list[str]:
    """Vietnamese labels of the default reminders that apply to this event, furthest first."""
    if not all_day:
        out: list[tuple[int, bool, str]] = []
        for rule in DEFAULT_RULES:
            minutes = _minutes_for(rule, start_local, all_day)
            if minutes is not None and 0 <= minutes <= MAX_MINUTES:
                out.append((minutes, rule.kind != KIND_BEFORE, describe_vi(rule)))
        out.sort(key=lambda item: (-item[0], item[1]))  # on a tie the "before" label wins
        seen: set[int] = set()
        labels: list[str] = []
        for minutes, _, label in out:
            if minutes not in seen:
                seen.add(minutes)
                labels.append(label)
        return labels
    labels = []
    for minutes in _collect(DEFAULT_RULES, start_local, True):
        days = -(-minutes // 1440)
        clock = f"{(days * 1440 - minutes) // 60:02d}:{(days * 1440 - minutes) % 60:02d}"
        labels.append(f"{clock} hôm trước" if days == 1 else f"{clock}, {days} ngày trước")
    return labels


def all_same_day_fixed(rules: tuple[ReminderRule, ...] | list[ReminderRule]) -> bool:
    """True when every rule is a fixed clock time on the day of the event."""
    return bool(rules) and all(r.kind == KIND_AT and r.days_before == 0 for r in rules)


def all_within_event_day(rules: tuple[ReminderRule, ...] | list[ReminderRule]) -> bool:
    """True when no rule reaches back to an earlier day (so an all-day event drops them all)."""
    return bool(rules) and all(
        (r.kind == KIND_AT and r.days_before == 0)
        or (r.kind == KIND_BEFORE and (r.minutes or 0) < 1440)
        for r in rules
    )


def dump_rules(rules: tuple[ReminderRule, ...] | list[ReminderRule]) -> list[dict[str, Any]] | None:
    """JSON for the database column; the default set is stored as ``None``."""
    if tuple(rules) == DEFAULT_RULES:
        return None
    out: list[dict[str, Any]] = []
    for rule in rules:
        if rule.kind == KIND_BEFORE:
            out.append({"kind": KIND_BEFORE, "minutes": rule.minutes})
        else:
            assert rule.at_time is not None
            out.append(
                {
                    "kind": KIND_AT,
                    "days_before": rule.days_before,
                    "time": rule.at_time.strftime("%H:%M"),
                }
            )
    return out


def _load_one(item: Any) -> ReminderRule:
    kind = item["kind"]
    if kind == KIND_BEFORE:
        minutes = item["minutes"]
        if (
            not isinstance(minutes, int)
            or isinstance(minutes, bool)
            or not 0 <= minutes <= MAX_MINUTES
        ):
            raise ValueError("bad minutes")
        return ReminderRule(KIND_BEFORE, minutes=minutes)
    if kind == KIND_AT:
        days = item["days_before"]
        if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= MAX_DAYS_BEFORE:
            raise ValueError("bad days_before")
        hour, minute = str(item["time"]).split(":")
        return ReminderRule(KIND_AT, days_before=days, at_time=time(int(hour), int(minute)))
    raise ValueError("bad kind")


def load_rules(raw: Any) -> tuple[ReminderRule, ...]:
    """Rules from the database column. ``None`` or anything unreadable gives the defaults."""
    if raw is None:
        return DEFAULT_RULES
    try:
        if not isinstance(raw, list) or not raw or len(raw) > MAX_RULES:
            raise ValueError("bad list")
        return tuple(_load_one(item) for item in raw)
    except (KeyError, TypeError, ValueError):
        logger.warning("calendar reminder rules are unreadable, using the defaults")
        return DEFAULT_RULES


def _before_phrase(minutes: int) -> str:
    if minutes == 0:
        return "Lúc bắt đầu"
    for size, unit in ((10080, "tuần"), (1440, "ngày"), (60, "giờ")):
        if minutes % size == 0:
            return f"{minutes // size} {unit} trước"
    return f"{minutes} phút trước"


def describe_vi(rule: ReminderRule) -> str:
    """Short Vietnamese label, e.g. ``1 ngày trước``, ``06:30 cùng ngày``, ``20:00 hôm trước``."""
    if rule.kind == KIND_BEFORE:
        return _before_phrase(rule.minutes or 0)
    assert rule.at_time is not None and rule.days_before is not None
    clock = rule.at_time.strftime("%H:%M")
    if rule.days_before == 0:
        return f"{clock} cùng ngày"
    if rule.days_before == 1:
        return f"{clock} hôm trước"
    return f"{clock}, {rule.days_before} ngày trước"


# ---- settings form (Plan 7 F3) -------------------------------------------------------------

FORM_ROWS = MAX_RULES
UNIT_MINUTES: dict[str, int] = {"minute": 1, "hour": 60, "day": 1440, "week": 10080}
UNIT_LABELS_VI: tuple[tuple[str, str], ...] = (
    ("minute", "phút"),
    ("hour", "giờ"),
    ("day", "ngày"),
    ("week", "tuần"),
)
_TOO_FAR = "Xa nhất 4 tuần trước hoạt động."


class ReminderRuleError(Exception):
    """The settings form is not valid. ``field_errors`` maps a row index to a Vietnamese message."""

    def __init__(self, field_errors: dict[int, str]) -> None:
        super().__init__("invalid reminder rules")
        self.field_errors = field_errors


def _pad(values: list[str]) -> list[str]:
    return [*values, *([""] * FORM_ROWS)][:FORM_ROWS]


def _parse_row(kind: str, amount: str, unit: str, days: str, at_text: str) -> ReminderRule:
    if kind == KIND_BEFORE:
        try:
            count = int(amount.strip())
        except ValueError:
            raise ValueError("Số không hợp lệ.") from None
        if count < 0 or unit not in UNIT_MINUTES:
            raise ValueError("Số không hợp lệ.")
        minutes = count * UNIT_MINUTES[unit]
        if minutes > MAX_MINUTES:
            raise ValueError(_TOO_FAR)
        return ReminderRule(KIND_BEFORE, minutes=minutes)
    try:
        day_count = int(days.strip())
    except ValueError:
        raise ValueError("Số không hợp lệ.") from None
    if day_count < 0:
        raise ValueError("Số không hợp lệ.")
    if day_count > MAX_DAYS_BEFORE:
        raise ValueError(_TOO_FAR)
    try:
        hour_text, minute_text = at_text.strip().split(":")
        at_time = time(int(hour_text), int(minute_text))
    except ValueError:
        raise ValueError("Giờ không hợp lệ.") from None
    return ReminderRule(KIND_AT, days_before=day_count, at_time=at_time)


def parse_form(
    kinds: list[str],
    amounts: list[str],
    units: list[str],
    days: list[str],
    times: list[str],
) -> tuple[ReminderRule, ...]:
    """Rules from the form rows. A row whose kind is empty is unused. Raises ReminderRuleError."""
    columns = [_pad(list(col)) for col in (kinds, amounts, units, days, times)]
    errors: dict[int, str] = {}
    rules: list[ReminderRule] = []
    for index, (kind, amount, unit, day, at_text) in enumerate(zip(*columns, strict=True)):
        kind = kind.strip()
        if kind not in (KIND_BEFORE, KIND_AT):
            continue
        try:
            rule = _parse_row(kind, amount, unit.strip(), day, at_text)
        except ValueError as exc:
            errors[index] = str(exc)
            continue
        if rule in rules:
            errors[index] = "Mốc này trùng với mốc phía trên."
            continue
        rules.append(rule)
    if not errors and not rules:
        errors[0] = "Chọn ít nhất 1 mốc nhắc, hoặc bấm Khôi phục mặc định."
    if errors:
        raise ReminderRuleError(errors)
    return tuple(rules)


def _blank_row() -> dict[str, str]:
    return {"kind": "", "amount": "", "unit": "hour", "days_before": "0", "at_time": "08:00"}


def to_form_rows(rules: tuple[ReminderRule, ...] | list[ReminderRule]) -> list[dict[str, str]]:
    """Exactly 5 rows for the form; minutes are shown in the largest unit that divides them."""
    rows: list[dict[str, str]] = []
    for rule in rules[:FORM_ROWS]:
        row = _blank_row()
        row["kind"] = rule.kind
        if rule.kind == KIND_BEFORE:
            minutes = rule.minutes or 0
            unit = "minute"
            for name in ("week", "day", "hour"):
                if minutes and minutes % UNIT_MINUTES[name] == 0:
                    unit = name
                    break
            row["unit"] = unit
            row["amount"] = str(minutes // UNIT_MINUTES[unit])
        elif rule.at_time is not None:
            row["days_before"] = str(rule.days_before or 0)
            row["at_time"] = rule.at_time.strftime("%H:%M")
        rows.append(row)
    rows.extend(_blank_row() for _ in range(FORM_ROWS - len(rows)))
    return rows


def form_rows_from_input(
    kinds: list[str],
    amounts: list[str],
    units: list[str],
    days: list[str],
    times: list[str],
) -> list[dict[str, str]]:
    """Echo the submitted values back to the form (used when validation fails)."""
    columns = [_pad(list(col)) for col in (kinds, amounts, units, days, times)]
    return [
        {"kind": k, "amount": a, "unit": u or "hour", "days_before": d, "at_time": t}
        for k, a, u, d, t in zip(*columns, strict=True)
    ]
