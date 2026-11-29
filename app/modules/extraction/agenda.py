"""Ground a named activity in the dated section of a multi-event agenda."""

import re
from dataclasses import dataclass

from app.modules.extraction import validate
from app.modules.extraction.dates import ParsedTime, local_date, source_has_date
from app.modules.extraction.vocab import Vocab, fold

_DAY_HEADING = re.compile(
    r"^[ \t]*Ngày[ \t]+(\d{1,2})/(\d{1,2})/(\d{4})[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_VENUE_LABEL = r"(?:địa điểm|venue|location)"
_GENERAL_VENUE = re.compile(rf"^\s*(?:\d+\.\s*)?{_VENUE_LABEL}\s*:\s*(.+)$", re.IGNORECASE)
_GENERAL_TIME = re.compile(r"^\s*(?:\d+\.\s*)?(?:thời gian|time)\s*:", re.IGNORECASE)
_AT_VENUE = re.compile(r"\btại\b", re.IGNORECASE)


@dataclass(frozen=True)
class AgendaDay:
    preamble: str
    body: str
    title_row: str

    def supports_end(self, start: ParsedTime, end: ParsedTime, value: str) -> bool:
        """Use clocks from this date block and require a date for a cross-day end."""
        day_supported = local_date(end.at) == local_date(start.at) or source_has_date(
            end, self.body
        )
        return day_supported and (not end.has_time or validate.source_has_clock(value, self.body))

    def shared_campus(self, start: ParsedTime, vocab: Vocab) -> tuple[str, str] | None:
        """Use a single explicitly stated campus when the general date covers this block."""
        header = self.preamble.splitlines()
        venues = [match[1] for line in header if (match := _GENERAL_VENUE.match(line))]
        if len(venues) != 1 or not any(
            _GENERAL_TIME.match(line) and source_has_date(start, line) for line in header
        ):
            return None
        if _AT_VENUE.search(self.title_row) or any(
            _GENERAL_VENUE.match(line) or ("|" in line and _AT_VENUE.search(line))
            for line in self.body.splitlines()
        ):
            return None

        venue = venues[0].strip()
        folded_venue = fold(venue)
        codes = [
            entry.code
            for entry in vocab.campuses
            if any(
                re.search(rf"(?<!\w){re.escape(term)}(?!\w)", folded_venue) for term in entry.terms
            )
        ]
        if len(codes) == 1 and codes[0] not in ("online", "other"):
            return codes[0], venue
        return None


def find_agenda_day(title: str, start: ParsedTime, source: str) -> AgendaDay | None:
    """Find a title heading in exactly one of at least two explicitly dated agenda blocks."""
    headings = list(_DAY_HEADING.finditer(source))
    if len(headings) < 2:
        return None
    heading_text = re.escape(fold(title))
    event_heading = re.compile(rf"^{heading_text}(?!\w)")
    matching_days = []
    for index, heading in enumerate(headings):
        stop = headings[index + 1].start() if index + 1 < len(headings) else len(source)
        body = source[heading.end() : stop]
        title_row = next(
            (line for line in body.splitlines() if event_heading.match(fold(line).lstrip("-*• "))),
            None,
        )
        if title_row is not None:
            matching_days.append((heading, body, title_row))
    if len(matching_days) != 1:
        return None
    heading, body, title_row = matching_days[0]
    if not source_has_date(start, heading[0]):
        return None
    return AgendaDay(source[: headings[0].start()], body, title_row)
