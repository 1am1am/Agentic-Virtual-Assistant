"""profile.service on SQLite: terms, profile CRUD, busy slots (authz), busy-interval merge, check_conflict."""

from datetime import date, datetime, time

import pytest

from app.contracts.common import Interval
from app.contracts.enums import (
    ActivityFormat,
    ActivityTag,
    BusySlotKind,
    ConflictStatus,
    IntervalKind,
)
from app.contracts.events import UserContextChanged
from app.contracts.profile import BusySlotCreate, ProfileUpdate
from app.core import events
from app.core.errors import NotFoundError, ValidationError
from app.models.profile import StudentProfile, Term
from app.models.tracker import Participation
from app.modules.profile import service
from tests import m8_fakes as fakes
from tests.m8_support import make_activity, make_session, queued_events, register, vn


def _weekly(weekday: int = 5, start: time = time(7), end: time = time(9), label: str = "CTDL"):
    return BusySlotCreate(
        kind=BusySlotKind.WEEKLY, weekday=weekday, start_time=start, end_time=end, label=label
    )


def test_current_term_is_created_once_when_not_seeded(env, db, clock) -> None:
    first = service.get_current_term(db)
    assert first.code == "2026-2027-HK1" and first.is_current
    assert first.start_date == date(2026, 9, 1)
    assert service.get_current_term(db).id == first.id


def test_ledger_switch_preserves_current_term_and_reuses_history(db, clock) -> None:
    current = service.get_current_term(db)
    past = service.get_or_create_term_by_period(db, "HK2", "2025-2026")
    summer = service.get_or_create_term_by_period(db, "HK3", "2025-2026")
    assert service.get_or_create_term_by_period(db, "HK2", "2025-2026").id == past.id
    assert service.get_current_term(db) == current
    assert not past.is_current and not summer.is_current
    assert past.end_date == date(2026, 6, 30)
    assert summer.start_date == date(2026, 7, 1)
    assert summer.name == "Học kỳ 3, năm học 2025–2026"
    assert service.parse_term_code(past.code) == ("HK2", "2025-2026")
    assert service.parse_term_code("custom", summer.start_date) == ("HK3", "2025-2026")
    joined = date(2026, 9, 1)
    assert service.list_academic_years(db, joined, joined, []) == ["2026-2027", "2027-2028"]
    assert service.list_academic_years(db, joined, date(2027, 8, 31), [past.id]) == [
        "2025-2026",
        "2026-2027",
        "2027-2028",
    ]
    assert service.list_academic_years(db, joined, date(2027, 9, 1), []) == [
        "2026-2027",
        "2027-2028",
        "2028-2029",
    ]
    with pytest.raises(ValidationError):
        service.get_or_create_term_by_period(db, "HK1", "2025-2027")
    with pytest.raises(ValidationError):
        service.get_or_create_term_by_period(db, "HK4", "2025-2026")


@pytest.mark.parametrize(
    ("cohort", "first"),
    [
        ("K23", 2023),
        ("2024", 2024),
        ("Khóa K24", 2024),
        ("Khoá 2024", 2024),
        ("K2028", 2026),
        (None, 2025),
        ("Khoa học", 2025),
        ("0001", 2025),
    ],
)
def test_ledger_intake_and_signup_fallback(env, db, clock, cohort, first) -> None:
    uid = env.user()
    service.update_profile(db, uid, ProfileUpdate(cohort=cohort))
    saved = service.get_or_create_term_by_period(db, "HK2", "2021-2022")
    years = service.list_academic_years(
        db, date(2026, 7, 1), date(2027, 8, 31), [saved.id], user_id=uid
    )
    assert years == ["2021-2022", *(f"{y}-{y + 1}" for y in range(first, 2028))]


def test_resolve_term_prefers_profile_choice(env, db, clock) -> None:
    user = env.user()
    other = Term(
        code="2025-2026-HK2",
        name="HK2",
        start_date=date(2026, 1, 16),
        end_date=date(2026, 6, 30),
        is_current=False,
    )
    db.add(other)
    db.flush()
    assert service.resolve_term(db, user).code == "2026-2027-HK1"
    service.update_profile(db, user, ProfileUpdate(current_term_id=other.id))
    assert service.resolve_term(db, user).id == other.id
    assert service.get_term_for(db, vn(2026, 3, 1)).id == other.id


def test_get_profile_creates_neutral_profile(env, db, clock) -> None:
    user = env.user()
    p = service.get_profile(db, user)
    assert p.preferred_campus_codes == [] and p.interest_tags == [] and not p.onboarding_completed


def test_update_profile_applies_only_set_fields_and_publishes(env, db, clock) -> None:
    user = env.user()
    service.update_profile(db, user, ProfileUpdate(faculty_code="cntt", cohort="K2024"))
    p = service.update_profile(
        db,
        user,
        ProfileUpdate(
            interest_tags=[ActivityTag.VOLUNTEER], preferred_formats=[ActivityFormat.ONLINE]
        ),
    )
    assert p.faculty_code == "cntt" and p.cohort == "K2024"
    assert p.interest_tags == [ActivityTag.VOLUNTEER]
    assert UserContextChanged(user_id=user, reason="profile") in [
        e.model_copy(update={"occurred_at": None}) for e in queued_events(db)
    ]
    cleared = service.update_profile(db, user, ProfileUpdate(cohort=None))
    assert cleared.cohort is None and cleared.faculty_code == "cntt"


def test_update_profile_rejects_unknown_codes(env, db, clock) -> None:
    user = env.user()
    with pytest.raises(ValidationError) as err:
        service.update_profile(
            db, user, ProfileUpdate(faculty_code="khong_co", preferred_campus_codes=["mars"])
        )
    assert set(err.value.details or {}) == {"faculty_code", "preferred_campus_codes"}


def test_busy_slot_crud_and_authorization(env, db, clock) -> None:
    alice, bob = env.user(), env.user()
    term = service.get_current_term(db)
    slot = service.add_busy_slot(db, alice, term.id, _weekly())
    assert [s.id for s in service.list_busy_slots(db, alice, term.id)] == [slot.id]
    assert service.list_busy_slots(db, bob, term.id) == []
    with pytest.raises(NotFoundError):
        service.delete_busy_slot(db, bob, slot.id)  # someone else's slot -> 404
    service.delete_busy_slot(db, alice, slot.id)
    assert service.list_busy_slots(db, alice, term.id) == []


def test_add_busy_slot_rejects_one_off_that_ended_but_keeps_ongoing(env, db, clock) -> None:
    user = env.user()
    term = service.get_current_term(db)  # frozen clock: 2026-11-18 09:00 (Vietnam time)

    def one_off(start: datetime, end: datetime) -> BusySlotCreate:
        return BusySlotCreate(kind=BusySlotKind.ONE_OFF, start_at=start, end_at=end)

    with pytest.raises(ValidationError) as err:
        service.add_busy_slot(db, user, term.id, one_off(vn(2026, 11, 17, 8), vn(2026, 11, 17, 10)))
    assert err.value.message_vi == "Lịch bận này đã kết thúc."
    assert service.list_busy_slots(db, user, term.id) == []
    service.add_busy_slot(db, user, term.id, one_off(vn(2026, 11, 18, 8), vn(2026, 11, 18, 10)))
    service.add_busy_slot(db, user, term.id, one_off(vn(2026, 11, 19, 8), vn(2026, 11, 19, 10)))
    assert len(service.list_busy_slots(db, user, term.id)) == 2


def test_busy_intervals_merge_all_sources(env, db, clock) -> None:
    user = env.user()
    term = service.get_current_term(db)
    service.add_busy_slot(db, user, term.id, _weekly(5, time(7), time(9), "CTDL"))  # Saturday
    service.add_busy_slot(
        db,
        user,
        term.id,
        BusySlotCreate(
            kind=BusySlotKind.ONE_OFF,
            start_at=vn(2026, 11, 21, 14),
            end_at=vn(2026, 11, 21, 16),
            label="Thi",
        ),
    )
    fakes.set_google_intervals(
        user,
        [Interval(start=vn(2026, 11, 21, 18), end=vn(2026, 11, 21, 19), kind=IntervalKind.GOOGLE)],
    )
    other = register(
        make_activity(
            title="Ngày hội X",
            start_at=vn(2026, 11, 21, 10),
            start_has_time=True,
            end_at=vn(2026, 11, 21, 12),
        )
    )
    db.add(
        Participation(
            user_id=user,
            activity_id=other.id,
            term_id=term.id,
            status="planned",
            role="participant",
            selected_session_ids=[],
            has_evidence=False,
            status_history=[],
        )
    )
    db.flush()
    out = service.get_busy_intervals(db, user, vn(2026, 11, 21), vn(2026, 11, 22))
    assert [(i.kind, i.label) for i in out] == [
        (IntervalKind.CLASS, "CTDL"),
        (IntervalKind.ACTIVITY, "Ngày hội X"),
        (IntervalKind.BUSY, "Thi"),
        (IntervalKind.GOOGLE, None),
    ]
    # the activity being checked is excluded from "other activities"
    excluded = service.get_busy_intervals(
        db, user, vn(2026, 11, 21), vn(2026, 11, 22), exclude_activity=other
    )
    assert IntervalKind.ACTIVITY not in [i.kind for i in excluded]


def test_check_conflict_adds_no_google_note_and_excludes_self(env, db, clock) -> None:
    user = env.user()
    term = service.get_current_term(db)
    service.add_busy_slot(db, user, term.id, _weekly(5, time(7), time(9), "CTDL"))
    s1 = make_activity(
        title="Hiến máu",
        start_at=vn(2026, 11, 21, 7, 30),
        start_has_time=True,
        end_at=vn(2026, 11, 21, 11),
    )
    r = service.check_conflict(db, user, s1)
    assert r.status == ConflictStatus.CONFLICT
    assert r.message_vi.endswith("(chưa có lịch Google)")
    # user added S1 itself to Google Calendar: no self-conflict (ADR-12)
    user2 = env.user()
    fakes.set_google_intervals(
        user2,
        [
            Interval(
                start=vn(2026, 11, 21, 7, 30), end=vn(2026, 11, 21, 11), kind=IntervalKind.GOOGLE
            )
        ],
    )
    r2 = service.check_conflict(db, user2, s1)
    assert r2.status == ConflictStatus.NO_CONFLICT
    assert "chưa có lịch Google" not in r2.message_vi


def test_check_conflict_unknown_time_skips_db(env, db, clock) -> None:
    user = env.user()
    act = make_activity(sessions=[make_session(None)])
    assert service.check_conflict(db, user, act).status == ConflictStatus.UNKNOWN


def test_onboarding_completion_is_idempotent(env, db, clock) -> None:
    user = env.user()
    assert service.complete_onboarding(db, user).onboarding_completed
    assert service.complete_onboarding(db, user).onboarding_completed


def test_complete_onboarding_creates_profile_and_publishes_once(env, db, clock) -> None:
    user = env.user()
    assert db.get(StudentProfile, user) is None  # no profile row yet
    first = service.complete_onboarding(db, user)
    assert first.onboarding_completed and first.faculty_code is None
    published = [e for e in queued_events(db) if isinstance(e, UserContextChanged)]
    assert [(e.user_id, e.reason) for e in published] == [(user, "profile")]
    service.complete_onboarding(db, user)  # second call: nothing new queued
    again = [e for e in queued_events(db) if isinstance(e, UserContextChanged)]
    assert len(again) == 1
    assert service.get_profile(db, user).onboarding_completed


def test_events_dispatched_after_commit_only(env, clock) -> None:
    seen: list[UserContextChanged] = []
    events.subscribe(UserContextChanged, seen.append)
    try:
        user = env.user()
        with env.session() as s:
            service.update_profile(s, user, ProfileUpdate(cohort="K2025"))
            s.rollback()
        assert seen == []
        with env.session() as s:
            service.update_profile(s, user, ProfileUpdate(cohort="K2025"))
            s.commit()
        assert [e.reason for e in seen] == ["profile"]
        assert seen[0].occurred_at is not None
    finally:
        events.clear_subscribers()
