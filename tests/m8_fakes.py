"""In-memory test doubles for the M8 integration adapters (catalog, calendar, drl, notifications).

Owner: M8 | Layer: edge (tests)

The production adapters (``app/modules/{profile,tracker}/integrations.py``) call the real public
functions of other modules. The M8 unit tests run on SQLite, where those modules (they need
PostgreSQL) cannot run, so ``tests/m8_support.py::env`` replaces the adapter functions with the
doubles below through ``monkeypatch.setattr``. Same contract, no database.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

from app.contracts.activity import ActivityDTO
from app.contracts.common import Interval
from app.contracts.drl import EvaluationDTO, ParticipationSnapshot
from app.contracts.enums import ActivityStatus, IntervalKind, NotificationType, ParticipationStatus
from app.contracts.notifications import NotificationPayload
from app.core import timeutil
from app.core.errors import NotFoundError, ValidationError
from app.core.stubs import load_fixture

_CONTRACT_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "contracts"


@dataclass
class FakeNotification:
    """One row of the fake outbox (mirrors the columns M4 stores)."""

    dedupe_key: str
    user_id: UUID
    type: NotificationType
    activity_id: UUID | None
    title_vi: str
    message_vi: str
    payload: NotificationPayload
    due_at: datetime
    delivered: bool = False


FAKE_GOOGLE: dict[UUID, list[Interval]] = {}
FAKE_ACTIVITIES: dict[UUID, ActivityDTO] = {}
FAKE_OUTBOX: list[FakeNotification] = []
SYNC_CALLS: list[ParticipationSnapshot] = []


def reset() -> None:
    FAKE_GOOGLE.clear()
    FAKE_ACTIVITIES.clear()
    FAKE_OUTBOX.clear()
    SYNC_CALLS.clear()


def register_activity(activity: ActivityDTO) -> None:
    FAKE_ACTIVITIES[activity.id] = activity


def set_google_intervals(user_id: UUID, intervals: list[Interval]) -> None:
    """Pretend the user connected Google Calendar with these busy intervals."""
    FAKE_GOOGLE[user_id] = [i.model_copy(update={"kind": IntervalKind.GOOGLE}) for i in intervals]


def _names(model: type[BaseModel]) -> list[str]:
    folder = _CONTRACT_FIXTURES / model.__name__
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


def _fixture_activity(activity_id: UUID) -> ActivityDTO | None:
    for name in _names(ActivityDTO):
        candidate = load_fixture(ActivityDTO, name)
        if candidate.id == activity_id:
            return candidate
    return None


def _lookup(activity_id: UUID) -> ActivityDTO | None:
    return FAKE_ACTIVITIES.get(activity_id) or _fixture_activity(activity_id)


# --- M7 calendar -----------------------------------------------------------------------------


def list_google_busy(db: object, user_id: UUID, start: datetime, end: datetime) -> list[Interval]:
    return [i for i in FAKE_GOOGLE.get(user_id, []) if i.start < end and start < i.end]


def google_connected(db: object, user_id: UUID) -> bool:
    return user_id in FAKE_GOOGLE


def calendar_configured() -> bool:
    return False


# --- M6 catalog ------------------------------------------------------------------------------


def get_activity(db: object, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO:
    activity = _lookup(activity_id)
    if activity is None or (
        activity.status == ActivityStatus.PENDING_CONFIRMATION
        and activity.created_by != viewer_user_id
    ):
        raise NotFoundError("Không tìm thấy hoạt động.")
    return activity


def get_activities(db: object, ids: list[UUID]) -> list[ActivityDTO]:
    if not ids:
        return []
    visible = (ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED)
    found = [_lookup(i) for i in ids]
    return [a for a in found if a is not None and a.status in visible]


# --- M5 drl ----------------------------------------------------------------------------------


def get_current_evaluation(db: object, activity_id: UUID) -> EvaluationDTO | None:
    return None


def sync_participation_scores(db: object, snapshot: ParticipationSnapshot) -> None:
    if snapshot.status == ParticipationStatus.CONFIRMED and not snapshot.official_points:
        raise ValidationError(
            "Cần nhập điểm chính thức khi xác nhận.", details={"official_points": "Bắt buộc."}
        )
    SYNC_CALLS.append(snapshot)


# --- M4 notifications ------------------------------------------------------------------------


def dedupe_key(
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    payload: NotificationPayload,
    due_at: datetime,
) -> str:
    """Key as M4 builds it (IO §10.4). Times are UTC %Y%m%dT%H%MZ."""
    when = due_at.astimezone(UTC).strftime("%Y%m%dT%H%MZ")
    if type == NotificationType.REMINDER_DEADLINE:
        return f"reminder_deadline:{user_id}:{activity_id}:{when}"
    if type == NotificationType.REMINDER_START:
        session = payload.session_id or "activity"
        return f"reminder_start:{user_id}:{activity_id}:{session}:{when}"
    if type == NotificationType.TIME_UNKNOWN:
        return f"time_unknown:{user_id}:{activity_id}"
    if type == NotificationType.ACTIVITY_CHANGED:
        if payload.revision_id is None:
            raise ValidationError("Thiếu revision_id cho thông báo thay đổi.")
        return f"activity_changed:{user_id}:{payload.revision_id}"
    return f"{type.value}:{user_id}:{activity_id}:{when}"


def notify(
    db: object,
    user_id: UUID,
    type: NotificationType,
    activity_id: UUID | None,
    title_vi: str,
    message_vi: str,
    *,
    payload: NotificationPayload,
    due_at: datetime | None = None,
) -> None:
    when = due_at or timeutil.now()
    key = dedupe_key(user_id, type, activity_id, payload, when)
    if any(n.dedupe_key == key for n in FAKE_OUTBOX):
        return
    FAKE_OUTBOX.append(
        FakeNotification(key, user_id, type, activity_id, title_vi, message_vi, payload, when)
    )


def cancel_pending(
    db: object, user_id: UUID, activity_id: UUID, types: list[NotificationType]
) -> int:
    keep: list[FakeNotification] = []
    removed = 0
    for n in FAKE_OUTBOX:
        if (
            n.user_id == user_id
            and n.activity_id == activity_id
            and n.type in types
            and not n.delivered
        ):
            removed += 1
        else:
            keep.append(n)
    FAKE_OUTBOX[:] = keep
    return removed
