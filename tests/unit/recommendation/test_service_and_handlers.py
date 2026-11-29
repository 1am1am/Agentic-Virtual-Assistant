"""Unit tests for recommendation service caching, hide/not-interested DB persistence, explain_for_user, and event handlers."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.contracts.enums import ActivityTag, ConflictStatus, ParticipantRole, ParticipationStatus
from app.contracts.events import ActivityMerged, UserContextChanged
from app.contracts.profile import ConflictResult
from app.contracts.recommendation import RecommendationFilters
from app.models.profile import Term
from app.models.recommendation import HiddenActivity
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service
from app.modules.drl import service as drl_service
from app.modules.profile import service as profile_service
from app.modules.recommendation import handlers, service
from app.modules.tracker import service as tracker_service
from app.modules.verification import service as verification_service
from tests.unit.recommendation.conftest import (
    Clock,
    RecEnv,
    make_activity,
    make_evaluation,
    make_profile,
    make_summary,
    vn,
)


def _setup_service_mocks(monkeypatch: pytest.MonkeyPatch, env: RecEnv) -> tuple[uuid.UUID, dict]:
    uid = env.user()
    aid = env.seed_activity_id()
    act = make_activity(id=aid, title="Hội thảo Cache", tags=[ActivityTag.CAREER])
    ev = make_evaluation(aid, points_min=4.0)
    with env.session() as db:
        term = Term(
            code="HK1-2627",
            name="HK1 26-27",
            start_date=vn(2026, 9, 1).date(),
            end_date=vn(2027, 1, 31).date(),
            is_current=True,
        )
        db.add(term)
        db.commit()
        term_id = term.id

    state = {
        "calls": 0,
        "profile": make_profile(uid, interest_tags=[ActivityTag.CAREER, ActivityTag.SPORTS]),
        "summary": make_summary(uid, term_id),
        "activity": act,
    }

    def _list_candidates(db, now):
        state["calls"] += 1
        return [state["activity"]]

    monkeypatch.setattr(profile_service, "get_profile", lambda db, user_id: state["profile"])
    monkeypatch.setattr(
        profile_service,
        "resolve_term",
        lambda db, user_id: type("T", (), {"id": term_id})(),
    )
    monkeypatch.setattr(
        profile_service,
        "update_profile",
        lambda db, user_id, upd: state["profile"].model_copy(
            update={"interest_tags": upd.interest_tags}
        ),
    )
    monkeypatch.setattr(drl_service, "get_score_summary", lambda db, user_id, tid: state["summary"])
    monkeypatch.setattr(drl_service, "get_current_evaluations", lambda db, ids: {aid: ev})
    monkeypatch.setattr(catalog_service, "list_recommendable_activities", _list_candidates)
    monkeypatch.setattr(
        catalog_service,
        "get_activity",
        lambda db, activity_id, viewer_user_id=None: state["activity"],
    )
    monkeypatch.setattr(
        tracker_service, "list_participations", lambda db, user_id, statuses=None: []
    )
    monkeypatch.setattr(
        tracker_service, "get_participation_for_activity", lambda db, user_id, activity_id: None
    )
    monkeypatch.setattr(verification_service, "list_reported_activity_ids", lambda db, ids: [])
    monkeypatch.setattr(calendar_service, "get_connection", lambda db, user_id: None)
    return uid, state


def test_cache_60s_ttl_and_user_context_changed_invalidation(
    rec_env: RecEnv, rec_clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid, state = _setup_service_mocks(monkeypatch, rec_env)
    with rec_env.session() as db:
        service.get_recommendations(db, uid)
        assert state["calls"] == 1
        rec_clock.set(rec_clock() + timedelta(seconds=30))
        service.get_recommendations(db, uid)
        assert state["calls"] == 1  # cached within 60 s

        # Different filters use separate cache entry
        service.get_recommendations(db, uid, RecommendationFilters(limit=5))
        assert state["calls"] == 2

        # UserContextChanged clears cache for uid immediately
        handlers.on_user_context_changed(UserContextChanged(user_id=uid, reason="calendar"))
        service.get_recommendations(db, uid)
        assert state["calls"] == 3

        # Expiry after > 60 s recomputes automatically
        rec_clock.set(rec_clock() + timedelta(seconds=61))
        service.get_recommendations(db, uid)
        assert state["calls"] == 4


def test_hide_is_idempotent_and_activity_merged_moves_rows_idempotently(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid_a = rec_env.user()
    uid_b = rec_env.user()
    from_id = rec_env.seed_activity_id()
    into_id = rec_env.seed_activity_id()
    actor_id = rec_env.user()

    monkeypatch.setattr(
        catalog_service,
        "get_activity",
        lambda db, activity_id, viewer_user_id=None: make_activity(id=activity_id),
    )

    with rec_env.session() as db:
        service.hide_activity(db, uid_a, from_id)
        service.hide_activity(db, uid_a, from_id)  # duplicate hide is idempotent
        # User B hid both source and target before merge
        db.add(HiddenActivity(user_id=uid_b, activity_id=from_id))
        db.add(HiddenActivity(user_id=uid_b, activity_id=into_id))
        db.commit()

    with rec_env.session() as db:
        moved = handlers.handle_activity_merged(
            db,
            ActivityMerged(
                from_activity_id=from_id, into_activity_id=into_id, actor_user_id=actor_id
            ),
        )
        db.commit()
        assert moved == 1  # uid_a moved, uid_b already had target
        rows = db.execute(select(HiddenActivity.user_id, HiddenActivity.activity_id)).all()
        assert set(rows) == {(uid_a, into_id), (uid_b, into_id)}

        # Second delivery is a no-op
        assert (
            handlers.handle_activity_merged(
                db,
                ActivityMerged(
                    from_activity_id=from_id, into_activity_id=into_id, actor_user_id=actor_id
                ),
            )
            == 0
        )


def test_mark_not_interested_and_explain_for_user(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid, state = _setup_service_mocks(monkeypatch, rec_env)
    aid = state["activity"].id

    # Stub check_conflict to confirm selected sessions pass through from tracker
    seen_selection: list[list[uuid.UUID] | None] = []
    sel_id = uuid.uuid4()

    monkeypatch.setattr(
        tracker_service,
        "get_participation_for_activity",
        lambda db, user_id, activity_id: type(
            "Part",
            (),
            {
                "selected_session_ids": [sel_id],
                "role": ParticipantRole.PARTICIPANT,
                "status": ParticipationStatus.PLANNED,
            },
        )(),
    )

    def _check_conflict(db, user_id, activity, selected_session_ids=None):
        seen_selection.append(selected_session_ids)
        return ConflictResult(
            status=ConflictStatus.NO_CONFLICT,
            feasible_session_ids=[],
            conflicting_session_ids=[],
            conflicts_with=[],
            message_vi="Không trùng lịch",
        )

    monkeypatch.setattr(profile_service, "check_conflict", _check_conflict)

    with rec_env.session() as db:
        item = service.explain_for_user(db, uid, aid)
        assert item is not None
        assert seen_selection == [[sel_id]]
        assert 2 <= len(item.reasons_vi) <= 4

        updated = service.mark_not_interested(db, uid, ActivityTag.SPORTS)
        assert updated.interest_tags == [ActivityTag.CAREER]


def test_explain_for_user_returns_none_when_activity_missing(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = rec_env.user()
    from app.core.errors import NotFoundError

    monkeypatch.setattr(
        catalog_service,
        "get_activity",
        lambda db, aid, viewer_user_id=None: (_ for _ in ()).throw(NotFoundError("Không thấy")),
    )
    with rec_env.session() as db:
        assert service.explain_for_user(db, uid, uuid.uuid4()) is None
