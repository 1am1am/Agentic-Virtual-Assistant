"""Tests of the shared test helpers in tests/conftest.py and the JSON fixtures (T3.4).

Owner: M3 | Layer: test
Spec: docs/planning/03_Integration_and_Testing.md §3-§4, docs/modules/M03 §5.
Fixture data is synthetic: no real student, no real calendar data (IO-60).
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    OverallBasis,
    ParticipantRole,
    ValueSource,
)
from app.core import timeutil

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_NOW = datetime(2026, 11, 12, 2, 0, tzinfo=UTC)  # 09:00 Asia/Ho_Chi_Minh
FACULTIES = set(
    yaml.safe_load((REPO_ROOT / "data/vocab/faculties.yaml").read_text(encoding="utf-8"))
)
CAMPUSES = set(yaml.safe_load((REPO_ROOT / "data/vocab/campuses.yaml").read_text(encoding="utf-8")))

REQUIRED_CASES = {
    "single_offline",
    "online",
    "hybrid",
    "multi_session_all",
    "multi_session_any_one",
    "unknown_time",
    "unknown_date",
    "past",
    "cancelled",
    "pending_confirmation",
    "explicit_points",
    "estimated",
    "unknown_basis",
    "faculty_restricted",
    "user_confirmed_fields",
}


# --- freeze_now ----------------------------------------------------------------------------


def test_freeze_now_defaults_to_the_planning_moment(freeze_now) -> None:
    assert freeze_now() == DEFAULT_NOW
    assert timeutil.now() == DEFAULT_NOW


def test_freeze_now_accepts_an_iso_moment(freeze_now) -> None:
    moment = freeze_now("2026-12-01T20:30:00+07:00")
    assert moment == datetime(2026, 12, 1, 13, 30, tzinfo=UTC)
    assert timeutil.now() == moment


def test_freeze_now_rejects_a_naive_moment(freeze_now) -> None:
    with pytest.raises(ValueError, match="timezone"):
        freeze_now("2026-11-12T09:00:00")


def test_clock_is_real_without_the_fixture() -> None:
    assert abs(timeutil.now() - datetime.now(UTC)) < timedelta(minutes=1)


# --- users.json ----------------------------------------------------------------------------


def test_six_synthetic_users(fixture_users) -> None:
    assert list(fixture_users) == ["sv1", "sv2", "sv3", "sv4", "sv5", "sv6"]
    users = list(fixture_users.values())
    assert len({u.user.id for u in users}) == 6
    assert len({u.user.email for u in users}) == 6
    assert all(u.user.email.endswith("@example.com") for u in users)  # never a real address


def test_user_profiles_are_consistent(fixture_users) -> None:
    for user in fixture_users.values():
        assert user.profile.user_id == user.user.id
        assert user.profile.faculty_code is None or user.profile.faculty_code in FACULTIES
        assert set(user.profile.preferred_campus_codes) <= CAMPUSES


def test_user_personas_cover_the_planned_cases(fixture_users) -> None:
    users = list(fixture_users.values())
    assert len({u.profile.faculty_code for u in users if u.profile.faculty_code}) >= 4
    assert any(u.calendar_connected for u in users)
    assert any(not u.profile.onboarding_completed for u in users)
    assert any(u.profile.faculty_code is None for u in users)
    assert all(u.persona for u in users)


# --- activities.json -----------------------------------------------------------------------


def test_activity_cases_are_unique_and_cover_the_plan(fixture_activities) -> None:
    assert len(fixture_activities) >= 25
    assert set(fixture_activities) >= REQUIRED_CASES
    assert len({a.id for a in fixture_activities.values()}) == len(fixture_activities)


def test_activity_cases_match_their_names(fixture_activities) -> None:
    a = fixture_activities
    assert a["online"].format == ActivityFormat.ONLINE and a["online"].online_platform
    assert a["hybrid"].format == ActivityFormat.HYBRID
    assert len(a["multi_session_all"].sessions) >= 2
    assert a["multi_session_all"].attendance_requirement == AttendanceRequirement.ALL_SESSIONS
    assert (
        a["multi_session_any_one"].attendance_requirement == AttendanceRequirement.ANY_ONE_SESSION
    )
    assert a["unknown_time"].start_at is not None and not a["unknown_time"].start_has_time
    assert a["unknown_date"].start_at is None
    assert a["cancelled"].status == ActivityStatus.CANCELLED
    assert a["pending_confirmation"].status == ActivityStatus.PENDING_CONFIRMATION
    assert a["pending_confirmation"].uncertain_fields
    assert a["explicit_points"].overall_basis == OverallBasis.EXPLICIT
    assert a["explicit_points"].explicit_drl[0].points_max is not None
    assert (
        a["estimated"].overall_basis == OverallBasis.ESTIMATED and not a["estimated"].explicit_drl
    )
    assert a["unknown_basis"].overall_basis == OverallBasis.UNKNOWN
    assert a["faculty_restricted"].eligibility.faculty_codes
    assert ValueSource.USER in a["user_confirmed_fields"].field_sources.values()
    assert a["user_confirmed_fields"].confirmed_by is not None


def test_activity_dates_fit_the_frozen_moment(fixture_activities) -> None:
    past = fixture_activities["past"]
    assert past.end_at is not None and past.end_at < DEFAULT_NOW
    for case, activity in fixture_activities.items():
        if case != "past" and activity.start_at is not None and case != "registration_closed":
            assert activity.start_at > DEFAULT_NOW, case


def test_activity_codes_come_from_the_vocabularies(fixture_activities) -> None:
    for case, activity in fixture_activities.items():
        assert activity.campus_code is None or activity.campus_code in CAMPUSES, case
        assert set(activity.eligibility.faculty_codes) <= FACULTIES, case
        for session in activity.sessions:
            assert (
                session.start_at is None
                or activity.start_at is None
                or session.start_at >= activity.start_at
            )


def test_roles_and_creators_are_known(fixture_activities, fixture_users) -> None:
    user_ids = {u.user.id for u in fixture_users.values()}
    for case, activity in fixture_activities.items():
        assert activity.created_by is None or activity.created_by in user_ids, case
        assert activity.confirmed_by is None or activity.confirmed_by in user_ids, case
    assert ParticipantRole.VOLUNTEER in fixture_activities["volunteer"].roles_offered
