"""Jinja filters: vn_datetime, vn_date, points, campus_label, tag_label, category_name, field_label.

Owner: M1 | Layer: edge | Status: minimal (filled in while building M8 so its pages render;
M1 may restyle the output, keep the filter names)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import yaml
from jinja2 import Environment

from app.core.timeutil import to_local

_VOCAB_DIR = Path(__file__).resolve().parents[2] / "data" / "vocab"
_WEEKDAYS_VI = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")


@lru_cache
def _vocab(name: str) -> dict[str, object]:
    path = _VOCAB_DIR / f"{name}.yaml"
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def weekday_label(weekday: int | None) -> str:
    """[pure] 0..6 → "Thứ Hai".."Chủ Nhật"; None → "".

    >>> weekday_label(5)
    'Thứ Bảy'
    """
    if weekday is None or not 0 <= weekday <= 6:
        return ""
    return _WEEKDAYS_VI[weekday]


def vn_datetime(value: datetime | None, has_time: bool = True) -> str:
    """[pure] "Thứ Bảy, 21/11/2026 · 07:30" (giờ Việt Nam); has_time=False → chỉ ngày."""
    if value is None:
        return "Chưa rõ"
    local = to_local(value)
    text = f"{_WEEKDAYS_VI[local.weekday()]}, {local:%d/%m/%Y}"
    return f"{text} · {local:%H:%M}" if has_time else text


def vn_date(value: date | datetime | None) -> str:
    """[pure] "21/11/2026"."""
    if value is None:
        return "Chưa rõ"
    if isinstance(value, datetime):
        value = to_local(value).date()
    return f"{value:%d/%m/%Y}"


def vn_time(value: datetime | None) -> str:
    """[pure] "07:30" theo giờ Việt Nam."""
    return "" if value is None else f"{to_local(value):%H:%M}"


def points(value: float | None) -> str:
    """[pure] 3.0 → "3"; 2.5 → "2,5"; None → "?"."""
    if value is None:
        return "?"
    return f"{value:g}".replace(".", ",")


def tag_label(code: str | None) -> str:
    """[pure] Nhãn tiếng Việt của ActivityTag (data/vocab/activity_tags.yaml)."""
    return str(_vocab("activity_tags").get(str(code), code or ""))


def _named(vocab: str, code: str | None) -> str:
    entry = _vocab(vocab).get(str(code))
    if isinstance(entry, dict):
        return str(entry.get("name", code))
    return code or ""


def campus_label(code: str | None) -> str:
    """[pure] Tên cơ sở (data/vocab/campuses.yaml)."""
    return _named("campuses", code)


def faculty_label(code: str | None) -> str:
    """[pure] Tên khoa (data/vocab/faculties.yaml)."""
    return _named("faculties", code)


def field_label(field: str | None) -> str:
    """[pure] Nhãn tiếng Việt của ActivityField (data/vocab/activity_fields.yaml)."""
    return str(_vocab("activity_fields").get(str(field), field or ""))


def category_name(code: str | None) -> str:
    """[pure] Tên tiêu chí ĐRL. TODO: Future update - M4 regulation: read RegulationDTO.categories."""
    return code or ""


def register_filters(env: Environment) -> None:
    """[pure-config] Gắn toàn bộ filter vào một Jinja Environment.

    Đầu vào: env của Jinja2Templates.
    Đầu ra: None.
    Cam kết: tên filter đúng như Frontend doc §10.
    Lỗi: không có.
    Tác dụng: sửa env.filters tại chỗ.
    """
    env.filters.update(
        vn_datetime=vn_datetime,
        vn_date=vn_date,
        vn_time=vn_time,
        points=points,
        tag_label=tag_label,
        campus_label=campus_label,
        faculty_label=faculty_label,
        field_label=field_label,
        category_name=category_name,
        weekday_label=weekday_label,
    )
