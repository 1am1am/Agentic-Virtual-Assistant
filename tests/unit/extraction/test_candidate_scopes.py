"""Literal activity scope boundaries in multi-item announcements."""

from app.modules.extraction.candidates import build_candidates


def test_named_table_titles_split_their_source_rows() -> None:
    source = (
        "Lịch hội thảo sinh viên\n"
        "| Hội thảo Dữ liệu | 09:00 ngày 21/11/2026 | Đăng ký A |\n"
        "| Hội thảo An toàn | 10:00 ngày 22/11/2026 | Đăng ký B |"
    )
    index = build_candidates(source)
    _, data, safety = index.for_kind("title")
    assert [data.value, safety.value] == ["Hội thảo Dữ liệu", "Hội thảo An toàn"]
    a, b = index.activity_span(data)
    c, d = index.activity_span(safety)
    assert "Đăng ký A" in source[a:b] and "Đăng ký B" not in source[a:b]
    assert "Đăng ký B" in source[c:d]


def test_notice_heading_and_body_share_one_title() -> None:
    source = "Thông báo hoãn Hội thảo Dữ liệu\nHội thảo Dữ liệu dự kiến lúc 09:00 ngày 21/11/2026."
    index = build_candidates(source)
    (title,) = index.for_kind("title")
    assert title.value == "Hội thảo Dữ liệu"
    assert index.activity_span(title) == (0, len(source))
