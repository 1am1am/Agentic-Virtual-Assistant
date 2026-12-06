"""scripts/seed_demo.py --activities on a throwaway PostgreSQL database with the real catalog runtime.

Owner: M3 | Layer: test
`create_app()` (the `app` fixture) binds M6's catalog runtime, as `_run_activities` does in the script.
LLM_MODE=fake: embeddings are the gateway's fake vectors; no Gemini call.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityStatus, ParticipationStatus
from app.contracts.tracker import TransitionRequest
from app.core import timeutil
from app.core.errors import ValidationError
from app.models.catalog import Activity
from app.models.platform import User
from app.models.tracker import Participation
from app.modules.catalog import service as catalog_service
from app.modules.drl import handlers as drl_handlers
from app.modules.profile import service as profile_service
from app.modules.tracker import handlers as tracker_handlers
from app.modules.tracker import service as tracker_service
from app.modules.verification import handlers as verification_handlers
from scripts import seed_demo

TODAY = date(2026, 12, 1)
SV2 = "sv2@campusquest.test"


@pytest.fixture
def handlers_on_test_db(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After-commit handlers (ĐRL evaluation, tracker, verification) use the throwaway database,
    never the one in .env (docs/notes/decisions.md, T1.4 part 2)."""
    for module in (drl_handlers, tracker_handlers, verification_handlers):
        monkeypatch.setattr(module, "get_session_factory", lambda: session_factory)


@pytest.fixture
def seeded_env(app: FastAPI, fake_llm: None, handlers_on_test_db: None) -> FastAPI:
    """The real app (catalog runtime bound) with the fake LLM gateway."""
    return app


def run_seed(session_factory: sessionmaker[Session]) -> seed_demo.ActivitiesReport:
    with session_factory() as db:
        report = seed_demo.seed_activities(db, seed_demo.load_seed_activities(), today=TODAY)
        db.commit()
    return report


def test_activities_are_published_as_sv2_upcoming_and_once(
    seeded_env: FastAPI,
    make_user: Callable[..., UUID],
    session_factory: sessionmaker[Session],
) -> None:
    sv2 = make_user(SV2)
    items = seed_demo.load_seed_activities()

    first = run_seed(session_factory)
    assert first.created == tuple(i.key for i in items)
    assert first.pending == () and first.existing == ()

    with session_factory() as db:
        rows = {a.title: a for a in db.scalars(select(Activity))}
    assert len(rows) == len(items)
    for item in items:
        row = rows[item.title]
        assert row.status == ActivityStatus.PUBLISHED
        assert row.created_by == sv2
        local_start = timeutil.to_local(row.start_at)
        assert local_start.date() == TODAY + timedelta(days=item.day_offset)
        assert local_start.strftime("%H:%M") == item.start.strftime("%H:%M")
        assert len(row.explicit_drl or []) == len(item.explicit_drl)

    # A second run (rehearsal after rehearsal) adds nothing.
    second = run_seed(session_factory)
    assert second.created == () and second.existing == first.created
    with session_factory() as db:
        assert len(list(db.scalars(select(Activity.id)))) == len(items)


def test_seeded_activities_are_in_the_catalog_for_other_students(
    seeded_env: FastAPI,
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
    freeze_now: Callable[..., datetime],
) -> None:
    freeze_now("2026-12-01T10:00:00+07:00")
    make_user(SV2)
    run_seed(session_factory)
    make_user("sv1@campusquest.test")
    page = login_as("sv1@campusquest.test").get(
        "/activities", params={"text": "GeoComply", "date_from": "", "date_to": ""}
    )
    assert page.status_code == 200
    assert "Tham quan công ty GeoComply" in page.text


def test_without_the_base_seed_the_script_says_what_to_run(
    seeded_env: FastAPI, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as db, pytest.raises(ValidationError) as caught:
        seed_demo.seed_activities(db, seed_demo.load_seed_activities(), today=TODAY)
    assert "--base" in caught.value.message_vi


def test_the_command_line_binds_the_app_and_prints_the_report(
    fake_llm: None,
    handlers_on_test_db: None,
    make_user: Callable[..., UUID],
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`python -m scripts.seed_demo --activities`: create_app() inside, then seed and commit."""
    monkeypatch.setattr(seed_demo, "get_session_factory", lambda: session_factory)
    make_user(SV2)
    assert seed_demo.main(["--activities"]) == 0
    out = capsys.readouterr().out
    assert f"Hoạt động mới đã đăng: {len(seed_demo.load_seed_activities())}" in out
    assert seed_demo.main(["--activities"]) == 0
    assert "Hoạt động mới đã đăng: 0" in capsys.readouterr().out


# --- demo part 8: an activity that happened yesterday, planned by sv1 ---------------------------

SV1 = "sv1@campusquest.test"
VNG = "Tham quan công ty VNG"


def activity_id_titled(session_factory: sessionmaker[Session], title: str) -> UUID:
    with session_factory() as db:
        found = db.scalar(select(Activity.id).where(Activity.title == title))
    assert found is not None
    return found


def test_the_past_activity_is_planned_for_sv1_and_can_be_marked_attended(
    seeded_env: FastAPI,
    make_user: Callable[..., UUID],
    session_factory: sessionmaker[Session],
    freeze_now: Callable[..., datetime],
) -> None:
    """Demo part 8 needs an activity whose start has passed on sv1's tracker as "planned"."""
    make_user(SV2)
    sv1 = make_user(SV1)
    report = run_seed(session_factory)
    assert report.planned == ("vng-visit-yesterday (sv1)",)

    vng = activity_id_titled(session_factory, VNG)
    with session_factory() as db:
        row = db.get(Activity, vng)
        participation = tracker_service.get_participation_for_activity(db, sv1, vng)
    assert row is not None and timeutil.to_local(row.start_at).date() == TODAY - timedelta(days=1)
    assert participation is not None and participation.status == ParticipationStatus.PLANNED

    # On the demo day (the seed day) the start has passed: "Đã tham gia" is allowed.
    freeze_now("2026-12-01T10:00:00+07:00")
    with session_factory() as db:
        attended = tracker_service.transition(
            db, sv1, participation.id, TransitionRequest(to_status=ParticipationStatus.ATTENDED)
        )
        db.commit()
    assert attended.status == ParticipationStatus.ATTENDED

    # A second run plans nothing twice and keeps sv1's progress.
    again = run_seed(session_factory)
    assert again.created == () and again.planned == ("vng-visit-yesterday (sv1)",)
    with session_factory() as db:
        kept = tracker_service.get_participation_for_activity(db, sv1, vng)
    assert kept is not None and kept.status == ParticipationStatus.ATTENDED


# --- --reset-demo -----------------------------------------------------------------------------


def test_reset_demo_removes_what_the_demo_accounts_made_and_keeps_the_accounts(
    seeded_env: FastAPI,
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    session_factory: sessionmaker[Session],
) -> None:
    """Between rehearsals: demo content and personal data go, accounts and passwords stay, other
    users' activities stay, and seeding again gives the same start."""
    ids = {key: make_user(f"{key}@campusquest.test") for key in ("sv1", "sv2", "sv3", "sv4")}
    outsider = make_user("someone.else@example.com")
    with session_factory() as db:
        catalog_service.create_manual_activity(
            db,
            outsider,
            None,
            ActivityEdit(
                title="Hoạt động của người khác",
                format="offline",
                start_at=seed_demo.local_moment(TODAY + timedelta(days=5), time(8, 0)),
                start_has_time=True,
            ),
        )
        db.commit()
    first = run_seed(session_factory)
    items = seed_demo.load_seed_activities()
    assert len(first.created) == len(items)

    with session_factory() as db:
        report = seed_demo.reset_demo(db)
        db.commit()
    assert report.accounts == ("sv1", "sv2", "sv3", "sv4") and report.missing == ()
    assert report.activities == len(items)

    with session_factory() as db:
        titles = set(db.scalars(select(Activity.title)))
        participations = list(db.scalars(select(Participation.id)))
        users = {u.email: u.id for u in db.scalars(select(User))}
        sv1_profile = profile_service.get_profile(db, ids["sv1"])
    assert titles == {"Hoạt động của người khác"}
    assert participations == []
    for key, user_id in ids.items():
        assert users[f"{key}@campusquest.test"] == user_id  # same id: old links keep working
    assert sv1_profile.onboarding_completed  # like --base: sv1 is the onboarded persona
    assert login_as(SV1).get("/tracker").status_code == 200  # same password

    again = run_seed(session_factory)
    assert len(again.created) == len(items) and again.existing == ()


def test_reset_demo_on_the_command_line_needs_the_word_or_yes(
    fake_llm: None,
    handlers_on_test_db: None,
    make_user: Callable[..., UUID],
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(seed_demo, "get_session_factory", lambda: session_factory)
    make_user(SV2)
    assert seed_demo.main(["--reset-demo"], confirm=lambda _: "no") == 1
    assert seed_demo.main(["--reset-demo"], confirm=lambda _: "RESET") == 0
    out = capsys.readouterr().out
    assert "Tài khoản đã đặt lại (giữ mật khẩu): sv2" in out
    assert seed_demo.main(["--reset-demo", "--yes"]) == 0
