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
from app.modules.extraction.validate import registration_link, without_ai_directives
from app.modules.extraction.vocab import fold

_DOCUMENT = -1
_RANGE = re.compile(r"\s*(?:[-–—~]|đến(?:\s+hết)?|tới|to|until)\s*(?:ngày|lúc|on)?\s*", re.I)
_DATE_HEADING = re.compile(
    r"^\s*(?:(?:thứ\s+(?:hai|ba|tư|năm|sáu|bảy|[2-7])|chủ nhật)[, ]+)?(?:ngày|date\s*:?)\s+",
    re.I,
)
_TIME_LABEL = re.compile(r"\b(?:thời gian(?: tổ chức)?|date and time|schedule|time)\s*:", re.I)
_REPEATING_SCHEDULE = re.compile(
    r"\b(?:tkb(?: chi tiết)?|thời khóa biểu|lịch học|sessions?)\s*:", re.I
)
_DATE_LIST_GAP = re.compile(
    r"\s*(?:,|&|và|and)\s*(?:(?:thứ\s+(?:hai|ba|tư|năm|sáu|bảy|[2-7])|"
    r"chủ nhật)\s+)?(?:ngày\s+)?",
    re.I,
)
_DEADLINE = re.compile(
    r"(?:hạn|thời gian|từ nay|trước|đến hết|gia hạn|đóng)\b.{0,28}\bđăng ký|"
    r"\bđăng ký\b.{0,20}\b(?:trước(?!\s+(?:đó|đây|khi)\b)|đến hết|hạn)|"
    r"^(?:đăng ký|register|rsvp)\b.{0,240}?\b(?:trước(?!\s+(?:đó|đây|khi)\b)|by|đến hết)\b|"
    r"\b(?:hạn(?:\s+chót)?\s+nộp|thời hạn\s*:\s*(?:trước|đến(?: hết)?))\b|"
    r"\b(?:nộp\s+hồ sơ|dự tuyển|ứng tuyển)\b.{0,100}\b(?:trước|đến hết|hạn chót)\b|"
    r"\b(?:registration deadline|register by|deadline|rsvp by)\b",
    re.I,
)
_NON_EVENT_DATE = re.compile(
    r"\b(?:thời gian (?:tính tích luỹ|tính tích lũy|kiểm tra)|"
    r"danh sách (?:lớp (?:chính thức )?|sinh viên )?(?:sẽ |được )?đăng|"
    r"(?:quyết định|quy chế|văn bản)\s+số)\b",
    re.I,
)
# A contest or campaign held in numbered rounds ("Tuần 1: 07/12–13/12", "Vòng 2: ...").
_ROUND_LABEL = re.compile(
    r"^\s*[-–•*+]?\s*(?:tuần|vòng|đợt|giai đoạn|chặng)(?:\s+thi)?\s+(?:\d+|[ivx]+)\b", re.I
)
_REGISTRATION_WINDOW = re.compile(r"\bthời gian đăng ký\s*:", re.I)
_DEADLINE_EXTENSION = re.compile(r"(?<=[.!?;])\s+(?=gia hạn\s+(?:đến|tới)\b)", re.I)
_WINDOW_END = re.compile(r"\b(?:đến(?: hết)?|tới|until)\b", re.I)
_NOTICE = re.compile(
    r"(?<!\w)(?:hủy(?!\s+đăng ký)|huỷ(?!\s+đăng ký)|hoãn|"
    r"(?:dời|đổi|chuyển)\s+(?:lịch|sang|từ\s+(?:ngày|\d))|"
    r"không diễn ra theo (?:kế hoạch|lịch(?: cũ| đã công bố)?)|"
    r"postponed|cancelled|canceled|rescheduled|lịch mới)(?!\w)",
    re.I,
)
_NEW_SCHEDULE = re.compile(
    r"(?<!\w)(?:(?:dời|đổi|chuyển)\s+(?:lịch\s+)?sang|"
    r"(?:lịch|thời gian|ngày|giờ)\s+mới|rescheduled\s+to)(?!\w)",
    re.I,
)
_ORIGINAL_TO_REPLACEMENT = re.compile(r"\b(?:sang|to)\b", re.I)
_SESSION_LABEL = re.compile(
    r"(?:^(?:(?:[-+*•–—]|[\dIVX]+\.)\s+)?|[:.;?!]\s+)"
    r"(?:buổi\s+(?:\d+|sáng|chiều|tối)|session\s+\d+)\b",
    re.I,
)
_ATTENDANCE = re.compile(
    r"\b(?:điểm danh|chuyên cần|bắt buộc|tham gia đầy đủ|"
    r"all sessions|attendance|check[- ]in)\b",
    re.I,
)
_DRL = re.compile(
    r"(?:điểm\s+rèn\s+luyện|(?<!\w)(?:đrl|drl)(?!\w)|"
    r"\b(?:student activity grades|conduct points|training points)\b)",
    re.I,
)
_DRL_VALUE = re.compile(
    r"(?:(?<![\w./+\-–−])(?:\+\s*)?|\bcộng(?=\d))(\d+(?:[.,]\d+)?)"
    r"(?:\s*[-–—]\s*(\d+(?:[.,]\d+)?))?\s*(?=điểm\s+rèn\s+luyện|đrl\b|drl\b)",
    re.I,
)
_VENUE = re.compile(
    r"\b(?:địa điểm(?:\s+(?:tổ chức|tham gia|học tập chính))?\s*:|"
    r"điểm xuất phát(?:\s+thi)?\s*:|(?:location|venue)\s*(?::|remains\b)|"
    r"(?:tại|at)\s+(?=(?:hội trường|giảng đường|phòng|sân|cơ sở|"
    r"tòa nhà|trường đại học|hall|room)\b))\s*(?P<value>.+)",
    re.I,
)
_LOCATION_END = re.compile(
    r"[,.;]?\s+\b(?:đã bị hủy|bị hủy|tạm hoãn|được dời|sẽ diễn ra|lịch mới)\b|"
    r"[:;]\s+(?=(?:buổi|session)\s+\d+\b)|"
    r"[.!?]\s+(?=(?:sinh viên|ban tổ chức|vui lòng|hạn đăng ký|sự kiện|the)\b)",
    re.I,
)
_ORGANIZER = re.compile(r"\b(?:đơn vị tổ chức|ban tổ chức|organizer)\s*:\s*(?P<value>.+)", re.I)
_ORGANIZER_ATTESTED = re.compile(
    r"(?<!\w)(?P<value>(?:trường\s+đại học|đại học|hội\s+sinh viên|"
    r"đoàn\s+(?:trường|khoa)|trung tâm|khoa|phòng|ban)\s+"
    r"[^,;:.!?\n]{2,100}?)\s+(?=(?:(?:sẽ|đã|tiếp tục)\s+)?"
    r"(?:thông báo\s+tổ chức|tổ chức|phát động|chủ trì|phối hợp|"
    r"gửi\s+đến\s+.{0,80}\bthông tin\s+về)\b)",
    re.I,
)
_ONLINE_CONTEXT = re.compile(r"\b(?:nền tảng|platform|trực tuyến|online|webinar|qua|via)\b", re.I)
_ONLINE_PLATFORM = re.compile(r"\b(?:Microsoft Teams|MS Teams|Google Meet|Zoom|Webex)\b", re.I)
_EVENT_NAME = re.compile(
    r"\b(?:tổ chức|phát động|chủ trì)\s+(?P<value>"
    r"(?:ngày hội|hội thảo|hội thao|cuộc thi|tập huấn|lễ|"
    r"chương trình|tọa đàm|toạ đàm)\s+[^,;.!?\n]{4,140}?)"
    r"(?=\s+[“\"(]|\s+(?:vào ngày|tại|nhằm|với mục đích)\b|[,;.!?]|$)",
    re.I,
)
_ELIGIBILITY = re.compile(
    r"\b(?:đối tượng(?:\s+tham\s+(?:gia|dự))?|điều kiện tham gia|eligibility)"
    r"\s*:\s*(?P<value>.+)",
    re.I,
)
_EVIDENCE = re.compile(
    r"\b(?:(?:yêu cầu\s+)?minh chứng|proof(?:\s+required)?)"
    r"\s*:\s*(?P<value>.+)",
    re.I,
)
_FORMAT = re.compile(r"\b(?:trực tuyến|trực tiếp|online|offline|hybrid|kết hợp)\b", re.I)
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
_NAME_LABEL = re.compile(
    r"^\W*(?:chủ đề|tên hoạt động|tên khóa học|tên chương trình|"
    r"chương trình training|title|topic)\s*:\s*",
    re.I,
)
_TABLE_TITLE = re.compile(r"^\|\s*(?:\d+\s*\|\s*)?(?P<name>[^|]+?)\s*\|")
_BRACKETED_HEADLINE = re.compile(r"\[\s*([^\[\]\n]{4,200}?)\s*\]")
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
    # A Facebook headline "[XUÂN TÌNH NGUYỆN 2027 | MẶT TRẬN TOÁN - TIN HỌC]" or "HỒI ỨC CHIẾN SỰ |
    # BẠN ĐÃ SẴN SÀNG ...?": without this the post had no title candidate, Jev could not name
    # the activity and the post failed three times (2026-12-12). Table rows start with "|".
    bracketed = False
    if (
        primary
        and "|" in text[offset:]
        and not text.lstrip().startswith("|")
        and (whole := _BRACKETED_HEADLINE.fullmatch(text[offset:].rstrip()))
    ):
        offset += whole.start(1)
        text = text[: offset + len(whole.group(1))]
        bracketed = True
    if not bracketed:
        prefix = _TITLE_PREFIX.match(text[offset:])
        if prefix:
            offset += prefix.end()
        if notice_prefix := _TITLE_NOTICE_PREFIX.match(text[offset:]):
            offset += notice_prefix.end()
    body = text[offset:]
    if primary and not bracketed and "|" in body and not text.lstrip().startswith("|"):
        body = body[: body.index("|")].rstrip(" \t-–—")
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
        or ("|" in body and not bracketed)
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


def _schedule_parts(row: SourceSpan, old_schedule: bool) -> list[tuple[SourceSpan, str]]:
    text = row.value
    marker = _NEW_SCHEDULE.search(text)
    if marker is None and _NOTICE.search(text):
        written_dates = date_spans(text, 0)
        if len(written_dates) >= 2:
            first, second = written_dates[:2]
            marker = _ORIGINAL_TO_REPLACEMENT.search(text, first.end, second.start)
    if marker and marker.start():
        cut = row.start + marker.start()
        return [
            (SourceSpan(row.start, cut, text[: marker.start()]), "original"),
            (SourceSpan(cut, row.end, text[marker.start() :]), "replacement"),
        ]
    if marker:
        role = "replacement"
    elif _DEADLINE.search(text):
        if extension := _DEADLINE_EXTENSION.search(text):
            return [
                (
                    SourceSpan(row.start, row.start + extension.start(), text[: extension.start()]),
                    "deadline",
                ),
                (
                    SourceSpan(row.start + extension.end(), row.end, text[extension.end() :]),
                    "deadline",
                ),
            ]
        role = "deadline"
    elif _NON_EVENT_DATE.search(text):
        return []
    elif _SESSION_LABEL.search(text):
        role = "session"
    elif "|" in text and CLOCK_PATTERN.match(text):
        role = "agenda_row"
    else:
        role = "original" if old_schedule else "event"
    return [(row, role)]


def _clock_for_day(
    clocks: list[SourceSpan],
    day: SourceSpan,
    previous: SourceSpan | None,
    following: SourceSpan | None,
) -> list[SourceSpan]:
    return [
        clock
        for clock in clocks
        if (previous is None or clock.start >= previous.end)
        and (following is None or clock.end <= following.start)
        and (
            previous is None
            or clock.start >= day.start
            or day.start - clock.end < clock.start - previous.end
        )
        and (
            following is None
            or clock.start <= day.start
            or clock.start - day.end <= following.start - clock.end
        )
    ]


def _repeated_sessions(
    source: str, scope: int, row: SourceSpan, days: list[SourceSpan], clocks: list[SourceSpan]
) -> list[Candidate]:
    if len(days) < 2 or len(clocks) != 2 or not _REPEATING_SCHEDULE.search(row.value):
        return []
    start_clock, end_clock = clocks
    if (
        end_clock.end > days[0].start
        or start_clock.value >= end_clock.value
        or not _RANGE.fullmatch(source[start_clock.end : end_clock.start])
        or not all(
            _DATE_LIST_GAP.fullmatch(source[before.end : after.start])
            for before, after in zip(days, days[1:], strict=False)
        )
        or len({day.value[:4] for day in days}) != 1
        or (days[0].value.startswith("XXXX-") and len({day.value[5:7] for day in days}) != 1)
    ):
        return []
    sessions = [
        _make(
            source,
            scope,
            "schedule",
            row.start,
            day.end,
            f"{day.value}T{start_clock.value}",
            role="session",
            end_value=f"{day.value}T{end_clock.value}",
        )
        for day in sorted(days, key=lambda item: item.value)
    ]
    total = _make(
        source,
        scope,
        "schedule",
        row.start,
        row.end,
        sessions[0].value,
        role="event",
        end_value=sessions[-1].end_value,
    )
    return [total, *sessions]


def _range_start(start: str, end: str) -> str:
    """The start of a written date range takes its year from the end ("07/12 đến 13/12/2026").

    >>> _range_start("XXXX-12-07", "2026-12-13"), _range_start("XXXX-12-28", "2027-01-04")
    ('2026-12-07', '2026-12-28')
    >>> _range_start("XXXX-12-07", "XXXX-12-13"), _range_start("2026-12-07", "2027-12-13")
    ('XXXX-12-07', '2026-12-07')
    """
    if not start.startswith("XXXX-") or not end[:4].isdigit():
        return start
    year = int(end[:4]) - (start[5:10] > end[5:10])
    return f"{year}{start[4:]}"


def _round_range(source: str, schedules: list[Candidate]) -> Candidate | None:
    """One candidate spanning a contest held in numbered rounds, from the first to the last round.

    Each round alone ("Tuần 1: 07/12–13/12") is not the schedule of the whole contest, so without
    this span the schedule question has no option to choose and the dates are lost.
    """
    rounds = [
        item
        for item in schedules
        if item.role == "event" and item.end_value is not None and _ROUND_LABEL.match(item.text)
    ]
    if len(rounds) < 2 or len({item.scope for item in rounds}) != 1:
        return None
    first, last = rounds[0], max(rounds, key=lambda item: item.end_value or "")
    return _make(
        source,
        first.scope,
        "schedule",
        first.start,
        max(item.end for item in rounds),
        first.value,
        role="rounds",
        end_value=last.end_value,
    )


def _schedule_candidates(
    source: str,
    scope: int,
    row: SourceSpan,
    role: str,
    day_context: SourceSpan | None,
) -> list[Candidate]:
    dates = date_spans(row.value, row.start)
    clocks = clock_spans(row.value, row.start)
    if role == "deadline" and len(dates) > 1 and _REGISTRATION_WINDOW.search(row.value):
        separator = _WINDOW_END.search(source[dates[-2].end : dates[-1].start])
        if separator:
            bound_start = dates[-2].end + separator.end()
            dates = dates[-1:]
            clocks = [clock for clock in clocks if clock.start >= bound_start]
    if role == "event" and (repeated := _repeated_sessions(source, scope, row, dates, clocks)):
        return repeated
    explicit_dates = bool(dates)
    candidates = []
    if not dates and day_context and clocks and role in {"event", "agenda_row", "session"}:
        dates = [day_context]
    if len(dates) == 2 and not clocks and _RANGE.fullmatch(source[dates[0].end : dates[1].start]):
        return [
            _make(
                source,
                scope,
                "schedule",
                row.start,
                row.end,
                _range_start(dates[0].value, dates[1].value),
                role=role,
                end_value=dates[1].value,
            )
        ]
    for index, day in enumerate(dates):
        near = _clock_for_day(
            clocks,
            day,
            dates[index - 1] if index else None,
            dates[index + 1] if index + 1 < len(dates) else None,
        )
        start, end = day.value, None
        if len(near) == 1:
            start = f"{start}T{near[0].value}"
        elif len(near) == 2 and _RANGE.fullmatch(source[near[0].end : near[1].start]):
            start, end = f"{start}T{near[0].value}", f"{start}T{near[1].value}"
        low, high = row.start, row.end
        if len(dates) > 1 and explicit_dates:
            low = min([day.start, *(c.start for c in near)])
            high = max([day.end, *(c.end for c in near)])
        candidates.append(
            _make(source, scope, "schedule", low, high, start, role=role, end_value=end)
        )
    return candidates


def _fields(source: str, row: SourceSpan, scope: int) -> list[Candidate]:
    text = row.value
    items = []
    if label := _NAME_LABEL.match(text):
        remainder = text[label.end() :]
        value = remainder.strip(' "“”.,;:')
        if value:
            start = row.start + label.end() + remainder.index(value)
            items.append(
                _make(source, scope, "name", start, start + len(value), value, role="labelled")
            )
    for match in _EVENT_NAME.finditer(text):
        value = match["value"].rstrip()
        start = row.start + match.start("value")
        items.append(_make(source, scope, "name", start, start + len(value), value))
    for match in _ORGANIZER_ATTESTED.finditer(text):
        value = match["value"].strip()
        start = row.start + match.start("value")
        items.append(
            _make(source, scope, "organizer", start, start + len(value), value, role="attributed")
        )
    if _ONLINE_CONTEXT.search(text):
        for platform in _ONLINE_PLATFORM.finditer(text):
            items.append(
                _make(
                    source,
                    scope,
                    "platform",
                    row.start + platform.start(),
                    row.start + platform.end(),
                    platform[0],
                    role="named_platform",
                )
            )
    for pattern, kind in (
        (_VENUE, "location"),
        (_ORGANIZER, "organizer"),
        (_ELIGIBILITY, "eligibility"),
        (_EVIDENCE, "required_evidence"),
    ):
        for match in pattern.finditer(text):
            quote = match["value"]
            if kind == "location":
                quote = _LOCATION_END.split(quote, maxsplit=1)[0]
            value = quote.rstrip(" ,:;.")
            start = row.start + match.start("value")
            if value:
                role = "labelled" if ":" in match[0][: match.start("value") - match.start()] else ""
                items.append(
                    _make(source, scope, kind, start, start + len(value), value, role=role)
                )
    for match in URL_PATTERN.finditer(text):
        value = match[0].rstrip(".,;:!?")
        while value.endswith(")") and value.count(")") > value.count("("):
            value = value[:-1]
        link, _ = registration_link(value, source, url_directive=False)
        if link is not None:
            start = row.start + match.start()
            items.append(_make(source, scope, "url", start, start + len(value), value))
    for pattern, kind in (
        (_ATTENDANCE, "attendance"),
        (_NOTICE, "notice"),
        (_DRL, "drl"),
        (_FORMAT, "format"),
    ):
        if not pattern.search(text):
            continue
        values = [(None, None)]
        if kind == "drl":
            values = [
                (float(match[1].replace(",", ".")), float((match[2] or match[1]).replace(",", ".")))
                for match in _DRL_VALUE.finditer(text)
            ] or values
        for rank, points in enumerate(values):
            role = str(rank + 1) if len(values) > 1 else ""
            items.append(
                _make(source, scope, kind, row.start, row.end, text, role=role, points=points)
            )
    return items


def _agenda_range(source: str, partners: list[Candidate]) -> Candidate | None:
    if len(partners) < 2:
        return None
    if len({item.value.partition("T")[0] for item in partners}) != 1:
        return None
    return _make(
        source,
        partners[0].scope,
        "schedule",
        partners[0].start,
        partners[-1].end,
        min(item.value for item in partners),
        role="agenda",
        end_value=max(item.end_value or item.value for item in partners),
    )


def _schedule_rows(source: str, scope: _Scope, *, inherited: bool = True) -> list[Candidate]:
    schedules: list[Candidate] = []
    day = scope.day
    replacement = False
    previous: SourceSpan | None = None
    old_schedule = any(_NOTICE.search(row.value) for row in scope.rows) and not all(
        _DEADLINE.search(row.value) for row in scope.rows if _NOTICE.search(row.value)
    )
    if day and scope.title and inherited:
        schedules.append(
            _make(source, scope.id, "schedule", day.start, day.end, day.value, role="inherited")
        )
    days = 0
    for row in scope.rows:
        if heading := _heading_date(row):
            day = heading
            days += 1
        if previous and _TIME_LABEL.search(previous.value) and clock_spans(previous.value, 0):
            row_dates = date_spans(row.value, row.start)
            if row_dates and row_dates[0].start == row.start and not date_spans(previous.value, 0):
                row = SourceSpan(previous.start, row.end, source[previous.start : row.end])
        previous = row
        for part, role in _schedule_parts(row, old_schedule and not replacement):
            replacement = replacement or role == "replacement"
            found = _schedule_candidates(source, scope.id, part, role, day)
            schedules.extend(found)
            if role == "replacement" and _SESSION_LABEL.search(part.value):
                schedules.extend(
                    _make(
                        source,
                        scope.id,
                        "schedule",
                        item.start,
                        item.end,
                        item.value,
                        role="session",
                        end_value=item.end_value,
                    )
                    for item in found
                )
            eligible = date_spans(part.value, part.start)
            if (
                len(eligible) == 1
                and role in {"event", "session", "replacement"}
                and (_TIME_LABEL.search(part.value) or role in {"session", "replacement"})
            ):
                day = eligible[0]
    agenda = [
        item for item in schedules if item.role == "agenda_row" and item.end_value is not None
    ]
    if combined := _agenda_range(source, agenda):
        schedules.append(combined)
    if rounds := _round_range(source, schedules):
        schedules.append(rounds)
    day_times = [
        item for item in schedules if item.role in {"event", "agenda_row"} and "T" in item.value
    ]
    if days >= 2 and len({item.value.partition("T")[0] for item in day_times}) >= 2:
        start = min(day_times, key=lambda item: item.value)
        end = max(day_times, key=lambda item: item.end_value or item.value)
        if end.end_value:
            schedules.append(
                _make(
                    source,
                    scope.id,
                    "schedule",
                    min(start.start, end.start),
                    max(start.end, end.end),
                    start.value,
                    role="agenda",
                    end_value=end.end_value,
                )
            )
    return schedules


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
        for row in scope.rows:
            items.extend(_fields(source, row, scope.id))
        items.extend(_schedule_rows(source, scope))
    items.sort(key=lambda item: (item.start, item.end, item.kind, item.role))
    return CandidateSet(source, tuple({item.id: item for item in items}.values()), scopes)


def candidates_from_excerpt(
    index: CandidateSet, anchor: Candidate, kind: str, start: int, end: int
) -> tuple[Candidate, ...]:
    """Parse only the proposed quote, within the previously identified activity."""
    allowed_start, allowed_end = index.activity_span(anchor)
    if not allowed_start <= start < end <= allowed_end:
        return ()
    rows = tuple(_rows(index.source, start, end))
    if kind == "schedule":
        scope = next((scope for scope in index._scopes if scope.id == anchor.scope), None)
        parsed = _schedule_rows(
            index.source,
            _Scope(anchor.scope, start, end, rows, day=scope.day if scope else None),
            inherited=False,
        )
    else:
        parsed = [item for row in rows for item in _fields(index.source, row, anchor.scope)]
    return tuple(
        item for item in parsed if item.kind == kind and start <= item.start < item.end <= end
    )
