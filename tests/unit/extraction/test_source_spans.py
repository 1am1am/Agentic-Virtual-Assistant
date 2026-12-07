"""Source-backed date and time candidates for the M2 Jev index."""

import pytest

from app.modules.extraction.source_spans import clock_spans, date_spans


@pytest.mark.parametrize(
    ("source", "literal", "expected"),
    [
        ("Thời gian 19/12 tại hội trường", "19/12", "XXXX-12-19"),
        ("Khởi hành 19 tháng 12 năm 2026", "19 tháng 12 năm 2026", "2026-12-19"),
        ("Open on December 19, 2026.", "December 19, 2026", "2026-12-19"),
        ("Cập nhật 2026-12-19.", "2026-12-19", "2026-12-19"),
    ],
)
def test_dates_keep_source_offsets_and_written_year(
    source: str, literal: str, expected: str
) -> None:
    offset = 20
    (span,) = date_spans(source, offset)
    assert span.value == expected
    assert source[span.start - offset : span.end - offset] == literal


def test_dates_skip_url_article_reference_and_invalid_date() -> None:
    source = (
        "1.2.3. Theo mục 3.4 xem https://example.org/2026-12-01. "
        "Ngày 31/02/2026 không hợp lệ. Lịch tổ chức ngày 19/12/2026."
    )
    assert [span.value for span in date_spans(source, 0)] == ["2026-12-19"]


def test_clock_spans_handle_periods_and_skip_url_numbers() -> None:
    source = "https://example.org/08:00, 9g05 sáng, 5 pm, 7h30 tối và 24:00."
    spans = clock_spans(source, 0)
    assert [span.value for span in spans] == ["09:05", "17:00", "19:30"]
    assert source[spans[0].start : spans[0].end] == "9g05 sáng"
