"""track, transition (calls drl.sync_participation_scores), participations, reminder scheduling.

Owner: M8 | Layer: L5 | Status: implemented (M4/M5/M6 calls go through integrations.py)
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.11
Module doc: docs/modules/M08_Profile_Schedule_and_Tracker.md

Transactions: nothing here commits (IO-06). ``transition`` writes the participation, calls
``drl.sync_participation_scores`` and schedules / cancels reminders in the CALLER's transaction
(IO-45, ADR-15): if any step fails the route rolls everything back. ``UserContextChanged``
is published and dispatched only after the commit.
Status changes happen ONLY through ``track`` / ``transition`` (M08 §12 hard rule).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, ActivitySummaryDTO
from app.contracts.common import Interval
from app.contracts.drl import OfficialPoints, ParticipationSnapshot
from app.contracts.enums import (
    ActivityStatus,
    AttendanceRequirement,
    ConflictStatus,
    EvidenceKind,
    IntervalKind,
    NotificationType,
    ParticipantRole,
    ParticipationStatus,
)
from app.contracts.events import UserContextChanged
from app.contracts.notifications import NotificationDTO
from app.contracts.tracker import ParticipationDTO, StatusHistoryEntry, TransitionRequest
from app.core import events, timeutil
from app.core.errors import InvalidTransitionError, NotFoundError, ValidationError
from app.models.tracker import Participation
from app.modules.catalog import service as catalog_service
from app.modules.profile import service as profile_service
from app.modules.tracker import evidence, integrations, reminders, review, state_machine, timing

PS = ParticipationStatus
MAX_NOTE_CHARS = 1000


# --- helpers (private) --------------------------------------------------------------------------


def _summary(activity: ActivityDTO) -> ActivitySummaryDTO:
    return ActivitySummaryDTO.model_validate(
        activity.model_dump(include=set(ActivitySummaryDTO.model_fields))
    )


def _history(row: Participation) -> list[StatusHistoryEntry]:
    return [StatusHistoryEntry.model_validate(e) for e in (row.status_history or [])]


def _append_history(row: Participation, status: ParticipationStatus, at: datetime) -> None:
    entry = StatusHistoryEntry(status=status, at=at).model_dump(mode="json")
    row.status_history = [*(row.status_history or []), entry]  # reassign: JSON change detection


def _planned_at(row: Participation) -> datetime | None:
    times = [e.at for e in _history(row) if e.status == PS.PLANNED]
    return timing.as_utc(times[-1]) if times else None


def _selected(row: Participation) -> list[UUID]:
    return [UUID(str(i)) for i in (row.selected_session_ids or [])]


def _own_row(
    db: Session, user_id: UUID, participation_id: UUID, *, for_update: bool = False
) -> Participation:
    stmt = select(Participation).where(
        Participation.id == participation_id, Participation.user_id == user_id
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(stmt)
    if row is None:
        raise NotFoundError("Không tìm thấy hoạt động đang theo dõi.")
    return row


def _evidence_row(db: Session, user_id: UUID, participation_id: UUID) -> Participation:
    """Own row that may receive new evidence (ownership first, so strangers still get 404)."""
    row = _own_row(db, user_id, participation_id)
    try:
        activity = integrations.get_activity(db, row.activity_id, viewer_user_id=user_id)
    except NotFoundError:
        activity = None
    evidence.ensure_can_add(row, activity)
    return row


def _snapshot(
    row: Participation, official_points: list[OfficialPoints] | None = None
) -> ParticipationSnapshot:
    return ParticipationSnapshot(
        participation_id=row.id,
        user_id=row.user_id,
        term_id=row.term_id,
        activity_id=row.activity_id,
        status=PS(row.status),
        role=ParticipantRole(row.role),
        evaluation_id=row.evaluation_id_at_planning,
        official_points=official_points,
    )


def _to_dto(
    db: Session,
    row: Participation,
    activity: ActivityDTO,
    now: datetime,
    *,
    include_conflict: bool = True,
) -> ParticipationDTO:
    status = PS(row.status)
    selected = _selected(row)
    conflict = None
    end = timing.activity_end(activity)
    if include_conflict and status in state_machine.ACTIVE_STATUSES and (end is None or end > now):
        conflict = profile_service.check_conflict(db, row.user_id, activity, selected or None)
    return ParticipationDTO(
        id=row.id,
        activity=_summary(activity),
        status=status,
        role=ParticipantRole(row.role),
        selected_session_ids=selected,
        has_evidence=bool(row.has_evidence),
        status_history=_history(row),
        note=row.note,
        allowed_transitions=state_machine.allowed_transitions(status, activity, now, selected),
        conflict=conflict,
        created_at=timing.as_utc(row.created_at) if row.created_at else now,
        updated_at=timing.as_utc(row.updated_at) if row.updated_at else now,
    )


def _apply_reminders(db: Session, row: Participation, activity: ActivityDTO) -> None:
    """Send M4 the current schedule, or an empty scope for a cancelled activity."""
    desired = []
    if activity.status != ActivityStatus.CANCELLED:
        desired = reminders.plan_reminders(
            activity,
            PS(row.status),
            _selected(row) or None,
            _planned_at(row),
            timeutil.now(),
            include_due=True,
        )
    integrations.reconcile_reminders(db, row.user_id, row.activity_id, desired)


CALENDAR_ACTIVE = frozenset({PS.PLANNED, PS.REGISTERED})
CALENDAR_REMOVE = frozenset({PS.INTERESTED, PS.WITHDRAWN})
# MISSED / ATTENDED / CONFIRMED / NOT_AWARDED: keep the event as it is (Plan 6 Q6).


def _apply_calendar(db: Session, row: Participation, activity: ActivityDTO) -> None:
    """Write the desired Google Calendar state of this participation (queue only, no API call).

    Planned/registered rows follow the activity, including its cancellation (M7 keeps the event and
    marks it cancelled); other statuses remove the events.
    """
    status = PS(row.status)
    if status in CALENDAR_REMOVE:
        integrations.remove_calendar_events(db, row.user_id, row.activity_id)
    elif status in CALENDAR_ACTIVE:  # a cancelled activity stays, marked "[Đã hủy]" by M7
        integrations.reconcile_calendar_events(db, row.user_id, activity, _selected(row) or None)


def _after_change(
    db: Session,
    row: Participation,
    activity: ActivityDTO,
    official_points: list[OfficialPoints] | None = None,
) -> None:
    """Score sync (same transaction, ADR-15) + reminders + UserContextChanged."""
    integrations.sync_participation_scores(db, _snapshot(row, official_points))
    _apply_reminders(db, row, activity)
    _apply_calendar(db, row, activity)
    events.publish(db, UserContextChanged(user_id=row.user_id, reason="participation"))


# --- public API ---------------------------------------------------------------------------------


def is_removed_bookmark(p: ParticipationDTO) -> bool:
    """A withdrawn activity stays in the history but is no longer a bookmark."""
    return p.status == PS.WITHDRAWN


def remove_bookmark(
    db: Session, user_id: UUID, activity_id: UUID, *, expected_status: PS = PS.INTERESTED
) -> None:
    """Only withdraw the active state displayed when the bookmark was clicked."""
    row = db.scalars(
        select(Participation)
        .where(Participation.user_id == user_id, Participation.activity_id == activity_id)
        .with_for_update()
    ).first()
    if row is None or row.status == PS.WITHDRAWN:
        return
    if row.status != expected_status or expected_status not in state_machine.ACTIVE_STATUSES:
        raise InvalidTransitionError(
            "Trạng thái tham gia đã thay đổi. Hãy tải lại trang để kiểm tra."
        )
    transition(db, user_id, row.id, TransitionRequest(to_status=PS.WITHDRAWN))


def track(db: Session, user_id: UUID, activity_id: UUID) -> ParticipationDTO:
    """[service][write] Theo dõi một hoạt động → trạng thái "interested" (idempotent).

    Đầu vào: db, user_id, activity_id.
    Đầu ra: ParticipationDTO. Giữ lịch sử và các trạng thái tham gia.
    Cam kết: một participation / (user, activity) (INV-4); term = học kỳ chứa ngày bắt đầu,
             chưa rõ ngày → resolve_term(user); gọi drl.sync_participation_scores, lên lịch nhắc
             hạn đăng ký, publish UserContextChanged(reason="participation").
    Lỗi: NotFoundError (không thấy hoạt động); InvalidTransitionError (chưa công bố / đã hủy).
    Tác dụng: INSERT participations (flush), gọi M5/M4 trong cùng transaction.
    """
    activity = integrations.get_activity(db, activity_id, viewer_user_id=user_id)
    now = timeutil.now()
    existing = db.scalars(
        select(Participation)
        .where(Participation.user_id == user_id, Participation.activity_id == activity_id)
        .with_for_update()
    ).first()
    if existing is not None:
        if existing.status == PS.WITHDRAWN:
            if activity.status != ActivityStatus.PUBLISHED:
                raise InvalidTransitionError(
                    "Chỉ theo dõi được hoạt động đã công bố và chưa bị hủy."
                )
            existing.status = PS.INTERESTED.value
            existing.updated_at = now
            _append_history(existing, PS.INTERESTED, now)
            db.flush()
            _after_change(db, existing, activity, None)
        return _to_dto(db, existing, activity, now)
    if activity.status != ActivityStatus.PUBLISHED:
        raise InvalidTransitionError("Chỉ theo dõi được hoạt động đã công bố và chưa bị hủy.")
    term = (
        profile_service.get_term_for(db, activity.start_at)
        if activity.start_at
        else profile_service.resolve_term(db, user_id)
    )
    row = Participation(
        user_id=user_id,
        activity_id=activity_id,
        term_id=term.id,
        status=PS.INTERESTED.value,
        role=ParticipantRole.PARTICIPANT.value,
        selected_session_ids=[],
        has_evidence=False,
        status_history=[],
        note=None,
    )
    _append_history(row, PS.INTERESTED, now)
    try:
        with db.begin_nested():  # a double click must not create two rows (unique user+activity)
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = db.scalars(
            select(Participation).where(
                Participation.user_id == user_id, Participation.activity_id == activity_id
            )
        ).one()
        return _to_dto(db, existing, activity, now)
    _after_change(db, row, activity)
    return _to_dto(db, row, activity, now)


def _validate_details(
    row: Participation, activity: ActivityDTO, req: TransitionRequest
) -> list[UUID]:
    """Apply role/note and return the new session selection (validated)."""
    valid = {s.id for s in activity.sessions}
    selected = _selected(row)
    if req.selected_session_ids is not None:
        unknown = [i for i in req.selected_session_ids if i not in valid]
        if unknown:
            raise ValidationError(
                "Buổi đã chọn không thuộc hoạt động này.",
                details={"sessions": "Buổi không hợp lệ."},
            )
        selected = list(dict.fromkeys(req.selected_session_ids))
    if req.role is not None:
        offered = set(activity.roles_offered)
        if offered and req.role not in offered and req.role != ParticipantRole.PARTICIPANT:
            raise ValidationError(
                "Vai trò này không có trong thông báo.",
                details={"roles_offered": "Vai trò không hợp lệ."},
            )
        row.role = req.role.value
    if "note" in req.model_fields_set:
        note = (req.note or "").strip() or None
        if note is not None and len(note) > MAX_NOTE_CHARS:
            raise ValidationError(
                "Ghi chú quá dài.", details={"note": f"Tối đa {MAX_NOTE_CHARS} ký tự."}
            )
        row.note = note
    return selected


def transition(
    db: Session, user_id: UUID, participation_id: UUID, req: TransitionRequest
) -> ParticipationDTO:
    """[service][write] Chuyển trạng thái tham gia (máy trạng thái spec §6.6.9).

    Đầu vào: db, user_id (chủ sở hữu), participation_id, TransitionRequest(to_status,
             selected_session_ids, role, official_points, note).
    Đầu ra: ParticipationDTO mới (allowed_transitions + conflict mới tính).
    Cam kết: kiểm tra chủ sở hữu → bảng chuyển + thời điểm → buổi bắt buộc khi
             specific_sessions → lịch sử → drl.sync_participation_scores(snapshot) CÙNG
             transaction → lên lịch/hủy nhắc nhở (M4) → publish UserContextChanged.
             to_status == trạng thái hiện tại (chỉ planned/registered) = cập nhật buổi/vai trò/
             ghi chú, không ghi lịch sử. "attended" không bao giờ là "đã xác nhận".
    Lỗi: NotFoundError (không phải của user); InvalidTransitionError; ValidationError
         (buổi/vai trò sai, thiếu buổi, thiếu điểm chính thức khi confirmed).
    Tác dụng: UPDATE participations (flush); ghi điểm (M5) và thông báo (M4) trong transaction.
    """
    # Order participation edits before M4 locks reminders so concurrent edits plan from fresh state.
    row = _own_row(db, user_id, participation_id, for_update=True)
    activity = integrations.get_activity(db, row.activity_id, viewer_user_id=user_id)
    now = timeutil.now()
    current, target = PS(row.status), req.to_status
    selected = _validate_details(row, activity, req)

    if target == current:
        if current not in (PS.PLANNED, PS.REGISTERED):
            raise InvalidTransitionError("Trạng thái này không có gì để cập nhật.")
    else:
        state_machine.check_transition(current, target, activity, now, selected)

    if (
        target in (PS.PLANNED, PS.REGISTERED, PS.ATTENDED)
        and current == PS.INTERESTED
        and activity.attendance_requirement == AttendanceRequirement.SPECIFIC_SESSIONS
        and activity.sessions
        and not selected
    ) or (
        target in (PS.PLANNED, PS.REGISTERED)
        and activity.attendance_requirement == AttendanceRequirement.SPECIFIC_SESSIONS
        and activity.sessions
        and not selected
    ):
        raise ValidationError(
            "Hoạt động yêu cầu tham dự các buổi cụ thể: hãy chọn buổi bạn sẽ tham gia.",
            details={"sessions": "Hãy chọn ít nhất một buổi."},
        )
    if target == PS.CONFIRMED and not req.official_points:
        raise ValidationError(
            "Hãy nhập điểm chính thức được cộng để xác nhận.",
            details={"official_points": "Bắt buộc khi xác nhận."},
        )

    row.selected_session_ids = selected
    if target != current:
        # Direct registration or past attendance starts the same score estimate as planning.
        if target == PS.PLANNED or (
            current == PS.INTERESTED and target in (PS.REGISTERED, PS.ATTENDED)
        ):
            evaluation = integrations.get_current_evaluation(db, row.activity_id)
            row.evaluation_id_at_planning = evaluation.id if evaluation else None
        elif target == PS.INTERESTED:
            row.evaluation_id_at_planning = None
        row.status = target.value
        _append_history(row, target, now)
    row.updated_at = now
    db.flush()
    _after_change(db, row, activity, req.official_points if target == PS.CONFIRMED else None)
    return _to_dto(db, row, activity, now)


def get_participation(db: Session, user_id: UUID, participation_id: UUID) -> ParticipationDTO:
    """[service][read] Một participation của chính user.

    Đầu vào: db, user_id, participation_id.
    Đầu ra: ParticipationDTO.
    Cam kết: của người khác → NotFoundError (IO-54).
    Lỗi: NotFoundError.
    Tác dụng: chỉ đọc.
    """
    row = _own_row(db, user_id, participation_id)
    activity = integrations.get_activity(db, row.activity_id, viewer_user_id=user_id)
    return _to_dto(db, row, activity, timeutil.now())


def _list_workspace_data(
    db: Session, user_id: UUID, now: datetime
) -> tuple[list[ParticipationDTO], dict[UUID, ActivityDTO], int]:
    """[internal] Load all visible non-withdrawn participations without per-row conflict SQL."""
    rows = db.scalars(
        select(Participation)
        .where(
            Participation.user_id == user_id,
            Participation.status != PS.WITHDRAWN.value,
        )
        .order_by(Participation.updated_at.desc())
    ).all()
    if not rows:
        return [], {}, 0
    activities = {a.id: a for a in integrations.get_activities(db, [r.activity_id for r in rows])}
    hidden_count = sum(1 for r in rows if r.activity_id not in activities)
    items = [
        _to_dto(db, r, activities[r.activity_id], now, include_conflict=False)
        for r in rows
        if r.activity_id in activities
    ]
    return items, activities, hidden_count


_SELF_CONFLICT_TOLERANCE = timedelta(minutes=5)


def _effective_end(start_utc: datetime, end_at: datetime | None) -> datetime:
    """Match profile/schedule.py: use end_at only when strictly after start, else start + 2h."""
    if end_at is not None and timing.as_utc(end_at) > start_utc:
        return timing.as_utc(end_at)
    return start_utc + timing.DEFAULT_SESSION_DURATION


def _timed_ranges_for(
    activity: ActivityDTO, selected_session_ids: list[UUID] | None = None
) -> list[tuple[datetime, datetime]]:
    """Compute timed UTC [start, end) ranges for an activity/selected sessions (for batch conflict)."""
    if activity.schedule_postponed:
        return []
    ranges: list[tuple[datetime, datetime]] = []
    if activity.sessions:
        for s in timing.chosen_sessions(activity, selected_session_ids):
            if s.start_at is not None and s.start_has_time:
                st = timing.as_utc(s.start_at)
                ranges.append((st, _effective_end(st, s.end_at)))
        return ranges
    if activity.start_at is not None and activity.start_has_time:
        st = timing.as_utc(activity.start_at)
        ranges.append((st, _effective_end(st, activity.end_at)))
    return ranges


def _self_recognition_ranges(activity: ActivityDTO) -> list[tuple[datetime, datetime]]:
    """Return UTC [start, end) ranges used ONLY to drop self-matching Google blocks (ADR-12).

    Matches profile/schedule.py:drop_self_conflicts: includes every timed session range AND the
    activity's overall timed range so a single Google event spanning an all_sessions activity
    is recognized as self without turning inter-session gaps into busy time against other activities.
    """
    if activity.schedule_postponed:
        return []
    own: list[tuple[datetime, datetime]] = []
    for s in activity.sessions:
        if s.start_at is not None and s.start_has_time:
            st = timing.as_utc(s.start_at)
            own.append((st, _effective_end(st, s.end_at)))
    if activity.start_at is not None and activity.start_has_time:
        st = timing.as_utc(activity.start_at)
        own.append((st, _effective_end(st, activity.end_at)))
    return own


def _attach_page_conflicts(
    db: Session,
    user_id: UUID,
    page_items: list[ParticipationDTO],
    all_items: list[ParticipationDTO],
    activities: dict[UUID, ActivityDTO],
    now: datetime,
) -> list[ParticipationDTO]:
    """[internal] Compute conflicts ONLY for active cards on the current page via 1 batch busy query."""
    candidates: list[
        tuple[
            int,
            ParticipationDTO,
            ActivityDTO,
            list[tuple[datetime, datetime]],
            list[tuple[datetime, datetime]],
        ]
    ] = []
    for idx, p in enumerate(page_items):
        if p.status not in state_machine.ACTIVE_STATUSES:
            continue
        act = activities.get(p.activity.id)
        if act is None or act.status == ActivityStatus.CANCELLED:
            continue
        end = timing.activity_end(act)
        if end is not None and end <= now:
            continue
        ranges = _timed_ranges_for(act, p.selected_session_ids or None)
        if act.schedule_postponed or not ranges:
            continue
        self_ranges = _self_recognition_ranges(act)
        candidates.append((idx, p, act, ranges, self_ranges))

    if not candidates:
        return page_items

    min_start = min(st for _, _, _, rs, srs in candidates for st, _ in (*rs, *srs))
    max_end = max(en for _, _, _, rs, srs in candidates for _, en in (*rs, *srs))
    all_busy = profile_service.get_busy_intervals(db, user_id, min_start, max_end)
    non_activity_busy = [b for b in all_busy if b.kind != IntervalKind.ACTIVITY]

    # Build other planned/registered activity intervals in memory from already-loaded activities.
    planned_by_aid: dict[UUID, list[Interval]] = {}
    for other in all_items:
        if other.status not in (PS.PLANNED, PS.REGISTERED):
            continue
        oact = activities.get(other.activity.id)
        if oact is None or oact.status == ActivityStatus.CANCELLED or oact.schedule_postponed:
            continue
        for st, en in _timed_ranges_for(oact, other.selected_session_ids or None):
            if st < max_end and en > min_start:
                planned_by_aid.setdefault(oact.id, []).append(
                    Interval(start=st, end=en, kind=IntervalKind.ACTIVITY, label=oact.title)
                )

    updated = list(page_items)
    for idx, p, act, _own_ranges, self_ranges in candidates:
        card_busy: list[Interval] = []
        for b in non_activity_busy:
            if b.kind == IntervalKind.GOOGLE and any(
                abs(b.start - st) <= _SELF_CONFLICT_TOLERANCE
                and abs(b.end - en) <= _SELF_CONFLICT_TOLERANCE
                for st, en in self_ranges
            ):
                continue
            card_busy.append(b)
        for oaid, ointervals in planned_by_aid.items():
            if oaid != act.id:
                card_busy.extend(ointervals)
        result = profile_service.detect_conflict(card_busy, act, p.selected_session_ids or None)
        if result.status != ConflictStatus.UNKNOWN:
            updated[idx] = p.model_copy(update={"conflict": result})
    return updated


def list_participations(
    db: Session, user_id: UUID, statuses: list[ParticipationStatus] | None = None
) -> list[ParticipationDTO]:
    """[service][read] Các hoạt động user đang theo dõi (mới cập nhật trước).

    Đầu vào: db, user_id, statuses (None = mọi trạng thái).
    Đầu ra: list[ParticipationDTO]; hoạt động không còn hiển thị (bị gộp/xóa) được bỏ qua.
    Cam kết: chỉ dòng của user_id.
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    stmt = select(Participation).where(Participation.user_id == user_id)
    if statuses:
        stmt = stmt.where(Participation.status.in_([s.value for s in statuses]))
    rows = db.scalars(stmt.order_by(Participation.updated_at.desc())).all()
    activities = {a.id: a for a in integrations.get_activities(db, [r.activity_id for r in rows])}
    now = timeutil.now()
    return [
        _to_dto(db, r, activities[r.activity_id], now) for r in rows if r.activity_id in activities
    ]


def get_participation_for_activity(
    db: Session, user_id: UUID, activity_id: UUID
) -> ParticipationDTO | None:
    """[service][read] Participation của user cho một hoạt động, hoặc None (IO-23).

    Đầu vào: db, user_id, activity_id.
    Đầu ra: ParticipationDTO | None.
    Cam kết: chưa theo dõi là kết quả bình thường → None.
    Lỗi: NotFoundError nếu hoạt động không còn xem được.
    Tác dụng: chỉ đọc.
    """
    row = db.scalars(
        select(Participation).where(
            Participation.user_id == user_id, Participation.activity_id == activity_id
        )
    ).first()
    if row is None:
        return None
    activity = integrations.get_activity(db, activity_id, viewer_user_id=user_id)
    return _to_dto(db, row, activity, timeutil.now())


def _review_plan(
    db: Session, user_id: UUID, activity_id: UUID, *, lock: bool = False
) -> review.PlanReview:
    """Read a current plan. A confirmation locks the schedule and the owner's participation."""
    stmt = select(Participation).where(
        Participation.user_id == user_id,
        Participation.activity_id == activity_id,
        Participation.status.in_(CALENDAR_ACTIVE),
    )
    row = db.scalar(stmt)
    if row is None:
        raise NotFoundError("Không tìm thấy kế hoạch của bạn cho hoạt động này.")
    if lock:
        catalog_service.lock_public_schedule(db, activity_id)
        activity = catalog_service.get_activity(db, activity_id, viewer_user_id=None)
        row = _own_row(db, user_id, row.id, for_update=True)
    else:
        activity = integrations.get_activity(db, activity_id, viewer_user_id=user_id)
    if PS(row.status) not in CALENDAR_ACTIVE or activity.status not in (
        ActivityStatus.PUBLISHED,
        ActivityStatus.CANCELLED,
    ):
        raise NotFoundError("Không tìm thấy kế hoạch của bạn cho hoạt động này.")
    now = timeutil.now()
    return review.evaluate(db, user_id, activity, _to_dto(db, row, activity, now), now)


def _change_review_session(
    db: Session, user_id: UUID, activity_id: UUID, session_id: UUID, version: str
) -> None:
    """Validate a reviewed option again before applying a normal Tracker transition."""
    current = _review_plan(db, user_id, activity_id, lock=True)
    plan = current.participation
    if current.version != version or session_id not in {slot.id for slot in current.alternatives}:
        raise InvalidTransitionError("Lịch hoặc kế hoạch đã thay đổi. Hãy kiểm tra lại các buổi.")
    transition(
        db,
        user_id,
        plan.id,
        TransitionRequest(to_status=plan.status, selected_session_ids=[session_id]),
    )


def current_reminder_expiry(
    db: Session,
    user_id: UUID,
    activity: ActivityDTO,
    notification: NotificationDTO,
) -> datetime | None:
    """Return the actual deadline/start only if this reminder still matches the current schedule."""
    if (
        activity.status != ActivityStatus.PUBLISHED
        or notification.activity_id != activity.id
        or notification.type
        not in (NotificationType.REMINDER_DEADLINE, NotificationType.REMINDER_START)
    ):
        return None
    row = db.scalar(
        select(Participation).where(
            Participation.user_id == user_id, Participation.activity_id == activity.id
        )
    )
    if not row:
        return None
    selected = _selected(row)
    candidates = reminders.plan_reminders(
        activity, PS(row.status), selected, None, notification.due_at - timedelta(microseconds=1)
    )
    session_id = notification.payload.session_id
    if not any(
        planned.type == notification.type
        and planned.due_at == notification.due_at
        and planned.payload.session_id == session_id
        for planned in candidates
    ):
        return None
    if notification.type == NotificationType.REMINDER_DEADLINE:
        return activity.registration_deadline
    return next(
        (start for key, start, _ in timing.timed_starts(activity, selected) if key == session_id),
        None,
    )


def list_tracker_user_ids(
    db: Session, activity_id: UUID, statuses: list[ParticipationStatus]
) -> list[UUID]:
    """[service][read] Người đang theo dõi một hoạt động ở các trạng thái cho trước (TRK-04).

    Đầu vào: db, activity_id, statuses.
    Đầu ra: list[UUID] (không lộ danh tính, chỉ id cho handler/thông báo).
    Cam kết: statuses rỗng → [].
    Lỗi: không có.
    Tác dụng: chỉ đọc.
    """
    if not statuses:
        return []
    return list(
        db.scalars(
            select(Participation.user_id).where(
                Participation.activity_id == activity_id,
                Participation.status.in_([s.value for s in statuses]),
            )
        )
    )


def add_evidence_note(
    db: Session, user_id: UUID, participation_id: UUID, kind: EvidenceKind, text: str
) -> None:
    """[service][write] Lưu minh chứng dạng ghi chú hoặc đường dẫn (P0).

    Đầu vào: db, user_id, participation_id, kind ("note" | "link"), text.
    Đầu ra: None.
    Cam kết: chỉ chủ sở hữu; chỉ khi Đã tham gia và hoạt động không hủy/hoãn;
             has_evidence = True; trạng thái không đổi (minh chứng là cờ).
    Lỗi: NotFoundError; ValidationError (chưa tham gia, hoạt động hủy/hoãn, nội dung sai,
         kind="file" → "đang phát triển").
    Tác dụng: INSERT evidence (flush).
    """
    row = _evidence_row(db, user_id, participation_id)
    evidence.save_note_or_link(db, row, user_id, EvidenceKind(kind), text)


def add_evidence_file(db: Session, user_id: UUID, participation_id: UUID, data: bytes) -> None:
    """[service][write] Lưu tệp minh chứng (ảnh JPEG/PNG/WebP hoặc PDF ≤ 5 MB) — P1, sau cờ.

    Đầu vào: db, user_id, participation_id, data (bytes tệp).
    Đầu ra: None.
    Cam kết: chỉ chủ sở hữu; chỉ khi Đã tham gia và hoạt động không hủy/hoãn; loại tệp theo
             nội dung; has_evidence = True; trạng thái không đổi; tệp không bao giờ gửi cho LLM.
    Lỗi: NotFoundError; ValidationError (chưa tham gia, hoạt động hủy/hoãn, cờ tắt,
         tệp trống/quá lớn/sai loại, quá 5 tệp).
    Tác dụng: ghi tệp, INSERT evidence (flush).
    """
    row = _evidence_row(db, user_id, participation_id)
    evidence.save_file(db, row, user_id, data)


def schedule_reminders_for(db: Session, participation_id: UUID) -> None:
    """[service][write] Tính lại toàn bộ nhắc nhở của một participation (dùng bởi handler/job).

    Đầu vào: db, participation_id.
    Đầu ra: None.
    Cam kết: idempotent (M4 chống trùng bằng dedupe key); trạng thái không còn hoạt động →
             chỉ hủy nhắc nhở chưa gửi.
    Lỗi: NotFoundError nếu participation không tồn tại.
    Tác dụng: gọi notifications.reconcile_reminders (trong transaction của caller).
    """
    row = db.get(Participation, participation_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise NotFoundError("Không tìm thấy hoạt động đang theo dõi.")
    activity = integrations.get_activity(db, row.activity_id, viewer_user_id=row.user_id)
    _apply_reminders(db, row, activity)
    _apply_calendar(db, row, activity)


def resync_calendar_for_activity(db: Session, activity: ActivityDTO) -> int:
    """[service][write] Đưa sự kiện lịch của mọi người planned/registered về đúng hoạt động này.

    Đầu vào: db, activity (đã lấy một lần).
    Đầu ra: số người đã đối soát.
    Cam kết: một query participation; không gọi Google; thay đổi tiêu đề/mô tả cũng đi qua.
    Lỗi: không có.
    Tác dụng: ghi hàng đợi đồng bộ của M7 (flush, không commit).
    """
    rows = db.scalars(
        select(Participation)
        .where(
            Participation.activity_id == activity.id,
            Participation.status.in_([s.value for s in CALENDAR_ACTIVE]),
        )
        .order_by(Participation.id)
    ).all()
    for row in rows:
        _apply_calendar(db, row, activity)
    return len(rows)


def resync_calendar_events(db: Session, user_id: UUID) -> int:
    """[service][write] Backfill: đưa mọi hoạt động planned/registered chưa kết thúc vào hàng đợi.

    Đầu vào: db, user_id.
    Đầu ra: số hoạt động đã đưa vào hàng đợi.
    Cam kết: bỏ hoạt động đã kết thúc; chưa rõ giờ kết thúc vẫn được đưa vào; một query
             participation + một lần lấy hoạt động theo lô.
    Lỗi: không có.
    Tác dụng: ghi hàng đợi đồng bộ của M7 (không commit).
    """
    rows = db.scalars(
        select(Participation).where(
            Participation.user_id == user_id,
            Participation.status.in_([s.value for s in CALENDAR_ACTIVE]),
        )
    ).all()
    if not rows:
        return 0
    by_id = {a.id: a for a in integrations.get_activities(db, [r.activity_id for r in rows])}
    now = timeutil.now()
    queued = 0
    for row in rows:
        activity = by_id.get(row.activity_id)
        if activity is None:
            continue
        end = timing.activity_end(activity)
        if end is not None and timing.as_utc(end) < now:
            continue
        _apply_calendar(db, row, activity)
        queued += 1
    return queued
