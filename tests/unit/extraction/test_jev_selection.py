"""Local selection over written candidate titles."""

from app.llm.typesafe import NoulAnswer
from app.modules.extraction.candidates import build_candidates
from app.modules.extraction.jev import (
    _choose_titles,
    _collect,
    _field_questions,
    _nearby_titles,
    _options,
    _policy,
    _state,
)


def test_repeated_notice_title_does_not_select_a_second_event() -> None:
    source = (
        "Hội thảo Nghiên cứu Vật liệu\n"
        "Hội thảo Nghiên cứu Vật liệu xanh lúc 08:00 ngày 19/12/2026.\n"
        "Ngày hội Kỹ năng sinh viên lúc 09:00 ngày 20/12/2026."
    )
    index = build_candidates(source)
    first, repeated, independent = index.for_kind("title")
    answers = {
        f"title_{first.id}": NoulAnswer(type="noul", noul=0.5),
        f"title_{repeated.id}": NoulAnswer(type="noul", noul=0.8),
        f"title_{independent.id}": NoulAnswer(type="noul", noul=0.9),
        f"same_{repeated.id}": NoulAnswer(type="noul", noul=0.97),
    }
    selected, uncertain = _choose_titles(
        (first, repeated, independent),
        _nearby_titles((first, repeated, independent)),
        answers,
        _policy(),
    )
    assert selected == [first, independent]
    assert not uncertain


def test_state_masks_contact_from_selected_text() -> None:
    source = "Hội thảo Python organizer@example.test\nThời gian 09:00 ngày 20/12/2026."
    candidates = build_candidates(source).for_kind("title")
    state = _state("<announcement>Hội thảo</announcement>", candidates)
    assert candidates
    assert "organizer@example.test" not in state["candidates"][candidates[0].id]["text"]


def test_question_options_do_not_include_the_sibling_row_schedule() -> None:
    source = (
        "Cập nhật hai hoạt động\n"
        "Hội thảo Vật liệu dự kiến lúc 08:00 ngày 19/12/2026 đã bị hủy.\n"
        "Ngày hội Kỹ năng vẫn tổ chức lúc 09:00 ngày 20/12/2026."
    )
    index = build_candidates(source)
    first, second = index.for_kind("title")
    cancelled = _options(index, first, 6)
    ordinary = _options(index, second, 6)
    assert [item.value for item in cancelled.fields["original"]] == ["2026-12-19T08:00"]
    assert not ordinary.fields["original"]
    assert [item.value for item in ordinary.fields["schedule"]] == ["2026-12-20T09:00"]

    assert all(item.scope == first.scope for item in _collect(cancelled))
    system = "Chỉ sử dụng văn bản nguồn."
    compiled = _field_questions(system, first, "original", cancelled.fields["original"])
    assert set(compiled) == {f"{first.id}_original_present"}
    assert not _field_questions(system, first, "replacement", cancelled.fields["replacement"])
