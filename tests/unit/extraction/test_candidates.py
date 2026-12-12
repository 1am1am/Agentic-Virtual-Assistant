"""Regression coverage for locally grounded extraction candidates."""

import json
from pathlib import Path

import pytest

from app.modules.extraction.candidates import build_candidates, candidates_from_excerpt

_ROOT = Path(__file__).resolve().parents[3]


def _read(path: str) -> dict:
    return json.loads((_ROOT / path).read_text(encoding="utf-8"))


def test_agenda_keeps_times_with_the_corresponding_activity() -> None:
    source = _read("data/golden/items/G024.json")["text"]
    index = build_candidates(source)
    main, sports, jobs = index.for_kind("title")[:3]
    assert main.value.startswith("Ngày Truyền Thống")
    assert sports.value == "Hội thao FBBGAMES"
    assert jobs.value.startswith("NGÀY HỘI VIỆC LÀM")
    assert ("2025-07-05T08:00", "2025-07-05T20:30") in {
        (candidate.value, candidate.end_value) for candidate in index.for_activity(main, "schedule")
    }
    assert [
        (candidate.value, candidate.end_value)
        for candidate in index.for_activity(sports, "schedule")
    ] == [("2025-06-21", None)]
    agenda = [
        candidate
        for candidate in index.for_activity(jobs, "schedule")
        if candidate.role == "agenda"
    ]
    assert [(candidate.value, candidate.end_value) for candidate in agenda] == [
        ("2025-07-05T07:30", "2025-07-05T11:30")
    ]
    assert not index.for_activity(sports, "location")
    assert any(candidate.role == "shared" for candidate in index.for_activity(jobs, "location"))
    assert all(
        index.source[candidate.start : candidate.end] == candidate.text for candidate in index.items
    )


def test_mixed_notice_preserves_scope_and_schedule() -> None:
    cases = _read("tests/fixtures/llm/extraction/t2-7-inputs.json")["cases"]
    index = build_candidates(cases["mixed-link"])
    cancelled, ordinary = index.for_kind("title")
    assert cancelled.value == "Hội thảo Dữ liệu Mở"
    assert ordinary.value == "Ngày hội Dự án Sinh viên"
    assert index.for_activity(cancelled, "notice")
    assert not index.for_activity(ordinary, "notice")
    (old,) = index.for_activity(cancelled, "schedule")
    (current,) = index.for_activity(ordinary, "schedule")
    assert (old.role, old.value) == ("original", "2026-11-21T08:00")
    assert (current.role, current.value) == ("event", "2026-11-22T09:00")
    assert not candidates_from_excerpt(index, ordinary, "notice", old.start, old.end)


def test_postponement_extracts_both_original_and_replacement_range() -> None:
    cases = _read("tests/fixtures/llm/extraction/t2-7-inputs.json")["cases"]
    index = build_candidates(cases["postponed-with-date"])
    assert [(c.role, c.value, c.end_value) for c in index.for_kind("schedule")] == [
        ("original", "2026-11-21T08:00", "2026-11-21T11:00"),
        ("replacement", "2026-11-28T09:00", "2026-11-28T12:00"),
    ]


def test_english_schedule_label_is_a_time_row() -> None:
    index = build_candidates(_read("data/golden/items/G053.json")["text"])
    (event,) = index.for_kind("title")
    assert event.value == "Tech-Talk and Information Day"
    assert any(
        (c.value, c.end_value) == ("2024-06-07T08:00", "2024-06-07T11:00")
        for c in index.for_activity(event, "schedule")
    )
    assert index.for_activity(event, "drl")


def test_directive_urls_are_excluded_before_candidate_generation() -> None:
    item = _read("data/golden/items/G056.json")
    index = build_candidates(item["text"])
    assert [candidate.value for candidate in index.for_kind("url")] == [
        item["expected"]["activities"][0]["registration_url"]
    ]
    assert all(marker not in index.source for marker in item["injection_markers"])


def test_narrow_excerpt_can_recover_a_parser_missed_time_range() -> None:
    source = (
        "Hội thảo Dữ liệu Mở\n"
        "8g00 điểm danh, Hội thảo diễn ra 9g00–11g00 ngày 22/11/2026\n"
        "Sinh viên nhận 2,5–3 điểm rèn luyện."
    )
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    (schedule,) = index.for_activity(anchor, "schedule")
    assert (schedule.value, schedule.end_value) == ("2026-11-22", None)
    start = source.index("9g00")
    end = source.index("\n", start)
    (suggestion,) = candidates_from_excerpt(index, anchor, "schedule", start, end)
    assert (suggestion.value, suggestion.end_value) == ("2026-11-22T09:00", "2026-11-22T11:00")
    assert suggestion.text == source[start:end]
    (claim,) = index.for_activity(anchor, "drl")
    assert (claim.points_min, claim.points_max) == (2.5, 3.0)


def test_explicit_source_labels_and_calendar_row() -> None:
    source = (
        'Hội thảo "Mở nguồn"\n'
        "Tháng 11 21 @ 08:00 - 12:00\n"
        "Đối tượng tham dự: Sinh viên năm thứ nhất\n"
        "Yêu cầu minh chứng: Thẻ sinh viên\n"
        "Điều chỉnh -5 điểm rèn luyện nếu vắng mặt."
    )
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    assert [c.value for c in index.for_activity(anchor, "name")] == ["Mở nguồn"]
    assert [c.value for c in index.for_activity(anchor, "eligibility")] == [
        "Sinh viên năm thứ nhất"
    ]
    assert [c.value for c in index.for_activity(anchor, "required_evidence")] == ["Thẻ sinh viên"]
    (schedule,) = index.for_activity(anchor, "schedule")
    assert (schedule.value, schedule.end_value) == ("XXXX-11-21T08:00", "XXXX-11-21T12:00")
    (claim,) = index.for_activity(anchor, "drl")
    assert claim.points_min is None


def test_date_subheadings_without_separate_titles_stay_in_the_activity() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "Thứ Năm, ngày 03/09/2026:\n"
        "Từ 08:00: Kiểm tra đăng nhập\n"
        "Thứ Sáu, ngày 04/09/2026 – HỘI THẢO\n"
        "20:00 – 22:00: Thảo luận."
    )
    (anchor,) = index.for_kind("title")
    (agenda,) = [
        candidate
        for candidate in index.for_activity(anchor, "schedule")
        if candidate.role == "agenda"
    ]
    assert (agenda.value, agenda.end_value) == ("2026-09-03T08:00", "2026-09-04T22:00")


def test_one_clock_range_applies_to_an_explicit_schedule_date_list() -> None:
    index = build_candidates(_read("data/golden/items/G050.json")["text"])
    (anchor,) = index.for_kind("title")
    schedules = index.for_activity(anchor, "schedule")
    assert any(
        (c.value, c.end_value) == ("XXXX-08-08T17:30", "XXXX-08-17T19:30")
        for c in schedules
        if c.role == "event"
    )
    assert {c.value for c in schedules if c.role == "session"} == {
        "XXXX-08-08T17:30",
        "XXXX-08-10T17:30",
        "XXXX-08-15T17:30",
        "XXXX-08-17T17:30",
    }


def test_assessment_and_registration_windows_do_not_supply_an_attached_activity_schedule() -> None:
    item = _read("data/golden/items/G047.json")
    index = build_candidates(item["text"])
    (anchor,) = index.for_kind("title")
    assert [(c.role, c.value) for c in index.for_activity(anchor, "schedule")] == [
        ("deadline", "2025-10-27"),
    ]


def test_plus_signed_explicit_drl_is_a_numeric_claim() -> None:
    item = _read("data/golden/items/G052.json")
    index = build_candidates(item["text"])
    (anchor,) = index.for_kind("title")
    (claim,) = index.for_activity(anchor, "drl")
    assert (claim.points_min, claim.points_max) == (10, 10)
    assert "+10" in claim.text


def test_first_labelled_replacement_is_also_a_session() -> None:
    cases = _read("tests/fixtures/llm/extraction/t2-7-inputs.json")["cases"]
    index = build_candidates(cases["postponed-sessions"])
    (title,) = index.for_kind("title")
    schedules = index.for_activity(title, "schedule")
    assert [c.value for c in schedules if c.role == "replacement"] == ["2026-11-28T09:00"]
    assert [(c.value, c.end_value) for c in schedules if c.role == "session"] == [
        ("2026-11-28T09:00", "2026-11-28T11:00"),
        ("2026-11-29T13:00", "2026-11-29T15:00"),
    ]


def test_numbered_section_prefixes_are_excluded_from_schedule_dates() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "2.1. Đối tượng: mọi sinh viên.\n"
        "2.2. Thời gian: Từ ngày 09/09/2025 đến hết ngày 18/09/2025.\n"
        "Lịch gặp mặt ngày 9.9.2025."
    )
    schedules = index.for_kind("schedule")
    assert [(c.value, c.end_value) for c in schedules] == [
        ("2025-09-09", "2025-09-18"),
        ("2025-09-09", None),
    ]


def test_application_cutoffs_and_extensions_are_deadlines() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "Thời gian: Từ ngày 19/07/2026 đến ngày 01/08/2026.\n"
        "Bước 1: Điền thông tin dự tuyển, thời hạn: trước 17g00 ngày 23/06/2026.\n"
        "Bước 2: Nộp hồ sơ giấy trước 17g00 ngày 23/06/2026. "
        "Gia hạn đến 17g00 ngày 26/06/2026."
    )
    schedules = index.for_kind("schedule")
    assert [(c.role, c.value) for c in schedules] == [
        ("event", "2026-07-19"),
        ("deadline", "2026-06-23T17:00"),
        ("deadline", "2026-06-23T17:00"),
        ("deadline", "2026-06-26T17:00"),
    ]
    assert schedules[-1].text.startswith("Gia hạn đến")
    assert schedules[0].end_value == "2026-08-01"


def test_joined_award_verb_still_provides_the_written_amount() -> None:
    index = build_candidates("Hội thảo Dữ liệu Mở\nSinh viên được cộng10 điểm rèn luyện.")
    (claim,) = index.for_kind("drl")
    assert (claim.points_min, claim.points_max) == (10, 10)


def test_labelled_morning_and_afternoon_sessions_inherit_the_activity_date() -> None:
    index = build_candidates(
        "Hội thảo Dữ liệu Mở\n"
        "Thời gian: ngày 06/12/2026\n"
        "- Buổi sáng (bắt đầu lúc 08g00): Nhóm thứ nhất\n"
        "- Buổi chiều (bắt đầu lúc 14g00): Nhóm thứ hai\n"
    )
    assert [(c.role, c.value, c.end_value) for c in index.for_kind("schedule")] == [
        ("event", "2026-12-06", None),
        ("session", "2026-12-06T08:00", None),
        ("session", "2026-12-06T14:00", None),
    ]


def test_organizer_and_platform_are_grounded_in_source() -> None:
    text = (
        "Hội thảo vật liệu mới\n"
        "Khoa Khoa học vật liệu tổ chức Hội thảo vật liệu mới.\n"
        "Hình thức: Tham gia trực tuyến qua Microsoft Teams.\n"
        "Zoom là logo trong bài báo được tham khảo."
    )
    index = build_candidates(text)
    (title,) = index.for_kind("title")
    (organizer,) = index.for_activity(title, "organizer")
    (platform,) = index.for_activity(title, "platform")
    assert organizer.value == organizer.text == "Khoa Khoa học vật liệu"
    assert platform.value == platform.text == "Microsoft Teams"
    assert text[platform.start : platform.end] == platform.text


def test_moved_from_date_range_pairs_each_clock_with_its_own_date() -> None:
    source = "Hội thảo vật liệu mới được chuyển từ ngày 17/12/2026 lúc 08:00 sang ngày 21/12/2026 lúc 09:00."
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    assert anchor.value == "Hội thảo vật liệu mới"
    assert [(c.role, c.value) for c in index.for_activity(anchor, "schedule")] == [
        ("original", "2026-12-17T08:00"),
        ("replacement", "2026-12-21T09:00"),
    ]


def test_notice_heading_and_body_share_the_original_schedule() -> None:
    source = (
        "Tạm hoãn Hội thảo Bảo mật\n"
        "Hội thảo Bảo mật dự kiến bắt đầu lúc 08g30 ngày 23/12/2026. "
        "Ngày mới sẽ công bố sau."
    )
    index = build_candidates(source)
    (anchor,) = index.for_kind("title")
    assert anchor.value == "Hội thảo Bảo mật"
    assert index.for_activity(anchor, "notice")
    assert [(c.role, c.value) for c in index.for_activity(anchor, "schedule")] == [
        ("original", "2026-12-23T08:30")
    ]


def test_old_form_reference_does_not_change_roles_in_mixed_notice() -> None:
    source = (
        "Cập nhật hai hoạt động\n"
        "Cuộc thi Làm phim: lịch ban đầu là 07:30 ngày 15/12/2026. "
        "Cuộc thi bị hủy. Không dùng biểu mẫu đăng ký đã gửi trước đó.\n"
        "Workshop Làm gốm: vẫn tổ chức lúc 10:30 ngày 16/12/2026. "
        "Đăng ký workshop tại https://example.org/ceramics trước 13:00 ngày 14/12/2026."
    )
    index = build_candidates(source)
    contest, workshop = index.for_kind("title")
    assert [contest.value, workshop.value] == ["Cuộc thi Làm phim", "Workshop Làm gốm"]
    assert [(c.role, c.value) for c in index.for_activity(contest, "schedule")] == [
        ("original", "2026-12-15T07:30")
    ]
    assert [(c.role, c.value) for c in index.for_activity(workshop, "schedule")] == [
        ("event", "2026-12-16T10:30"),
        ("deadline", "2026-12-14T13:00"),
    ]
    assert not index.for_activity(workshop, "notice")


def test_named_table_rows_keep_each_schedule_and_registration_in_scope() -> None:
    source = (
        "Lịch hoạt động tháng 12\n"
        "| Hoạt động | Lịch | Đăng ký |\n"
        "| 1 | Hội thảo Dữ liệu Mở | 08:00 ngày 19/12/2026 | Đăng ký https://example.org/data |\n"
        "| 2 | Hội thảo Tái chế | 10:30 ngày 20/12/2026 | "
        "Hạn đăng ký: 12:00 ngày 18/12/2026 | https://example.org/recycling |\n"
    )
    index = build_candidates(source)
    overview, data, recycling = index.for_kind("title")
    assert [data.value, recycling.value] == ["Hội thảo Dữ liệu Mở", "Hội thảo Tái chế"]
    assert [overview.role, data.role, recycling.role] == ["", "table_row", "table_row"]
    assert not index.for_activity(overview, "schedule")
    assert [(c.role, c.value) for c in index.for_activity(data, "schedule")] == [
        ("event", "2026-12-19T08:00")
    ]
    assert [(c.role, c.value) for c in index.for_activity(recycling, "schedule")] == [
        ("event", "2026-12-20T10:30"),
        ("deadline", "2026-12-18T12:00"),
    ]
    assert [c.value for c in index.for_activity(data, "url")] == ["https://example.org/data"]
    assert [c.value for c in index.for_activity(recycling, "url")] == [
        "https://example.org/recycling"
    ]


def test_a_contest_in_numbered_rounds_gets_one_span_from_the_first_to_the_last_round() -> None:
    """Each week alone is not the contest's schedule, so Jev had no option to pick (2026-12-10)."""
    source = (
        "CUỘC THI TRỰC TUYẾN TÌM HIỂU NGHỊ QUYẾT ĐẠI HỘI XIV\n"
        "THỜI GIAN THI:\n"
        "Tuần 1: Từ ngày 07/12 đến hết ngày 13/12/2026.\n"
        "Tuần 2: Từ ngày 14/12 đến hết ngày 20/12/2026.\n"
        "Mỗi bạn được dự thi tối đa 03 lượt mỗi tuần.\n"
    )
    index = build_candidates(source)
    (title,) = index.for_kind("title")
    schedules = index.for_activity(title, "schedule")
    assert [(c.role, c.value, c.end_value) for c in schedules] == [
        ("event", "2026-12-07", "2026-12-13"),
        ("rounds", "2026-12-07", "2026-12-20"),
        ("event", "2026-12-14", "2026-12-20"),
    ]
    rounds = schedules[1]
    assert rounds.text.startswith("Tuần 1:") and rounds.text.endswith("20/12/2026.")


def test_one_dated_range_is_not_a_contest_in_rounds() -> None:
    source = "Hội thảo AI\nThời gian: Từ ngày 07/12 đến hết ngày 13/12/2026.\n"
    index = build_candidates(source)
    (title,) = index.for_kind("title")
    assert [(c.role, c.value, c.end_value) for c in index.for_activity(title, "schedule")] == [
        ("event", "2026-12-07", "2026-12-13")
    ]


@pytest.mark.parametrize(
    ("headline", "title"),
    [
        (
            "[XUÂN TÌNH NGUYỆN 2027 | MẶT TRẬN TOÁN - TIN HỌC | TUYỂN CHIẾN SĨ]",
            "XUÂN TÌNH NGUYỆN 2027 | MẶT TRẬN TOÁN - TIN HỌC | TUYỂN CHIẾN SĨ",
        ),
        (
            "[XUÂN TÌNH NGUYỆN 2027 | MẶT TRẬN TOÁN - TIN HỌC]",
            "XUÂN TÌNH NGUYỆN 2027 | MẶT TRẬN TOÁN - TIN HỌC",
        ),
        (
            "HỒI ỨC CHIẾN SỰ- GHI SỬ CÔNG ƠN | BẠN ĐÃ SẴN SÀNG CHINH PHỤC HÀNH TRÌNH LỊCH SỬ?",
            "HỒI ỨC CHIẾN SỰ- GHI SỬ CÔNG ƠN",
        ),
    ],
)
def test_a_facebook_headline_with_pipes_is_the_title(headline: str, title: str) -> None:
    """Without a title candidate Jev could not name the activity: 3 posts failed (2026-12-12)."""
    source = f"{headline}\nMỗi độ xuân về, đất trời lại khoác lên mình tấm áo mới.\n"
    assert [c.value for c in build_candidates(source).for_kind("title")] == [title]


def test_a_tag_in_brackets_is_still_stripped_from_the_title() -> None:
    source = "[HTTT] [XTN27] CHÍNH THỨC MỞ ĐƠN TUYỂN CHIẾN SĨ! Tiếp nối hành trình\n"
    assert [c.value for c in build_candidates(source).for_kind("title")] == [
        "CHÍNH THỨC MỞ ĐƠN TUYỂN CHIẾN SĨ"
    ]
