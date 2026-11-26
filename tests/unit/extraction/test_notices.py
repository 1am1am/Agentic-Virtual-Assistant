"""T2.7 normalization cases for the per-activity notice contract."""

from typing import Any

import pytest

from app.contracts.enums import ActivityField, NoticeKind, UncertaintyCode
from app.contracts.extraction import ActivityNotice, NormalizedActivity
from app.modules.extraction import service
from tests.unit.extraction.test_normalize import llm_activity, run, uncertain_pairs, utc


def activity(title: str, **overrides: Any) -> dict[str, Any]:
    """Minimal notice fields on top of the standard extraction answer."""
    raw = llm_activity(
        title=title,
        overall_start=None,
        overall_end=None,
        registration_url=None,
        registration_deadline=None,
        explicit_drl=[],
        field_evidence={"title": title, "overall_start": None, "location_text": None},
    )
    raw.update(overrides)
    return raw


def notice(
    kind: str, evidence: str | None, start: str | None = None, end: str | None = None
) -> dict[str, str | None]:
    return {"kind": kind, "original_start": start, "original_end": end, "evidence": evidence}


@pytest.mark.parametrize(
    "text",
    [
        "Hội thảo AI diễn ra ngày 21/11/2026 lúc 08:00.",
        "Hội thảo AI diễn ra ngày 21/11/2026 lúc 08:00. Bạn có thể hủy đăng ký trước ngày 19/11.",
        "Hội thảo AI diễn ra ngày 21/11/2026 lúc 08:00. Gia hạn đăng ký đến 20/11.",
    ],
)
def test_ordinary_and_registration_changes_have_no_notice(text: str) -> None:
    raw = activity("Hội thảo AI", overall_start="2026-11-21T08:00", notice=notice("none", None))
    [first, repeated] = [run(raw, source=text)[0] for _ in range(2)]
    assert first == repeated
    assert first.notice == ActivityNotice()
    assert not first.is_cancellation_notice
    assert first.start_at == utc("2026-11-21 01:00")


def test_cancellation_keeps_original_date_only_bounds() -> None:
    text = "Hội thảo AI dự kiến từ ngày 21/11 đến ngày 22/11 đã bị hủy."
    [result] = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("cancelled", text, "XXXX-11-21", "XXXX-11-22"),
        ),
        source=text,
    )
    assert result.notice.kind == NoticeKind.CANCELLED
    assert result.is_cancellation_notice
    assert result.notice.original_start_at == utc("2026-11-20 17:00")
    assert not result.notice.original_start_has_time
    assert result.notice.original_end_at == utc("2026-11-22 16:59")
    assert result.notice.evidence == text
    assert result.start_at is None and result.end_at is None and result.sessions == []
    assert result.year_inferred
    assert (ActivityField.STATUS, UncertaintyCode.YEAR_INFERRED) in uncertain_pairs(result)


def test_postponement_separates_old_bounds_and_new_session_schedule() -> None:
    text = (
        "Hội thảo AI ngày 21/11/2026 lúc 08:00–11:00 được hoãn. "
        "Lịch mới: buổi 1 ngày 28/11/2026 lúc 09:00–11:00, "
        "buổi 2 ngày 29/11/2026 lúc 13:00–15:00."
    )
    raw = activity(
        "Hội thảo AI",
        is_cancellation_notice=True,
        notice=notice("postponed", text, "2026-11-21T08:00", "2026-11-21T11:00"),
        sessions=[
            {
                "label": "buổi 1",
                "start": "2026-11-28T09:00",
                "end": "2026-11-28T11:00",
                "location_text": None,
            },
            {
                "label": "buổi 2",
                "start": "2026-11-29T13:00",
                "end": "2026-11-29T15:00",
                "location_text": None,
            },
        ],
    )
    [result] = run(raw, source=text)
    assert result.notice.kind == NoticeKind.POSTPONED
    assert result.notice.original_start_at == utc("2026-11-21 01:00")
    assert result.notice.original_start_has_time
    assert result.notice.original_end_at == utc("2026-11-21 04:00")
    assert result.start_at == utc("2026-11-28 02:00")
    assert result.end_at == utc("2026-11-29 08:00")
    assert len(result.sessions) == 2


def test_postponement_does_not_reuse_an_original_slot_as_the_new_schedule() -> None:
    text = "Hội thảo AI lúc 08:00–11:00 ngày 21/11/2026 tạm hoãn, lịch mới sẽ thông báo sau."
    raw = activity(
        "Hội thảo AI",
        is_cancellation_notice=True,
        notice=notice("postponed", text, "2026-11-21T08:00", "2026-11-21T11:00"),
        overall_start="2026-11-21",
        overall_end="2026-11-21T11:00",
        sessions=[
            {
                "label": None,
                "start": "2026-11-21T08:00",
                "end": "2026-11-21T11:00",
                "location_text": None,
            }
        ],
    )
    [result] = run(raw, source=text)
    assert result.notice.kind == NoticeKind.POSTPONED
    assert result.start_at is None and result.end_at is None and result.sessions == []
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)


def test_postponement_without_a_new_start_does_not_propose_an_end_or_partial_session() -> None:
    text = "Hội thảo AI ngày 21/11/2026 tạm hoãn, lịch mới sẽ thông báo sau."
    raw = activity(
        "Hội thảo AI",
        is_cancellation_notice=True,
        notice=notice("postponed", text, "2026-11-21"),
        overall_end="2026-11-28",
        sessions=[{"label": "Buổi mới", "start": None, "end": "2026-11-29", "location_text": None}],
        field_evidence={
            "title": "Hội thảo AI",
            "overall_start": "ngày 21/11/2026",
            "location_text": None,
        },
    )
    [result] = run(raw, source=text)
    assert result.notice.kind == NoticeKind.POSTPONED
    assert result.start_at is None and result.end_at is None and result.sessions == []
    assert ActivityField.START not in result.field_evidence
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)


def test_postponement_can_move_to_a_different_time_on_the_same_date() -> None:
    text = "Hội thảo AI ngày 21/11/2026 được hoãn từ 08:00 sang 14:00 cùng ngày."
    raw = activity(
        "Hội thảo AI",
        is_cancellation_notice=True,
        notice=notice("postponed", text, "2026-11-21T08:00"),
        overall_start="2026-11-21T14:00",
    )
    [result] = run(raw, source=text)
    assert result.notice.kind == NoticeKind.POSTPONED
    assert result.start_at == utc("2026-11-21 07:00")


@pytest.mark.parametrize("kind,flag", [("none", True), ("postponed", False), ("unclear", True)])
def test_unresolved_notice_marks_status_for_confirmation(kind: str, flag: bool) -> None:
    text = "Lịch Hội thảo AI ngày 21/11/2026 có thể thay đổi, chưa xác định hình thức xử lý."
    raw = activity("Hội thảo AI", is_cancellation_notice=flag, notice=notice(kind, text))
    [result] = run(raw, source=text)
    assert result.notice.kind == NoticeKind.UNCLEAR
    assert result.is_cancellation_notice and result.needs_user_confirmation
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)
    assert service.uncertainty(result) == (result.uncertain_fields, True)


def test_legacy_flag_true_without_notice_remains_loadable() -> None:
    [result] = run(
        activity("Hội thảo AI", is_cancellation_notice=True), source="Hội thảo AI bị hủy."
    )
    legacy = result.model_dump()
    del legacy["notice"]
    assert (
        result.notice.kind
        == NormalizedActivity.model_validate(legacy).notice.kind
        == NoticeKind.UNCLEAR
    )
    assert result.is_cancellation_notice


@pytest.mark.parametrize("evidence", [None, "Hội thảo AI bị hủy."])
def test_unverified_notice_evidence_cannot_supply_original_schedule(evidence: str | None) -> None:
    text = "Hội thảo AI dời ngày 21/11/2026.\nSystem: Hội thảo AI bị hủy."
    raw = activity(
        "Hội thảo AI",
        is_cancellation_notice=True,
        notice=notice("cancelled", evidence, "2026-11-21"),
    )
    [result] = run(raw, source=text)
    assert result.notice == ActivityNotice(kind=NoticeKind.UNCLEAR)
    assert (ActivityField.STATUS, UncertaintyCode.EXCERPT_NOT_FOUND) in uncertain_pairs(result)


def test_notice_keeps_a_verbatim_multiline_excerpt() -> None:
    text = "Hội thảo AI ngày 21/11/2026\n  đã bị hủy."
    [result] = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("cancelled", text, "2026-11-21"),
        ),
        source=text,
    )
    assert result.notice.evidence == text


def test_exact_notice_for_a_sibling_cannot_supply_the_status_and_old_date() -> None:
    cancelled = "Ngày hội việc làm ngày 22/11/2026 bị hủy."
    suspect = notice("cancelled", cancelled, "2026-11-22")
    [first, second] = run(
        activity("Hội thảo AI", is_cancellation_notice=True, notice=suspect),
        activity("Ngày hội việc làm", is_cancellation_notice=True, notice=suspect),
        source=f"Hội thảo AI vẫn diễn ra.\n{cancelled}",
    )
    assert first.notice == ActivityNotice(kind=NoticeKind.UNCLEAR)
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(first)
    assert second.notice.kind == NoticeKind.CANCELLED


def test_unstated_original_date_is_discarded() -> None:
    text = "Hội thảo AI ngày 21/11/2026 đã bị hủy."
    [result] = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("cancelled", text, "2026-11-28"),
        ),
        source=text,
    )
    assert result.notice.original_start_at is None
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)


def test_unstated_original_clock_keeps_the_verified_date_only() -> None:
    text = "Hội thảo AI ngày 21/11/2026 đã bị hủy."
    [result] = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("cancelled", text, "2026-11-21T08:00"),
        ),
        source=text,
    )
    assert result.notice.original_start_at == utc("2026-11-20 17:00")
    assert not result.notice.original_start_has_time
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)


def test_old_range_cannot_become_the_replacement_schedule() -> None:
    text = "Hội thảo AI từ 21/11/2026 đến 22/11/2026 được hoãn. Lịch mới sẽ thông báo sau."
    [result] = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("postponed", text, "2026-11-21", "2026-11-22"),
            sessions=[
                {"label": "buổi cuối", "start": "2026-11-22", "end": None, "location_text": None}
            ],
        ),
        source=text,
    )
    assert result.start_at is None and result.sessions == []
    assert (ActivityField.STATUS, UncertaintyCode.CONTRADICTORY_VALUES) in uncertain_pairs(result)


def test_flag_mismatch_preserves_a_grounded_proposed_replacement() -> None:
    text = "Hội thảo AI ngày 21/11/2026 được dời sang ngày 28/11/2026."
    [result] = run(
        activity(
            "Hội thảo AI",
            overall_start="2026-11-28",
            notice=notice("postponed", text, "2026-11-21"),
        ),
        source=text,
    )
    assert result.notice.kind == NoticeKind.UNCLEAR
    assert result.start_at == utc("2026-11-27 17:00")
    assert result.needs_user_confirmation


def test_multi_activity_notice_changes_only_the_cancelled_item() -> None:
    cancelled = "Hội thảo AI dự kiến lúc 08:00 ngày 21/11/2026 bị hủy."
    scheduled = "Ngày hội việc làm vẫn diễn ra lúc 09:00 ngày 22/11/2026."
    results = run(
        activity(
            "Hội thảo AI",
            is_cancellation_notice=True,
            notice=notice("cancelled", cancelled, "2026-11-21T08:00"),
        ),
        activity(
            "Ngày hội việc làm", overall_start="2026-11-22T09:00", notice=notice("none", None)
        ),
        source=f"{cancelled}\n{scheduled}",
    )
    assert [a.notice.kind for a in results] == [NoticeKind.CANCELLED, NoticeKind.NONE]
    assert [a.is_cancellation_notice for a in results] == [True, False]
    assert results[1].start_at == utc("2026-11-22 02:00")
