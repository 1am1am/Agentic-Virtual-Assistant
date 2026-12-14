"""Jinja filters: vn_datetime, vn_date, points, campus_label, tag_label, category_name, field_label, weekday_label, vn_time, vn_input_datetime.

Owner: M1 | Layer: edge | Status: implemented (T1.7 chunk A; weekday_label and vn_time added in the CI fix: M8 pages need them; vn_input_datetime added by M1-1: M9 forms)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
Contract: docs/modules/Frontend_and_User_Interface.md §5 (date format, labels), IO rules IO-08, IO-27, IO-31

Rules shared by every filter
- ``None`` is safe: the filter returns ``""`` (the template decides the fallback), except ``points``,
  which returns the fixed label "Chưa rõ" (Frontend doc §5, "Unknown").
- An unknown code returns the code itself: a page never crashes because a vocabulary is behind.
- Filters return plain ``str``, never ``Markup``: Jinja autoescape still escapes the result.
- No filter reads the clock; dates are converted with ``app.core.timeutil.to_local`` (IO-31, IO-32).
- Labels come from ``data/vocab/*.yaml`` (read once, cached; ``reload_vocab()`` clears the cache).
  Category names come from the active regulation, so ``category_name`` takes them from the caller.

``register_filters(env)`` puts all of them on a Jinja environment; ``app/main.py`` calls it once on
``app.core.templating.templates.env``.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from types import MappingProxyType

import yaml
from jinja2 import Environment

from app.core.timeutil import to_local

logger = logging.getLogger(__name__)

VOCAB_DIR = Path(__file__).resolve().parents[2] / "data" / "vocab"

UNKNOWN_VI = "Chưa rõ"
YEAR_INFERRED_VI = "(năm suy đoán)"
# date.weekday(): 0 = Monday ... 6 = Sunday (IO-35)
WEEKDAYS_VI = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")


# --------------------------------------------------------------------------- vocabularies


@cache
def _labels(filename: str) -> Mapping[str, str]:
    """Return ``code -> Vietnamese label`` for one file of ``data/vocab`` (read once).

    A flat file (``activity_tags.yaml``, ``activity_fields.yaml``) maps a code to its label; a file
    with entries (``campuses.yaml``) maps a code to ``entry["name"]``. A missing or broken file gives
    an empty mapping and one warning, so pages keep rendering with the raw codes.
    """
    try:
        data = yaml.safe_load((VOCAB_DIR / filename).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        logger.warning("vocabulary file unreadable: %s", filename)
        return MappingProxyType({})
    labels: dict[str, str] = {}
    if isinstance(data, Mapping):
        for code, entry in data.items():
            if isinstance(entry, str):
                labels[str(code)] = entry
            elif isinstance(entry, Mapping) and isinstance(entry.get("name"), str):
                labels[str(code)] = entry["name"]
    return MappingProxyType(labels)


def reload_vocab() -> None:
    """Forget the cached vocabulary files (tests, or after editing a YAML while the app runs)."""
    _labels.cache_clear()


def _key(code: object) -> str:
    """Return the string value of a code or a ``StrEnum`` member; ``None`` and ``""`` give ``""``.

    >>> _key(None)
    ''
    >>> from app.contracts.enums import ActivityTag
    >>> _key(ActivityTag.VOLUNTEER)
    'volunteer'
    """
    if code is None:
        return ""
    return str(getattr(code, "value", code))


def _label(filename: str, code: object) -> str:
    """Return the label of ``code`` in ``filename``, the code itself when unknown, ``""`` for None."""
    key = _key(code)
    if not key:
        return ""
    return _labels(filename).get(key, key)


def campus_label(code: object) -> str:
    """Return the campus name for a code of ``campuses.yaml`` (IO-41).

    >>> campus_label("nvc")
    'Cơ sở Nguyễn Văn Cừ'
    >>> campus_label("mars"), campus_label(None)
    ('mars', '')
    """
    return _label("campuses.yaml", code)


def tag_label(tag: object) -> str:
    """Return the Vietnamese label of an ``ActivityTag`` value (``activity_tags.yaml``).

    >>> tag_label("blood_donation")
    'Hiến máu'
    >>> tag_label(None)
    ''
    """
    return _label("activity_tags.yaml", tag)


def field_label(field: object) -> str:
    """Return the Vietnamese label of an ``ActivityField`` value (``activity_fields.yaml``, IO-27).

    >>> field_label("registration_deadline")
    'Hạn đăng ký'
    >>> field_label(None)
    ''
    """
    return _label("activity_fields.yaml", field)


def category_name(code: object, names: Mapping[str, str] | None = None) -> str:
    """Return the name of a ĐRL category code from ``names`` (code -> name), else the code itself.

    Category codes and names are declared in the active regulation (IO-40), not in ``data/vocab``,
    and a filter has no database session, so the route passes ``names`` (for example
    ``{c.code: c.name for c in regulation.categories}``). The filter never invents a name.

    >>> category_name("c1", {"c1": "Ý thức học tập"})
    'Ý thức học tập'
    >>> category_name("c9", {"c1": "Ý thức học tập"}), category_name("c1"), category_name(None)
    ('c9', 'c1', '')
    """
    key = _key(code)
    if not key:
        return ""
    if names is None:
        return key
    return names.get(key, key)


# --------------------------------------------------------------------------- dates and numbers


def weekday_label(weekday: object) -> str:
    """Return the Vietnamese name of a weekday number, 0 = Monday ... 6 = Sunday (IO-35).

    Used by the M8 busy-slot and timetable pages (``{{ slot.weekday | weekday_label }}``) and by
    their weekday ``<select>``. ``None`` gives ``""``; anything that is not a number from 0 to 6
    returns its text unchanged, so a page never crashes on a bad value (same rule as the labels).

    >>> weekday_label(0), weekday_label(5), weekday_label(6)
    ('Thứ Hai', 'Thứ Bảy', 'Chủ Nhật')
    >>> weekday_label(None), weekday_label(9)
    ('', '9')
    """
    if weekday is None:
        return ""
    if (
        isinstance(weekday, int)
        and not isinstance(weekday, bool)
        and 0 <= weekday < len(WEEKDAYS_VI)
    ):
        return WEEKDAYS_VI[weekday]
    return _key(weekday)


def _format_date(local: date) -> str:
    """Return ``Thứ Bảy, 21/11/2026`` for a local date or datetime.

    >>> _format_date(date(2026, 11, 21))
    'Thứ Bảy, 21/11/2026'
    """
    return f"{WEEKDAYS_VI[local.weekday()]}, {local:%d/%m/%Y}"


def vn_datetime(
    value: datetime | None,
    end: datetime | None = None,
    *,
    has_time: bool = True,
    year_inferred: bool = False,
) -> str:
    """Format an aware UTC datetime in ``Asia/Ho_Chi_Minh`` (Frontend doc §5, IO-31).

    - Same-day range: ``Thứ Bảy, 21/11/2026 · 07:30–11:00``.
    - Other-day end: ``Thứ Bảy, 21/11/2026 · 09:00 – Chủ Nhật, 22/11/2026 · 10:00``.
    - ``has_time=False`` (date-only, IO-33): no time; an end on another day gives a date range.
    - ``year_inferred=True`` appends "(năm suy đoán)".
    - ``None`` gives ``""``. A naive datetime raises ``ValueError`` (a bug, IO-31).

    >>> from datetime import UTC
    >>> vn_datetime(datetime(2026, 11, 21, 0, 30, tzinfo=UTC), datetime(2026, 11, 21, 4, 0, tzinfo=UTC))
    'Thứ Bảy, 21/11/2026 · 07:30–11:00'
    >>> vn_datetime(datetime(2026, 11, 20, 17, 0, tzinfo=UTC), has_time=False)
    'Thứ Bảy, 21/11/2026'
    >>> vn_datetime(None)
    ''
    """
    if value is None:
        return ""
    start = to_local(value)
    finish = to_local(end) if end is not None else None
    if has_time:
        text = f"{_format_date(start)} · {start:%H:%M}"
        if finish is not None:
            if finish.date() == start.date():
                text += f"–{finish:%H:%M}"
            else:
                text += f" – {_format_date(finish)} · {finish:%H:%M}"
    else:
        text = _format_date(start)
        if finish is not None and finish.date() != start.date():
            text += f" – {_format_date(finish)}"
    if year_inferred:
        text += f" {YEAR_INFERRED_VI}"
    return text


def vn_date(value: datetime | date | None, *, year_inferred: bool = False) -> str:
    """Format a date: an aware datetime is converted to local time first, a plain ``date`` is kept.

    >>> vn_date(date(2026, 11, 21))
    'Thứ Bảy, 21/11/2026'
    >>> vn_date(date(2026, 11, 21), year_inferred=True)
    'Thứ Bảy, 21/11/2026 (năm suy đoán)'
    >>> vn_date(None)
    ''
    """
    if value is None:
        return ""
    local = to_local(value) if isinstance(value, datetime) else value
    text = _format_date(local)
    if year_inferred:
        text += f" {YEAR_INFERRED_VI}"
    return text


def vn_time(value: datetime | None) -> str:
    """Format the clock time of an aware UTC datetime in ``Asia/Ho_Chi_Minh`` as ``HH:MM``.

    Used after ``vn_datetime`` when a page prints a range itself (M8 busy-time preview:
    ``{{ i.start | vn_datetime }}–{{ i.end | vn_time }}``). ``None`` gives ``""``; a naive datetime
    raises ``ValueError`` (a bug, IO-31).

    >>> from datetime import UTC
    >>> vn_time(datetime(2026, 11, 21, 4, 0, tzinfo=UTC))
    '11:00'
    >>> vn_time(None)
    ''
    """
    if value is None:
        return ""
    return f"{to_local(value):%H:%M}"


def vn_input_datetime(value: datetime | str | None, has_time: bool = True) -> str:
    """Format an aware datetime as the value of an HTML date/time input, in ``Asia/Ho_Chi_Minh``.

    ``has_time=True`` gives ``YYYY-MM-DDTHH:MM`` (``<input type="datetime-local">``);
    ``has_time=False`` gives ``YYYY-MM-DD`` of the Vietnamese calendar day (``<input type="date">``,
    IO-33: a date-only value is stored as 00:00 local). Any aware datetime is accepted, not only UTC.
    ``None`` gives ``""``; a ``str`` (e.g. preserved raw form input on validation error) is returned
    as-is; a naive datetime raises ``ValueError`` (a bug, IO-31). Seconds are dropped.

    >>> from datetime import UTC
    >>> vn_input_datetime(datetime(2026, 12, 12, 1, 0, tzinfo=UTC))
    '2026-12-12T08:00'
    >>> vn_input_datetime(datetime(2026, 12, 11, 17, 0, tzinfo=UTC), has_time=False)
    '2026-12-12'
    >>> vn_input_datetime(None)
    ''
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    local = to_local(value)
    if has_time:
        return f"{local:%Y-%m-%dT%H:%M}"
    return local.date().isoformat()


def points(value: float | Decimal | None) -> str:
    """Format ĐRL points: at most 2 decimals, no trailing zeros, decimal comma (Vietnamese).

    ``None`` (and anything that is not a finite number) gives "Chưa rõ", never ``0`` (IO-08).

    >>> points(7.5), points(10), points(2.25), points(0)
    ('7,5', '10', '2,25', '0')
    >>> points(None)
    'Chưa rõ'
    """
    if value is None:
        return UNKNOWN_VI
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return UNKNOWN_VI
    if not number.is_finite():  # a quiet NaN passes quantize() without raising
        return UNKNOWN_VI
    text = format(number, "f").rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text.replace(".", ",")


# --------------------------------------------------------------------------- registration

FILTERS: Mapping[str, Callable[..., str]] = MappingProxyType(
    {
        "vn_datetime": vn_datetime,
        "vn_date": vn_date,
        "points": points,
        "campus_label": campus_label,
        "tag_label": tag_label,
        "category_name": category_name,
        "field_label": field_label,
        "weekday_label": weekday_label,
        "vn_time": vn_time,
        "vn_input_datetime": vn_input_datetime,
    }
)


def register_filters(env: Environment) -> None:
    """Register every filter of this module on a Jinja environment.

    >>> env = Environment(autoescape=True)
    >>> register_filters(env)
    >>> env.from_string("{{ 7.5 | points }}").render()
    '7,5'
    """
    env.filters.update(FILTERS)
