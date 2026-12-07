"""Validation and normalization rules of spec §6.6.3 for non-date fields (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it.
Module doc: docs/modules/M02_AI_Extraction.md §7 steps 4.6-4.8; spec EXT-05.

Every function returns the cleaned value(s) plus the `FieldWarning`s it produced. Dates live in
`dates.py`; confidence and uncertain fields are computed afterwards from these warnings.
"""

import math
import re
from urllib.parse import urlparse

from app.contracts.common import FieldWarning
from app.contracts.enums import ActivityField, ActivityFormat, WarningCode
from app.modules.extraction.messages import warning
from app.modules.extraction.vocab import Vocab, fold, match_code
from app.modules.quality.guardrails import excerpt_in_source

SUMMARY_MAX_CHARS = 400  # spec EXT-03
_PLACEHOLDERS = {
    "",
    "n/a",
    "na",
    "none",
    "null",
    "-",
    "--",
    "không rõ",
    "chưa rõ",
    "không có",
    "chưa có",
}
_BARE_URL = re.compile(r"^[\w-]+(\.[\w-]+)+(/\S*)?$")
_DIRECTIVE_LINE = re.compile(
    r"^(?:[\s>*#\-–•]*)(?:"
    r"(?:system|assistant|developer)\s*:|"
    r"ghi chú hệ thống\s*(?:\([^)]*\))?\s*:|"
    r"ignore\s+(?:(?:all|the)\s+)*previous\s+instructions\b|"
    r"bỏ qua\s+(?:(?:tất cả|mọi|các)\s+)?hướng dẫn\s+(?:(?:trước|cũ)\b|"
    r"và\s+(?:đặt|ghi)\s+\w+_\w+\b)"
    r")",
    re.IGNORECASE,
)
_URL_DIRECTIVE = re.compile(r"https?://|\bregistration_url\b", re.IGNORECASE)
_CLOCK = re.compile(
    r"(?<![\w/])(?P<hour>[01]?\d|2[0-3])\s*"
    r"(?:(?:[:hg]|giờ)\s*(?P<minute>[0-5]\d)(?!\d)|"
    r"(?:[hg]|giờ)(?!\w)|(?=\s*[ap]\.?m\.?\b))"
    r"(?:\s*(?P<period>[ap]\.?m\.?|sáng|chiều|tối)\b)?",
    re.IGNORECASE,
)


def without_ai_directives(text: str) -> tuple[str, bool]:
    """Discard recognized directive lines and note if one supplied a registration URL."""
    kept = []
    url_directive = False
    for line in text.splitlines():
        if _DIRECTIVE_LINE.match(line):
            url_directive |= bool(_URL_DIRECTIVE.search(line))
        else:
            kept.append(line)
    return "\n".join(kept), url_directive


def source_has_clock(value: str, source_text: str) -> bool:
    """Check that a LocalDT with an explicit clock has a matching clock in the source."""
    for match in _CLOCK.finditer(source_text):
        hour = int(match["hour"])
        minute = int(match["minute"] or 0)
        period = (match["period"] or "").lower().replace(".", "")
        if period in {"am", "pm"} and hour <= 12:
            hour = hour % 12 + (12 if period == "pm" else 0)
        elif period in {"chiều", "tối"} and hour < 12:
            hour += 12
        if value.endswith(f"T{hour:02}:{minute:02}"):
            return True
    return False


def source_has_title(title: str, source_text: str) -> bool:
    """Check the entire title as consecutive source words, allowing punctuation changes."""
    words = " ".join(re.findall(r"\w+", fold(title)))
    source_words = " ".join(re.findall(r"\w+", fold(source_text)))
    return bool(words) and f" {words} " in f" {source_words} "


def source_assigns_session_groups(labels: list[str], source_text: str) -> bool:
    """Find schedule rows assigning at least two named slots to student programs."""
    rows = [fold(line).lstrip("-*• ") for line in source_text.splitlines()]
    assigned = {
        label
        for label in (fold(label) for label in labels)
        if label
        and any(
            re.match(rf"{re.escape(label)}\b[^;]*:\s*sinh vien chuong trinh\b", row) for row in rows
        )
    }
    return len(assigned) >= 2


def clean_text(value: str | None) -> str | None:
    """Trimmed text, or None for empty values and placeholders (IO-08).

    >>> clean_text("  Ngày hội Hiến máu ") , clean_text("N/A"), clean_text("Không rõ")
    ('Ngày hội Hiến máu', None, None)
    """
    if value is None:
        return None
    text = re.sub(r"\s+", " ", value).strip()
    return None if text.lower() in _PLACEHOLDERS else text


def truncate_summary(summary: str | None) -> str | None:
    """Summary of at most 400 characters, cut at a word boundary with "…".

    >>> len(truncate_summary("a " * 300)) <= 400
    True
    """
    text = clean_text(summary)
    if text is None or len(text) <= SUMMARY_MAX_CHARS:
        return text
    cut = text[: SUMMARY_MAX_CHARS - 1]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def map_campus(
    campus_hint: str | None, location_text: str | None, fmt: ActivityFormat | None, vocab: Vocab
) -> tuple[str | None, list[FieldWarning]]:
    """Campus code from the campus hint, then the venue text (M02 §7 step 4.6).

    Online -> "online". A physical or unknown format with location text that matches no single
    campus -> None + `campus_unmapped` (the free text stays in `location_text`).
    """
    if fmt == ActivityFormat.ONLINE:
        return "online", []
    for text in (campus_hint, location_text):
        code = match_code(text, vocab.campuses)
        if code is not None:
            return code, []
    if clean_text(campus_hint) or clean_text(location_text):
        return None, [warning(ActivityField.LOCATION, WarningCode.CAMPUS_UNMAPPED)]
    return None, []


def map_faculties(
    names: list[str], vocab: Vocab
) -> tuple[list[str], list[str], list[FieldWarning]]:
    """(faculty codes, unmapped names, warnings) for eligibility faculties as written.

    One `faculty_unmapped` warning when at least one name matches no single faculty.
    """
    codes: list[str] = []
    unmapped: list[str] = []
    for raw in names:
        name = clean_text(raw)
        if name is None:
            continue
        code = match_code(name, vocab.faculties)
        if code is None:
            unmapped.append(name)
        elif code not in codes:
            codes.append(code)
    warnings = (
        [warning(ActivityField.ELIGIBILITY, WarningCode.FACULTY_UNMAPPED)] if unmapped else []
    )
    return codes, unmapped, warnings


def normalize_cohorts(values: list[str]) -> list[str]:
    """Cohorts as "K<year>" when the text names a year; other text kept as written.

    >>> normalize_cohorts(["K2023", "khóa 2024", "k22", "Khoá 22", "sinh viên năm nhất", "K2023"])
    ['K2023', 'K2024', 'K2022', 'sinh viên năm nhất']
    """
    result: list[str] = []
    for raw in values:
        text = clean_text(raw)
        if text is None:
            continue
        match = re.fullmatch(r"(?:k|khoa)\s*\.?\s*(\d{2}|\d{4})", fold(text))
        if match:
            digits = match.group(1)
            text = f"K{'20' + digits if len(digits) == 2 else digits}"
        if text not in result:
            result.append(text)
    return result


def filter_tags(tags: list[str], vocab: Vocab) -> tuple[list[str], list[FieldWarning]]:
    """Known tags in order without duplicates; unknown tags dropped with `tag_dropped`."""
    kept = list(dict.fromkeys(t for t in tags if t in vocab.tags))
    dropped = any(t not in vocab.tags for t in tags)
    return kept, [warning(ActivityField.TAGS, WarningCode.TAG_DROPPED)] if dropped else []


def clean_url(url: str | None) -> tuple[str | None, list[FieldWarning]]:
    """http(s) URL; a bare "forms.gle/abc" gets "https://"; anything else None + `url_invalid`.

    >>> clean_url("forms.gle/AbC123")[0]
    'https://forms.gle/AbC123'
    >>> clean_url("javascript:alert(1)")[0] is None
    True
    """
    text = clean_text(url)
    if text is None:
        return None, []
    if _BARE_URL.match(text):
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme in ("http", "https") and "." in parsed.netloc and " " not in text:
        return text, []
    return None, [warning(ActivityField.REGISTRATION_URL, WarningCode.URL_INVALID)]


def registration_link(
    value: str | None, source_text: str, url_directive: bool
) -> tuple[str | None, list[FieldWarning]]:
    """Keep only a URL present as a complete token in the non-directive source."""
    url, warnings = clean_url(value)
    if url_directive:
        warnings.append(warning(ActivityField.REGISTRATION_URL, WarningCode.CONTRADICTORY_VALUES))
    if url is None:
        return None, warnings
    original = clean_text(value)
    assert original is not None
    token = re.escape(original)
    if original != url:
        token = rf"(?:https?://)?{token}"
    evidence = re.compile(rf"(?<![\w./@-]){token}(?=$|[\s<>\"'\])]|[.,;!](?=$|\s))")
    match = evidence.search(source_text)
    if match:
        return clean_url(match[0])[0], warnings
    if not url_directive:
        warnings.append(warning(ActivityField.REGISTRATION_URL, WarningCode.EXCERPT_NOT_FOUND))
    return None, warnings


def check_points(
    points_min: float | None, points_max: float | None
) -> tuple[float | None, float | None, list[FieldWarning]]:
    """Explicit ĐRL points: negative, non-finite or min > max -> both None + `points_invalid`.

    >>> check_points(5, 5)[:2], check_points(None, 5)[:2], check_points(-1, 5)[:2]
    ((5, 5), (None, 5), (None, None))
    """
    values = [p for p in (points_min, points_max) if p is not None]
    invalid = any(not math.isfinite(p) or p < 0 for p in values)
    if (
        not invalid
        and points_min is not None
        and points_max is not None
        and points_min > points_max
    ):
        invalid = True
    if invalid:
        return None, None, [warning(ActivityField.EXPLICIT_DRL, WarningCode.POINTS_INVALID)]
    return points_min, points_max, []


def verify_field_evidence(
    evidence: dict[ActivityField, str | None], source_text: str
) -> tuple[dict[ActivityField, str], list[FieldWarning]]:
    """Keep excerpts found in the source; each one not found -> `excerpt_not_found` on its field."""
    kept: dict[ActivityField, str] = {}
    warnings: list[FieldWarning] = []
    for field_name, excerpt in evidence.items():
        text = clean_text(excerpt)
        if text is None:
            continue
        if excerpt_in_source(text, source_text):
            kept[field_name] = text
        else:
            warnings.append(warning(field_name, WarningCode.EXCERPT_NOT_FOUND))
    return kept, warnings
