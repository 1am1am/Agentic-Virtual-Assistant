"""scripts/seed_demo.py --activities on a throwaway PostgreSQL database with the real catalog runtime.

Owner: M3 | Layer: test
`create_app()` (the `app` fixture) binds M6's catalog runtime, as `_run_activities` does in the script.
LLM_MODE=fake: embeddings are the gateway's fake vectors; no Gemini call.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityStatus
from app.core import timeutil
from app.core.errors import ValidationError
from app.models.catalog import Activity
from app.modules.drl import handlers as drl_handlers
from app.modules.tracker import handlers as tracker_handlers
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
) -> None:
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
