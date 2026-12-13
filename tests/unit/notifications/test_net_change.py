"""Net change of pending change notifications: what is kept, dropped and written. No database.

Owner: M4 | Status: implemented
"""

from __future__ import annotations

import pytest

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField
from app.contracts.notifications import NotificationPayload
from app.modules.notifications import net_change
from app.modules.notifications.net_change import Item, NetChange

HEADING = "Hoạt động đã thay đổi: Workshop"


def _start(hour_utc: int, *, offset: str = "+00:00", has_time: bool = True) -> dict:
    return {"start_at": f"2026-12-15T{hour_utc:02d}:00:00{offset}", "start_has_time": has_time}


def _end(hour_utc: int) -> dict:
    return {"end_at": f"2026-12-15T{hour_utc:02d}:00:00+00:00"}


def _item(*changes: tuple[ActivityField, object, object], message: str = "msg") -> Item:
    payload = NotificationPayload(
        changes=[FieldChange(field=f, old=old, new=new) for f, old, new in changes]
    )
    return Item(HEADING, message, payload)


def _cancel(message: str = "Ban tổ chức đã hủy") -> Item:
    return Item("Hoạt động đã bị hủy: Workshop", message, NotificationPayload(field="status"))


def test_a_change_that_was_undone_leaves_nothing_to_say() -> None:
    summary = net_change.summarize(
        [
            _item((ActivityField.START, _start(1), _start(2))),
            _item((ActivityField.START, _start(2), _start(1))),
        ]
    )
    assert summary.changes == () and summary.nothing_to_say


def test_a_chain_of_changes_is_one_change_from_first_old_to_last_new() -> None:
    summary = net_change.summarize(
        [
            _item((ActivityField.START, _start(1), _start(2))),
            _item((ActivityField.START, _start(2), _start(3))),
        ]
    )
    assert summary.changes == (NetChange(ActivityField.START, _start(1), _start(3)),)
    assert not summary.nothing_to_say


def test_a_single_change_is_kept_as_it_is() -> None:
    summary = net_change.summarize([_item((ActivityField.START, _start(1), _start(2)))])
    assert summary.changes == (NetChange(ActivityField.START, _start(1), _start(2)),)


def test_a_reverted_field_is_dropped_and_the_others_stay_in_order() -> None:
    summary = net_change.summarize(
        [
            _item(
                (ActivityField.START, _start(1), _start(2)), (ActivityField.END, _end(5), _end(6))
            ),
            _item((ActivityField.START, _start(2), _start(1))),
        ]
    )
    assert [c.field for c in summary.changes] == [ActivityField.END]


def test_the_same_instant_in_another_offset_is_not_a_change() -> None:
    summary = net_change.summarize(
        [
            _item((ActivityField.START, _start(2), _start(9, offset="+07:00"))),
        ]
    )
    assert summary.nothing_to_say


def test_a_cancellation_replaces_the_change_lines() -> None:
    summary = net_change.summarize(
        [_item((ActivityField.START, _start(1), _start(2))), _cancel("Đã hủy rồi")]
    )
    assert summary.cancellation is not None and summary.changes == ()
    text = net_change.describe(summary)
    assert "Đã hủy rồi" in text and "đổi từ" not in text


def test_a_change_after_a_cancellation_is_still_only_the_cancellation() -> None:
    summary = net_change.summarize([_cancel(), _item((ActivityField.START, _start(1), _start(2)))])
    assert summary.cancellation is not None and summary.changes == ()


@pytest.mark.parametrize(
    "payload",
    [NotificationPayload(), None],
    ids=["no-changes", "unreadable-payload"],
)
def test_rows_without_usable_changes_keep_their_own_text(
    payload: NotificationPayload | None,
) -> None:
    summary = net_change.summarize([Item("Tiêu đề", "Nội dung cũ", payload)])
    assert not summary.nothing_to_say
    assert net_change.describe(summary) == "Tiêu đề\nNội dung cũ"


def test_legacy_rows_follow_the_net_lines() -> None:
    summary = net_change.summarize(
        [
            Item("Tiêu đề", "Nội dung cũ", None),
            _item((ActivityField.START, _start(1), _start(2))),
        ]
    )
    text = net_change.describe(summary)
    assert text.index("đổi từ") < text.index("Nội dung cũ")


def test_an_empty_list_has_nothing_to_say() -> None:
    assert net_change.summarize([]).nothing_to_say


def test_the_line_of_a_start_change_uses_local_time() -> None:
    line = net_change.change_line(NetChange(ActivityField.START, _start(1), _start(2)))
    assert line == "- Thời gian bắt đầu: đổi từ 08:00 15/12/2026 sang 09:00 15/12/2026"


def test_a_date_only_value_has_no_time() -> None:
    line = net_change.change_line(
        NetChange(
            ActivityField.START,
            {"start_at": "2026-12-15T17:00:00+00:00", "start_has_time": False},
            {"start_at": "2026-12-16T17:00:00+00:00", "start_has_time": False},
        )
    )
    assert line == "- Thời gian bắt đầu: đổi từ 16/12/2026 sang 17/12/2026"


def test_a_missing_value_reads_unknown() -> None:
    line = net_change.change_line(NetChange(ActivityField.START, None, _start(2)))
    assert line == "- Thời gian bắt đầu: đổi từ chưa rõ sang 09:00 15/12/2026"


@pytest.mark.parametrize(
    ("field", "old", "new"),
    [
        (ActivityField.SESSIONS, [{"id": "a"}], [{"id": "b"}]),
        (ActivityField.FORMAT, "offline", "online"),
        (ActivityField.LOCATION, {"location_text": "A"}, {"location_text": "B"}),
    ],
)
def test_other_fields_say_that_they_changed(field: ActivityField, old: object, new: object) -> None:
    line = net_change.change_line(NetChange(field, old, new))
    assert line.endswith("đã thay đổi (xem chi tiết trên trang hoạt động)")


def test_the_whole_text_of_one_start_change() -> None:
    summary = net_change.summarize([_item((ActivityField.START, _start(1), _start(2)))])
    assert net_change.describe(summary) == (
        f"{HEADING}\n"
        "Cập nhật:\n"
        "- Thời gian bắt đầu: đổi từ 08:00 15/12/2026 sang 09:00 15/12/2026\n"
        "Nếu bạn đã thêm hoạt động vào Google Calendar, hãy kiểm tra lại sự kiện."
    )


def test_the_text_never_repeats_the_double_full_stop_of_the_old_message() -> None:
    summary = net_change.summarize([_item((ActivityField.START, _start(1), _start(2)))])
    assert ".." not in net_change.describe(summary)
