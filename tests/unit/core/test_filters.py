"""app.web.filters: dates in Asia/Ho_Chi_Minh, points, vocabulary labels, None safety. No database needed.

Owner: M1 | Layer: test | Task: T1.7 chunk A
Reads the real files in data/vocab (labels must exist for every enum value); the broken-file test
points the filters at a temporary folder and always clears the cache again.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from jinja2 import Environment
from markupsafe import Markup

from app.contracts.enums import ActivityField, ActivityTag
from app.core import timeutil
from app.web import filters
from app.web.filters import (
    FILTERS,
    campus_label,
    category_name,
    field_label,
    points,
    register_filters,
    tag_label,
    vn_date,
    vn_datetime,
    vn_input_datetime,
    vn_time,
    weekday_label,
)


@pytest.fixture(autouse=True)
def _fresh_vocab_cache() -> Iterator[None]:
    filters.reload_vocab()
    yield
    filters.reload_vocab()


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# --------------------------------------------------------------------------- vn_datetime


def test_timed_range_on_one_day_matches_the_frontend_doc_example() -> None:
    # 21/11/2026 is a Saturday; 00:30 UTC = 07:30 local, 04:00 UTC = 11:00 local
    result = vn_datetime(utc(2026, 11, 21, 0, 30), utc(2026, 11, 21, 4, 0))
    assert result == "Thứ Bảy, 21/11/2026 · 07:30–11:00"


def test_start_only_has_no_range() -> None:
    assert vn_datetime(utc(2026, 11, 21, 0, 30)) == "Thứ Bảy, 21/11/2026 · 07:30"


def test_utc_evening_is_the_next_local_day() -> None:
    # 17:00 UTC on 18/11 is 00:00 on Thursday 19/11 in Ho Chi Minh City
    assert vn_datetime(utc(2026, 11, 18, 17, 0)) == "Thứ Năm, 19/11/2026 · 00:00"


def test_end_on_another_local_day_is_written_in_full() -> None:
    result = vn_datetime(utc(2026, 11, 21, 2, 0), utc(2026, 11, 22, 3, 0))
    assert result == "Thứ Bảy, 21/11/2026 · 09:00 – Chủ Nhật, 22/11/2026 · 10:00"


def test_same_local_day_is_decided_after_conversion_not_in_utc() -> None:
    # both are 21/11 local (22:00 and 23:30) although the UTC dates differ from the local ones
    result = vn_datetime(utc(2026, 11, 21, 15, 0), utc(2026, 11, 21, 16, 30))
    assert result == "Thứ Bảy, 21/11/2026 · 22:00–23:30"


def test_date_only_shows_no_time() -> None:
    # a date-only start is stored as 00:00 local (IO-33) = 17:00 UTC of the day before
    assert vn_datetime(utc(2026, 11, 20, 17, 0), has_time=False) == "Thứ Bảy, 21/11/2026"


def test_date_only_end_on_the_same_day_is_not_repeated() -> None:
    # date-only end is stored as 23:59 local (IO-33)
    result = vn_datetime(utc(2026, 11, 20, 17, 0), utc(2026, 11, 21, 16, 59), has_time=False)
    assert result == "Thứ Bảy, 21/11/2026"


def test_date_only_range_over_several_days() -> None:
    result = vn_datetime(utc(2026, 11, 20, 17, 0), utc(2026, 11, 22, 16, 59), has_time=False)
    assert result == "Thứ Bảy, 21/11/2026 – Chủ Nhật, 22/11/2026"


def test_year_inferred_suffix_with_and_without_time() -> None:
    assert vn_datetime(utc(2026, 11, 21, 0, 30), year_inferred=True).endswith(
        "07:30 (năm suy đoán)"
    )
    assert (
        vn_datetime(utc(2026, 11, 20, 17, 0), has_time=False, year_inferred=True)
        == "Thứ Bảy, 21/11/2026 (năm suy đoán)"
    )


def test_none_gives_an_empty_string() -> None:
    assert vn_datetime(None) == ""
    assert vn_datetime(None, utc(2026, 11, 21, 4, 0)) == ""
    assert vn_datetime(None, has_time=False, year_inferred=True) == ""


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        vn_datetime(datetime(2026, 11, 21, 7, 30))


@pytest.mark.parametrize(
    ("day", "weekday"),
    [
        (16, "Thứ Hai"),
        (17, "Thứ Ba"),
        (18, "Thứ Tư"),
        (19, "Thứ Năm"),
        (20, "Thứ Sáu"),
        (21, "Thứ Bảy"),
        (22, "Chủ Nhật"),
    ],
)
def test_all_seven_weekday_names(day: int, weekday: str) -> None:
    assert vn_date(utc(2026, 11, day, 5, 0)) == f"{weekday}, {day:02d}/11/2026"


@pytest.mark.parametrize(
    ("number", "name"),
    [
        (0, "Thứ Hai"),
        (1, "Thứ Ba"),
        (2, "Thứ Tư"),
        (3, "Thứ Năm"),
        (4, "Thứ Sáu"),
        (5, "Thứ Bảy"),
        (6, "Chủ Nhật"),
    ],
)
def test_weekday_label_names_all_seven_days(number: int, name: str) -> None:
    assert weekday_label(number) == name


def test_weekday_label_matches_the_date_names() -> None:
    """Monday is 0 here and in ``date.weekday()``, so both filters give the same name (IO-35)."""
    saturday = date(2026, 11, 21)
    assert vn_date(saturday).startswith(weekday_label(saturday.weekday()))


def test_weekday_label_is_none_safe_and_never_crashes() -> None:
    assert weekday_label(None) == ""
    assert weekday_label(7) == "7"
    assert weekday_label(-1) == "-1"
    assert weekday_label(True) == "True"  # a bool is not a weekday number
    assert weekday_label("x") == "x"


def test_vn_time_converts_utc_to_local_clock_time() -> None:
    assert vn_time(utc(2026, 11, 21, 0, 30)) == "07:30"
    assert vn_time(utc(2026, 11, 21, 4, 0)) == "11:00"
    assert vn_time(utc(2026, 11, 21, 17, 5)) == "00:05"  # past local midnight


def test_vn_time_continues_a_vn_datetime_range() -> None:
    """The M8 busy preview prints ``vn_datetime(start)`` then ``vn_time(end)``."""
    start, end = utc(2026, 11, 21, 0, 30), utc(2026, 11, 21, 4, 0)
    assert f"{vn_datetime(start)}–{vn_time(end)}" == "Thứ Bảy, 21/11/2026 · 07:30–11:00"


def test_vn_time_none_and_naive() -> None:
    assert vn_time(None) == ""
    with pytest.raises(ValueError, match="timezone-aware"):
        vn_time(datetime(2026, 11, 21, 7, 30))


# --------------------------------------------------------------------------- vn_input_datetime


def test_input_datetime_with_time_is_local_wall_clock() -> None:
    assert vn_input_datetime(utc(2026, 12, 12, 1, 0)) == "2026-12-12T08:00"
    assert vn_input_datetime(utc(2026, 12, 12, 1, 0), has_time=True) == "2026-12-12T08:00"


def test_input_datetime_drops_seconds() -> None:
    assert vn_input_datetime(utc(2026, 12, 12, 1, 0, 59)) == "2026-12-12T08:00"


def test_input_datetime_date_only_uses_the_local_day() -> None:
    assert vn_input_datetime(utc(2026, 12, 11, 17, 0), has_time=False) == "2026-12-12"
    assert vn_input_datetime(utc(2026, 12, 12, 1, 0), has_time=False) == "2026-12-12"


def test_input_datetime_day_boundary_moves_to_the_next_local_day() -> None:
    # 16:59 UTC is still 23:59 on the 11th; 17:00 UTC is 00:00 on the 12th
    assert vn_input_datetime(utc(2026, 12, 11, 16, 59)) == "2026-12-11T23:59"
    assert vn_input_datetime(utc(2026, 12, 11, 17, 0)) == "2026-12-12T00:00"
    assert vn_input_datetime(utc(2026, 12, 11, 16, 59), has_time=False) == "2026-12-11"
    assert vn_input_datetime(utc(2026, 12, 11, 17, 0), has_time=False) == "2026-12-12"


def test_input_datetime_accepts_any_aware_offset() -> None:
    plus7 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone(timedelta(hours=7)))
    minus5 = datetime(2026, 12, 11, 20, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert vn_input_datetime(plus7) == "2026-12-12T08:00"
    assert vn_input_datetime(minus5) == "2026-12-12T08:00"


def test_input_datetime_none_gives_an_empty_string() -> None:
    assert vn_input_datetime(None) == ""
    assert vn_input_datetime(None, has_time=False) == ""


def test_input_datetime_naive_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        vn_input_datetime(datetime(2026, 12, 12, 8, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        vn_input_datetime(datetime(2026, 12, 12, 8, 0), has_time=False)


def test_input_datetime_works_in_a_template_with_a_keyword_argument() -> None:
    env = Environment(autoescape=True)
    register_filters(env)
    template = env.from_string("{{ s | vn_input_datetime(has_time=t) }}")
    assert template.render(s=utc(2026, 12, 12, 1, 0), t=True) == "2026-12-12T08:00"
    assert template.render(s=utc(2026, 12, 11, 17, 0), t=False) == "2026-12-12"
    assert template.render(s=None, t=True) == ""


def test_filters_do_not_read_the_clock() -> None:
    value = utc(2026, 11, 21, 0, 30)
    with timeutil.frozen_clock(utc(2020, 1, 1)):
        early = (vn_datetime(value), vn_date(value), vn_input_datetime(value), points(3))
    with timeutil.frozen_clock(utc(2030, 6, 1)):
        late = (vn_datetime(value), vn_date(value), vn_input_datetime(value), points(3))
    assert early == late


# --------------------------------------------------------------------------- vn_date


def test_vn_date_converts_an_aware_datetime_to_local_time() -> None:
    assert vn_date(utc(2026, 11, 20, 17, 0)) == "Thứ Bảy, 21/11/2026"


def test_vn_date_keeps_a_plain_date_unchanged() -> None:
    assert vn_date(date(2026, 11, 21)) == "Thứ Bảy, 21/11/2026"


def test_vn_date_year_inferred_and_none() -> None:
    assert vn_date(date(2026, 11, 21), year_inferred=True) == "Thứ Bảy, 21/11/2026 (năm suy đoán)"
    assert vn_date(None) == ""
    assert vn_date(None, year_inferred=True) == ""


# --------------------------------------------------------------------------- points


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (7.5, "7,5"),
        (10, "10"),
        (10.0, "10"),
        (100, "100"),
        (2.25, "2,25"),
        (2.255, "2,26"),
        (0, "0"),
        (0.0, "0"),
        (-0.001, "0"),
        (-1.5, "-1,5"),
        (Decimal("3.50"), "3,5"),
        (Decimal("0.10"), "0,1"),
        (1e-9, "0"),
    ],
)
def test_points_format(value: float | Decimal, expected: str) -> None:
    assert points(value) == expected


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), "abc"])
def test_points_unknown_is_chua_ro_never_zero(value: object) -> None:
    assert points(value) == "Chưa rõ"  # type: ignore[arg-type]


# --------------------------------------------------------------------------- vocabulary labels


def test_labels_come_from_the_data_files() -> None:
    assert campus_label("nvc") == "Cơ sở Nguyễn Văn Cừ"
    assert tag_label("volunteer") == "Tình nguyện"
    assert field_label("start") == "Thời gian bắt đầu"


def test_enum_members_are_accepted_like_their_values() -> None:
    assert tag_label(ActivityTag.BLOOD_DONATION) == tag_label("blood_donation") == "Hiến máu"
    assert field_label(ActivityField.EXPLICIT_DRL) == "Điểm rèn luyện"


def test_every_activity_field_and_tag_has_a_label() -> None:
    for field in ActivityField:
        assert field_label(field) not in ("", field.value), field
    for tag in ActivityTag:
        assert tag_label(tag) not in ("", tag.value), tag


@pytest.mark.parametrize("code", ["nvc", "linh_trung", "online", "other"])
def test_every_campus_code_has_a_name(code: str) -> None:
    assert campus_label(code) not in ("", code)


@pytest.mark.parametrize("label", [campus_label, tag_label, field_label])
def test_none_and_empty_give_an_empty_string(label) -> None:  # noqa: ANN001
    assert label(None) == ""
    assert label("") == ""


@pytest.mark.parametrize("label", [campus_label, tag_label, field_label])
def test_unknown_code_is_returned_as_it_is(label) -> None:  # noqa: ANN001
    assert label("no_such_code") == "no_such_code"


def test_category_name_uses_the_mapping_of_the_caller() -> None:
    names = {"c1": "Ý thức học tập"}
    assert category_name("c1", names) == "Ý thức học tập"
    assert category_name("c9", names) == "c9"
    assert category_name("c1") == "c1"
    assert category_name(None, names) == ""
    assert category_name("", names) == ""


def test_missing_or_broken_vocabulary_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "activity_tags.yaml").write_text("volunteer: [unclosed", encoding="utf-8")
    (tmp_path / "campuses.yaml").write_text("- just\n- a list\n", encoding="utf-8")
    monkeypatch.setattr(filters, "VOCAB_DIR", tmp_path)
    filters.reload_vocab()
    assert tag_label("volunteer") == "volunteer"  # broken YAML
    assert campus_label("nvc") == "nvc"  # wrong shape
    assert field_label("title") == "title"  # file missing


# --------------------------------------------------------------------------- escaping and registration


def test_filter_output_is_plain_text_that_autoescape_still_escapes() -> None:
    hostile = "<script>alert(1)</script>"
    result = tag_label(hostile)
    assert result == hostile
    assert not isinstance(result, Markup)
    env = Environment(autoescape=True)
    register_filters(env)
    html = env.from_string("{{ code | tag_label }}").render(code=hostile)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_register_filters_adds_all_ten_names() -> None:
    env = Environment(autoescape=True)
    register_filters(env)
    expected = {
        "vn_datetime",
        "vn_date",
        "points",
        "campus_label",
        "tag_label",
        "category_name",
        "field_label",
        "weekday_label",
        "vn_time",
        "vn_input_datetime",
    }
    assert set(FILTERS) == expected
    assert expected <= set(env.filters)


def test_filters_work_inside_a_template_with_none_values() -> None:
    env = Environment(autoescape=True)
    register_filters(env)
    template = env.from_string(
        "[{{ a | vn_datetime }}][{{ a | vn_date }}][{{ p | points }}]"
        "[{{ c | campus_label }}][{{ t | tag_label }}][{{ f | field_label }}][{{ k | category_name }}]"
        "[{{ w | weekday_label }}][{{ a | vn_time }}][{{ a | vn_input_datetime }}]"
    )
    html = template.render(a=None, p=None, c=None, t=None, f=None, k=None, w=None)
    assert html == "[][][Chưa rõ][][][][][][][]"
