"""Participation state machine (spec §6.6.9).

Owner: M8 | Layer: L5 | Status: implemented
Private to this module: other modules must not import it.
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Pure functions only: the clock is passed in as ``now`` (IO-18).

| From                    | Allowed to                                   |
|-------------------------|----------------------------------------------|
| interested              | planned, registered, withdrawn               |
| planned                 | interested, registered, withdrawn, attended*, missed* |
| registered              | interested, attended*, withdrawn, missed*    |
| attended                | confirmed, not_awarded, missed (correction)  |
| withdrawn               | planned (only before the end)               |
| missed                  | attended*, planned (only before the end)     |
| confirmed / not_awarded | — (official points are edited on the M5 dashboard) |

* only after the (selected) session start. "attended" never means officially confirmed.
"""

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from uuid import UUID

from app.contracts.activity import ActivityDTO
from app.contracts.enums import ActivityStatus, ParticipationStatus
from app.core import timeutil
from app.core.errors import InvalidTransitionError
from app.modules.tracker import timing

PS = ParticipationStatus

TRANSITIONS: Mapping[ParticipationStatus, frozenset[ParticipationStatus]] = MappingProxyType(
    {
        PS.INTERESTED: frozenset({PS.PLANNED, PS.REGISTERED, PS.ATTENDED, PS.WITHDRAWN}),
        PS.PLANNED: frozenset({PS.INTERESTED, PS.REGISTERED, PS.WITHDRAWN, PS.ATTENDED, PS.MISSED}),
        PS.REGISTERED: frozenset({PS.INTERESTED, PS.ATTENDED, PS.WITHDRAWN, PS.MISSED}),
        PS.ATTENDED: frozenset({PS.CONFIRMED, PS.NOT_AWARDED, PS.MISSED}),
        PS.WITHDRAWN: frozenset({PS.PLANNED}),
        PS.MISSED: frozenset({PS.PLANNED, PS.ATTENDED}),
        PS.CONFIRMED: frozenset(),
        PS.NOT_AWARDED: frozenset(),
    }
)
# Display / evaluation order of the actions on the tracker page.
ORDER: tuple[ParticipationStatus, ...] = (
    PS.INTERESTED,
    PS.PLANNED,
    PS.REGISTERED,
    PS.ATTENDED,
    PS.CONFIRMED,
    PS.NOT_AWARDED,
    PS.MISSED,
    PS.WITHDRAWN,
)
# "More advanced" ranking used when two participations are merged (ActivityMerged).
ADVANCEMENT: Mapping[ParticipationStatus, int] = MappingProxyType(
    {
        PS.WITHDRAWN: 0,
        PS.MISSED: 1,
        PS.INTERESTED: 2,
        PS.PLANNED: 3,
        PS.REGISTERED: 4,
        PS.ATTENDED: 5,
        PS.NOT_AWARDED: 6,
        PS.CONFIRMED: 7,
    }
)
# Statuses where the student still intends to take part (busy time, reminders, conflicts).
ACTIVE_STATUSES = frozenset({PS.INTERESTED, PS.PLANNED, PS.REGISTERED})

STATUS_LABELS_VI: Mapping[ParticipationStatus, str] = MappingProxyType(
    {
        PS.INTERESTED: "Quan tâm",
        PS.PLANNED: "Dự định tham gia",
        PS.REGISTERED: "Đã đăng ký",
        PS.ATTENDED: "Đã tham gia",
        PS.CONFIRMED: "Đã xác nhận",
        PS.NOT_AWARDED: "Không được cộng điểm",
        PS.MISSED: "Vắng mặt",
        PS.WITHDRAWN: "Rút lui",
    }
)


def check_transition(
    current: ParticipationStatus,
    target: ParticipationStatus,
    activity: ActivityDTO,
    now: datetime,
    selected_session_ids: list[UUID] | None = None,
) -> None:
    """[pure] Kiểm tra một bước chuyển trạng thái; ném lỗi nếu không được phép.

    Đầu vào: trạng thái hiện tại, trạng thái đích, activity, now (aware UTC), buổi đã chọn.
    Đầu ra: None khi hợp lệ.
    Cam kết: đúng bảng spec §6.6.9 / M08 §4; "attended" chỉ sau giờ bắt đầu (buổi đã chọn);
             withdrawn/missed → planned chỉ khi hoạt động chưa kết thúc; hoạt động đã hủy
             không thể lên kế hoạch / đăng ký / tham gia.
    Lỗi: InvalidTransitionError (message_vi giải thích lý do).
    Tác dụng: không có.
    """
    if target not in TRANSITIONS[current]:
        raise InvalidTransitionError(
            f"Không thể chuyển từ “{STATUS_LABELS_VI[current]}” sang “{STATUS_LABELS_VI[target]}”."
        )
    cancelled = activity.status == ActivityStatus.CANCELLED
    if current == PS.INTERESTED and target == PS.ATTENDED:
        if cancelled or activity.schedule_postponed:
            raise InvalidTransitionError(
                "Hoạt động đang tạm hoãn hoặc đã hủy nên không thể ghi nhận tham gia."
            )
        if not timeutil.activity_is_ended(activity, now, selected_session_ids):
            raise InvalidTransitionError(
                "Hãy lên kế hoạch hoặc ghi nhận đăng ký trước khi hoạt động kết thúc."
            )
    if (
        target == PS.MISSED
        and current == PS.PLANNED
        and (
            cancelled
            or activity.schedule_postponed
            or timing.attendance_start(activity, selected_session_ids) is None
        )
    ):
        raise InvalidTransitionError("Chưa thể ghi nhận vắng mặt khi chưa có lịch diễn ra.")
    if current == PS.INTERESTED and target == PS.REGISTERED and activity.schedule_postponed:
        raise InvalidTransitionError("Hoạt động đang tạm hoãn, chưa thể ghi nhận đăng ký.")
    if cancelled and target in (PS.PLANNED, PS.REGISTERED, PS.ATTENDED):
        raise InvalidTransitionError(
            "Hoạt động đã bị hủy nên không thể chuyển sang trạng thái này."
        )
    if target == PS.ATTENDED or (target == PS.MISSED and not cancelled):
        start = timing.attendance_start(activity, selected_session_ids)
        # Disallow initial check-in when the activity has no start date at all (BUG 04);
        # keep attended <-> missed corrections unlocked so prior records can always be fixed.
        if start is None and current in (PS.INTERESTED, PS.PLANNED, PS.REGISTERED):
            raise InvalidTransitionError("Chưa có ngày diễn ra để ghi nhận tham gia.")
        if start is not None and now < start:
            label = STATUS_LABELS_VI[target]
            raise InvalidTransitionError(
                f"Chỉ có thể đánh dấu “{label}” sau khi buổi hoạt động bắt đầu."
            )
    if target == PS.PLANNED and current in (PS.WITHDRAWN, PS.MISSED):
        end = timing.activity_end(activity)
        if end is not None and end <= now:
            raise InvalidTransitionError("Hoạt động đã kết thúc nên không thể lên kế hoạch lại.")


def allowed_transitions(
    current: ParticipationStatus,
    activity: ActivityDTO,
    now: datetime,
    selected_session_ids: list[UUID] | None = None,
) -> list[ParticipationStatus]:
    """[pure] Các trạng thái đích hợp lệ NGAY LÚC NÀY (tracker chỉ hiện các nút này).

    Đầu vào: current, activity, now, selected_session_ids.
    Đầu ra: list[ParticipationStatus] theo thứ tự ORDER.
    Cam kết: phần tử nào ở đây thì check_transition không ném lỗi.
    Lỗi: không có.
    Tác dụng: không có.
    """
    result = []
    for target in ORDER:
        if target not in TRANSITIONS[current]:
            continue
        try:
            check_transition(current, target, activity, now, selected_session_ids)
        except InvalidTransitionError:
            continue
        result.append(target)
    return result
