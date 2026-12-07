"""Exact date, time and URL spans in a cleaned announcement."""

import re
from calendar import month_abbr, month_name
from dataclasses import dataclass
from datetime import date

_MONTHS = {
    name.lower(): number
    for names in (month_name, month_abbr)
    for number, name in enumerate(names)
    if name
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE = re.compile(
    rf"(?<![\w/:])(?:"
    r"(?P<iso_year>\d{4})-(?P<iso_month>\d{2})-(?P<iso_day>\d{2})|"
    r"(?P<day>\d{1,2})\s*[/.-]\s*(?P<month>\d{1,2})(?:\s*[/.-]\s*(?P<year>\d{4}))?|"
    r"(?P<vn_day>\d{1,2})\s+tháng\s+(?P<vn_month>\d{1,2})(?:\s+năm\s+(?P<vn_year>\d{4}))?|"
    r"tháng\s+(?P<calendar_month>\d{1,2})\s+(?P<calendar_day>\d{1,2})"
    r"(?:,?\s+(?P<calendar_year>\d{4}))?|"
    rf"(?P<en_month>{_MONTH})\.?\s+(?P<en_day>\d{{1,2}})(?:st|nd|rd|th)?"
    r"(?:,?\s+(?P<en_year>\d{4}))?|"
    rf"(?P<rev_day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<rev_month>{_MONTH})\.?"
    r"(?:,?\s+(?P<rev_year>\d{4}))?)(?![\w/])",
    re.IGNORECASE,
)
CLOCK_PATTERN = re.compile(
    r"(?<![\w/])(?P<hour>[01]?\d|2[0-3])\s*"
    r"(?:(?:[:hg]|giờ)\s*(?P<minute>[0-5]\d)(?!\d)|"
    r"(?:[hg]|giờ)(?!\w)|(?=\s*[ap]\.?m\.?\b))"
    r"(?:\s*(?P<period>[ap]\.?m\.?|sáng|chiều|tối))?(?!\w)",
    re.IGNORECASE,
)
_SECTION_REFERENCE = re.compile(r"\b(?:mục|điều|khoản|section)\s*$", re.I)
_NUMBERED_HEADING = re.compile(r"^\s*(?:[-+*•–—]\s*)?\d+(?:\.\d+)+\.(?=\s|$)")
URL_PATTERN = re.compile(r"https?://[^\s<>\[\]\"“”]+", re.I)


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Offsets in the inspected text and its normalized literal value."""

    start: int
    end: int
    value: str


def _date_value(match: re.Match[str]) -> str | None:
    for prefix in ("iso_", "vn_", "calendar_", "en_", "rev_", ""):
        day = match[f"{prefix}day"]
        if day is None:
            continue
        month = match[f"{prefix}month"]
        year = match[f"{prefix}year"]
        month_number = int(month) if month.isdigit() else _MONTHS[month.lower()]
        try:
            date(int(year) if year else 2000, month_number, int(day))
        except ValueError:
            return None
        return f"{year or 'XXXX'}-{month_number:02d}-{int(day):02d}"
    return None


def date_spans(text: str, offset: int) -> list[SourceSpan]:
    """Read calendar dates and preserve an unstated year as XXXX."""
    urls = tuple(URL_PATTERN.finditer(text))
    heading = _NUMBERED_HEADING.match(text)
    return [
        SourceSpan(offset + match.start(), offset + match.end(), value)
        for match in _DATE.finditer(text)
        if (value := _date_value(match)) is not None
        and (heading is None or match.start() >= heading.end())
        and not any(url.start() <= match.start() < url.end() for url in urls)
        and not _SECTION_REFERENCE.search(text[: match.start()])
    ]


def clock_spans(text: str, offset: int) -> list[SourceSpan]:
    """Read written clock times without treating numbers inside URLs as evidence."""
    urls = tuple(URL_PATTERN.finditer(text))
    clocks = []
    for match in CLOCK_PATTERN.finditer(text):
        if any(url.start() <= match.start() < url.end() for url in urls):
            continue
        hour = int(match["hour"])
        minute = int(match["minute"] or 0)
        period = (match["period"] or "").casefold().replace(".", "")
        if period in {"am", "pm"}:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + 12 * (period == "pm")
        elif period in {"chiều", "tối"} and hour < 12:
            hour += 12
        clocks.append(
            SourceSpan(offset + match.start(), offset + match.end(), f"{hour:02d}:{minute:02d}")
        )
    return clocks
