"""Review an enrolled student's current schedule and find valid alternative sessions."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.enums import ActivityStatus, AttendanceRequirement
from app.contracts.profile import ConflictResult
from app.contracts.tracker import ParticipationDTO
from app.modules.profile import service as profile
from app.modules.tracker import timing


@dataclass(frozen=True)
class PlanReview:
    activity: ActivityDTO
    participation: ParticipationDTO
    selected: list[SessionDTO]
    alternatives: list[SessionDTO]
    state: str
    conflict: ConflictResult | None
    version: str


def evaluate(
    db: Session, user_id: UUID, activity: ActivityDTO, plan: ParticipationDTO, now: datetime
) -> PlanReview:
    """Recheck this plan using the current schedule and the student's own selected sessions."""
    schedule = activity.model_dump_json(
        include={
            "status",
            "schedule_postponed",
            "start_at",
            "start_has_time",
            "end_at",
            "sessions",
            "attendance_requirement",
        }
    )
    selection = ",".join(sorted(map(str, plan.selected_session_ids)))
    version = sha256(
        f"{schedule}:{plan.id}:{plan.status}:{selection}:{plan.updated_at.isoformat()}".encode()
    ).hexdigest()
    selected_ids = set(plan.selected_session_ids)
    all_required = activity.attendance_requirement == AttendanceRequirement.ALL_SESSIONS
    selected = [slot for slot in activity.sessions if all_required or slot.id in selected_ids]
    alternatives: list[SessionDTO] = []
    conflict = None
    selection_missing = activity.sessions and (
        not selected or (not all_required and len(selected) != len(selected_ids))
    )
    selected_sessions_have_ended = (
        bool(selected)
        and activity.attendance_requirement == AttendanceRequirement.ANY_ONE_SESSION
        and all(slot.end_at and slot.end_at <= now for slot in selected)
    )

    if activity.status == ActivityStatus.CANCELLED:
        state = "cancelled"
    elif activity.schedule_postponed:
        state = "postponed"
    elif (end := timing.activity_end(activity)) is not None and end <= now:
        state = "ended"
    elif selection_missing or selected_sessions_have_ended:
        state = "selection"
    else:
        conflict = plan.conflict
        state = conflict.status.value if conflict is not None else "unknown"

    if (
        activity.status == ActivityStatus.PUBLISHED
        and activity.attendance_requirement == AttendanceRequirement.ANY_ONE_SESSION
        and state in ("selection", "conflict", "partial", "unknown")
    ):
        choices = [
            slot
            for slot in activity.sessions
            if (slot.id not in selected_ids or len(selected_ids) > 1)
            and slot.start_at
            and slot.start_has_time
            and slot.start_at > now
        ]
        if choices:
            options = profile.check_conflict(db, user_id, activity, [slot.id for slot in choices])
            alternatives = sorted(
                (slot for slot in choices if slot.id in options.feasible_session_ids),
                key=lambda slot: (slot.start_at or now, slot.id),
            )
    return PlanReview(activity, plan, selected, alternatives, state, conflict, version)
