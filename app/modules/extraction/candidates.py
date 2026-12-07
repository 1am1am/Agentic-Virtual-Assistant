"""Collect exact, locally scoped M2 evidence before asking Jev to select it."""

import re
from dataclasses import dataclass, replace

from app.modules.extraction.source_spans import (
    CLOCK_PATTERN,
    URL_PATTERN,
    SourceSpan,
    clock_spans,
    date_spans,
)
from app.modules.extraction.validate import without_ai_directives
from app.modules.extraction.vocab import fold

_DOCUMENT = -1
_DATE_HEADING = re.compile(
    r"^\s*(?:(?:thứ\s+(?:hai|ba|tư|năm|sáu|bảy|[2-7])|chủ nhật)[, ]+)?(?:ngày|date\s*:?)\s+",
    re.I,
)
_TIME_LABEL = re.compile(r"\b(?:thời gian(?: tổ chức)?|date and time|schedule|time)\s*:", re.I)
_VENUE = re.compile(
    r"\b(?:địa điểm(?:\s+(?:tổ chức|tham gia|học tập chính))?\s*:|"
    r"điểm xuất phát(?:\s+thi)?\s*:|(?:location|venue)\s*(?::|remains\b)|"
    r"(?:tại|at)\s+(?=(?:hội trường|giảng đường|phòng|sân|cơ sở|"
    r"tòa nhà|trường đại học|hall|room)\b))\s*(?P<value>.+)",
    re.I,
)
_EVENT_HEAD = re.compile(
    r"^(?:chuỗi\s+)?(?:hội thảo|hội thao|ngày hội|ngày truyền thống|lễ|"
    r"tọa đàm|toạ đàm|workshop|webinar|talkshow|chương trình|cuộc thi|"
    r"lớp kỹ năng|hoạt động|khóa học|training|tham quan|buổi giới thiệu|sự kiện)\b",
    re.I,
)
_TITLE_PREFIX = re.compile(
    r"^(?:(?:\[[^\]\n]+\]\s*)|(?:thông báo(?:\s+về việc|\s+tổ chức)?|"
    r"đăng ký(?:\s+tham dự|\s+tham gia)?|"
    r"registration for|tổng kết|ban tổ chức thông báo)(?:\s*[:–—-]\s*|\s+))+",
    re.I,
)
_TITLE_NOTICE_PREFIX = re.compile(
    r"^(?:hủy|huỷ|(?:tạm\s+)?hoãn|(?:dời|đổi|lùi)\s+lịch)"
    r"\s+(?!đăng ký\b)(?=\w)",
    re.I,
)
_TITLE_END = re.compile(
    r"\s+(?:của\s+trường|sẽ\s+(?:diễn ra|được tổ chức)|"
    r"(?:vẫn|đã|không)\s+(?:diễn ra|tổ chức)|dự kiến|được tổ chức|diễn ra\s+(?:lúc|ngày)|"
    r"(?:được|bị)\s+(?:hủy|huỷ|hoãn|dời|chuyển|đổi)|"
    r"is\s+(?:postponed|cancelled|scheduled)|will\s+(?:be held|take place)|"
    r"lúc\s+\d+|ngày\s+\d+|tại\s+(?:hội trường|cơ sở)|là một trong)\b|"
    r"\s*:\s*(?=(?:lịch|thời gian|ngày|giờ)\s+(?:gốc|cũ|ban đầu|mới|đã công bố)\b)|"
    r"[.!?](?=\s+[A-ZĐÀ-Ỹ])",
    re.I,
)
_TITLE_SECTION = re.compile(
    r"^(?:thông báo|cập nhật(?:\s+\w+){0,4}|chương trình(?:\s+cụ thể)?(?:\s+như sau)?|"
    r"hoạt động (?:xuyên suốt|tập trung)|sự kiện|nội dung)\s*[:.!-]*$",
    re.I,
)
_SPORT_PART = re.compile(r"\s+[-–—]\s+môn\s+", re.I)
_STRIP_BULLET = re.compile(r"^\s*(?:[-+*•–—]|[\dIVX]+\.)\s+", re.I)
_SENTENCE_BOUNDARY = re.compile(
    r"(?<=[.!?])\s+(?=(?:(?:lịch|thời gian|ngày|giờ) mới|buổi\s+\d+|session\s+\d+|the venue|"
    r"sinh viên\s+có thể|hạn đăng ký|đăng ký|register|rsvp|sự kiện)\b)|"
    r"(?<=\|)\s+(?=(?:hạn đăng ký|đăng ký trước|register by|registration deadline)\b)",
    re.I,
)
_REGISTRATION_HEADING = re.compile(
    r"^(?:thông tin chi tiết và đăng ký|đăng ký các hoạt động)\b", re.I
)
_REGISTRATION_PREFIX = re.compile(r"^(?:đăng ký|registration for)\b", re.I)
_EN_EVENT_TAIL = re.compile(r"\b(?:workshop|webinar|conference|seminar|festival)\b", re.I)
_NARRATIVE_START = re.compile(r"^(?:chương trình|hội thảo|sự kiện)\s+(?:có|hướng đến|gồm)\b", re.I)
_TABLE_TITLE = re.compile(r"^\|\s*(?:\d+\s*\|\s*)?(?P<name>[^|]+?)\s*\|")
_TITLE_ALIAS = re.compile(r'(?:\[([^\]\n]{4,170})\]|["“]([^"”\n]{4,170})["”])')
MAX_TITLES = 24


@dataclass(frozen=True, slots=True)
class Candidate:
    """Exact span in the cleaned source and a value Python can reconstruct from it."""

    id: str
    kind: str
    start: int
    end: int
    text: str
    value: str
    scope: int
    role: str = ""
    end_value: str | None = None
    points_min: float | None = None
    points_max: float | None = None


@dataclass(frozen=True, slots=True)
class _Scope:
    id: int
    start: int
    end: int
    rows: tuple[SourceSpan, ...]
    title: SourceSpan | None = None
    day: SourceSpan | None = None


@dataclass(frozen=True)
class CandidateSet:
    """Local evidence index. A sibling activity's evidence is excluded by construction."""

    source: str
    items: tuple[Candidate, ...]
    _scopes: tuple[_Scope, ...]

    def for_kind(self, kind: str) -> tuple[Candidate, ...]:
        """Return evidence of a kind in source order."""
        return tuple(item for item in self.items if item.kind == kind)

    def activity_span(self, anchor: Candidate) -> tuple[int, int]:
        """Return the exact source interval owned by a title candidate."""
        for scope in self._scopes:
            if scope.id == anchor.scope:
                return scope.start, scope.end
        return anchor.start, anchor.end

    def for_activity(self, anchor: Candidate, kind: str) -> tuple[Candidate, ...]:
        """Return evidence owned by an activity, allowing explicitly dated shared venues."""
        owned = tuple(item for item in self.for_kind(kind) if item.scope == anchor.scope)
        if owned or kind != "location":
            return owned
        scope = next((scope for scope in self._scopes if scope.id == anchor.scope), None)
        if scope is None or scope.day is None:
            return ()
        day = scope.day.value
        public_plan = any(
            item.scope == _DOCUMENT
            and item.kind == "schedule"
            and item.role == "event"
            and item.value.split("T", 1)[0] == day
            and _TIME_LABEL.search(item.text)
            for item in self.items
        )
        if not public_plan:
            return ()
        venues = tuple(item for item in self.for_kind(kind) if item.scope == _DOCUMENT)
        explicit = tuple(item for item in venues if item.role == "labelled")
        choices = explicit or venues
        return (replace(choices[0], role="shared"),) if len(choices) == 1 else ()


def _rows(source: str, start: int = 0, end: int | None = None) -> list[SourceSpan]:
    rows = []
    for match in re.finditer(r"[^\r\n]+", source[start:end]):
        row = match[0]
        first = start + match.start()
        cuts = [0, *(m.end() for m in _SENTENCE_BOUNDARY.finditer(row)), len(row)]
        for begin, finish in zip(cuts, cuts[1:], strict=False):
            piece = row[begin:finish]
            if piece.strip():
                begin += len(piece) - len(piece.lstrip())
                finish -= len(piece) - len(piece.rstrip())
                rows.append(SourceSpan(first + begin, first + finish, row[begin:finish]))
    return rows


def _heading_date(row: SourceSpan) -> SourceSpan | None:
    heading = _DATE_HEADING.match(row.value)
    if heading is None:
        return None
    dates = date_spans(row.value, row.start)
    if (
        len(dates) == 1
        and dates[0].start == row.start + heading.end()
        and (
            not (tail := row.value[dates[0].end - row.start :].strip(" :"))
            or (tail[0] in "–—-" and not clock_spans(tail, 0))
        )
    ):
        return dates[0]
    return None


def _title(row: SourceSpan, primary: bool) -> SourceSpan | None:
    text = row.value
    if table := _TABLE_TITLE.match(text):
        # A named table row has its own scope only when it includes a date.
        # Jev still decides if it represents a separate activity.
        if not date_spans(text[table.end() :], row.start + table.end()):
            return None
        start, end = table.span("name")
        text = table["name"]
        row = SourceSpan(row.start + start, row.start + end, text)
        primary = False
    bullet = _STRIP_BULLET.match(text)
    offset = bullet.end() if bullet else 0
    prefix = _TITLE_PREFIX.match(text[offset:])
    if prefix:
        offset += prefix.end()
    if notice_prefix := _TITLE_NOTICE_PREFIX.match(text[offset:]):
        offset += notice_prefix.end()
    body = text[offset:]
    if (
        not body
        or _TITLE_SECTION.fullmatch(body)
        or _heading_date(row)
        or _TIME_LABEL.match(body)
        or _VENUE.match(body)
        or URL_PATTERN.match(body)
        or (
            not primary
            and (
                _REGISTRATION_PREFIX.match(text)
                or _NARRATIVE_START.match(body)
                or (bullet and not date_spans(body, 0))
                or not (_EVENT_HEAD.match(body) or _EN_EVENT_TAIL.search(body[:80]))
            )
        )
        or CLOCK_PATTERN.match(body)
        or "|" in body
    ):
        return None
    stop = _TITLE_END.search(body)
    end = stop.start() if stop else len(body)
    sport = _SPORT_PART.search(body, endpos=end)
    if sport:
        end = sport.start()
    value = body[:end].rstrip(" \t,;:.!?")
    if not 4 <= len(value) <= 220 or _TITLE_SECTION.fullmatch(value):
        return None
    return SourceSpan(row.start + offset, row.start + offset + len(value), value)


def _scopes(source: str) -> tuple[_Scope, ...]:
    result: list[_Scope] = []
    rows: list[SourceSpan] = []
    scope_start = 0
    title = day = None
    titles = 0

    def finish(end: int) -> None:
        if rows:
            number = _DOCUMENT if not result else len(result)
            result.append(_Scope(number, scope_start, end, tuple(rows), title, day))

    source_rows = _rows(source)
    for number, row in enumerate(source_rows):
        if heading := _heading_date(row):
            following = source_rows[number + 1] if number + 1 < len(source_rows) else None
            if following and _title(following, primary=False):
                finish(row.start)
                rows, scope_start, title, day = [], row.start, None, heading
                continue
        if _REGISTRATION_HEADING.match(row.value) and day:
            finish(row.start)
            rows, scope_start, title, day = [], row.start, None, None
        candidate = _title(row, primary=not result and title is None and day is None)
        if candidate and title:
            current, other = fold(title.value), fold(candidate.value)
            if current == other or (day is None and current.startswith(f"{other} ")):
                candidate = None
            elif day is None and not date_spans(row.value, row.start):
                following = source_rows[number + 1].value if number + 1 < len(source_rows) else ""
                if not (_TIME_LABEL.search(following) or _VENUE.match(following)):
                    candidate = None
        if candidate and titles < MAX_TITLES:
            titles += 1
            if title:
                finish(row.start)
                rows, scope_start = [], row.start
            title = candidate
        rows.append(row)
    finish(len(source))
    return tuple(result)


def _make(
    source: str,
    scope: int,
    kind: str,
    start: int,
    end: int,
    value: str,
    *,
    role: str = "",
    end_value: str | None = None,
    points: tuple[float | None, float | None] = (None, None),
) -> Candidate:
    # IDs do not depend on the order in which the heuristic passes run.
    return Candidate(
        f"{kind}_{scope}_{start}_{end}_{role}",
        kind,
        start,
        end,
        source[start:end],
        value,
        scope,
        role,
        end_value,
        *points,
    )


def build_candidates(source: str) -> CandidateSet:
    """Build an evidence index for canonical announcement text (directives removed)."""
    source, _ = without_ai_directives(source)
    scopes = _scopes(source)
    items = []
    for scope in scopes:
        if title := scope.title:
            heading = next((row for row in scope.rows if row.start <= title.start < row.end), None)
            role = "table_row" if heading and _TABLE_TITLE.match(heading.value) else ""
            items.append(
                _make(source, scope.id, "title", title.start, title.end, title.value, role=role)
            )
            if heading:
                for match in _TITLE_ALIAS.finditer(heading.value):
                    group = 1 if match[1] else 2
                    value = match[group]
                    start = heading.start + match.start(group)
                    items.append(_make(source, scope.id, "name", start, start + len(value), value))
    items.sort(key=lambda item: (item.start, item.end, item.kind, item.role))
    return CandidateSet(source, tuple({item.id: item for item in items}.values()), scopes)
