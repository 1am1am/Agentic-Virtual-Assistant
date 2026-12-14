"""Route tests (/, /recommendations, hide/not-interested, /partials/for-me), XSS, privacy & T7.8 1,000-activity p95 benchmark."""

from __future__ import annotations

import gc
import math
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityFormat, ActivityTag, DRLBasis, ParticipantRole
from app.core.deps import csrf_protect, get_db, require_user
from app.core.templating import templates
from app.llm import gateway as llm_gateway
from app.main import create_app
from app.models.profile import Term
from app.modules.calendar import service as calendar_service
from app.modules.catalog import service as catalog_service
from app.modules.drl import regulation as drl_regulation
from app.modules.drl import service as drl_service
from app.modules.profile import service as profile_service
from app.modules.recommendation import service
from app.modules.tracker import service as tracker_service
from app.modules.verification import service as verification_service
from tests.unit.recommendation.conftest import (
    RecEnv,
    make_activity,
    make_evaluation,
    make_profile,
    make_regulation,
    make_summary,
    vn,
)

HTMX = {"HX-Request": "true"}


def _percentile(sorted_values: list[float], pct: float) -> float:
    idx = max(0, min(len(sorted_values) - 1, math.ceil(pct * len(sorted_values)) - 1))
    return sorted_values[idx]


def _make_web_client(
    rec_env: RecEnv,
    uid: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    user = CurrentUser(id=uid, email="sv@example.com", display_name="Sinh viên")
    app = create_app(Settings(_env_file=None, secret_key="w" * 32))

    def _db() -> Iterator:
        session = rec_env.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[csrf_protect] = lambda: None
    monkeypatch.setitem(templates.env.globals, "regulation_footer", lambda: None)
    with TestClient(app, follow_redirects=False) as client:
        yield client


def test_recommendation_routes_render_escape_xss_and_hide_persists(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = rec_env.user()
    with rec_env.session() as db:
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

    aid_xss = rec_env.seed_activity_id()
    aid_ok = rec_env.seed_activity_id()
    act_xss = make_activity(
        id=aid_xss,
        title="<script>alert(1)</script> Hội thảo XSS",
        location_text="Chùa Kỳ Quang 2, Gò Vấp <script>alert(3)</script>",
        campus_code=None,
        organizer="<img src=x onerror=alert(2)>",
        tags=[ActivityTag.CAREER],
        start_at=vn(2026, 11, 29, 19, 0),
        end_at=vn(2026, 11, 29, 21, 0),
    )
    act_ok = make_activity(
        id=aid_ok,
        title="Workshop Kỹ năng Hợp lệ",
        location_text=" ",
        online_platform="Microsoft Teams",
        roles_offered=[ParticipantRole.VOLUNTEER],
        format=ActivityFormat.ONLINE,
        campus_code="online",
        tags=[ActivityTag.WORKSHOP_SKILLS],
        start_at=vn(2026, 11, 25, 19, 0),
        end_at=vn(2026, 11, 25, 21, 0),
    )
    volunteer = make_evaluation(aid_ok, basis=DRLBasis.ESTIMATED, points_min=5, points_max=15)
    evals = {
        aid_xss: make_evaluation(aid_xss, points_min=4.0),
        aid_ok: volunteer.model_copy(
            update={
                "options": [
                    volunteer.options[0].model_copy(
                        update={"role_condition": ParticipantRole.VOLUNTEER}
                    )
                ]
            }
        ),
    }
    state = {
        "profile": make_profile(
            uid,
            interest_tags=[ActivityTag.CAREER, ActivityTag.WORKSHOP_SKILLS],
            onboarding_completed=True,
        )
    }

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
            update={"interest_tags": list(upd.interest_tags or [])}
        ),
    )
    monkeypatch.setattr(
        drl_service, "get_score_summary", lambda db, user_id, tid: make_summary(uid, term_id)
    )
    monkeypatch.setattr(drl_regulation, "get_active_regulation", lambda db: make_regulation())
    monkeypatch.setattr(drl_service, "get_current_evaluations", lambda db, ids: evals)
    monkeypatch.setattr(
        catalog_service, "list_recommendable_activities", lambda db, now: [act_xss, act_ok]
    )
    activities = {aid_xss: act_xss, aid_ok: act_ok}
    monkeypatch.setattr(
        catalog_service, "get_activities", lambda db, ids: [activities[aid] for aid in ids]
    )
    monkeypatch.setattr(
        catalog_service,
        "get_activity",
        lambda db, aid, viewer_user_id=None: {aid_xss: act_xss, aid_ok: act_ok}[aid],
    )
    monkeypatch.setattr(
        tracker_service, "list_participations", lambda db, user_id, statuses=None: []
    )
    monkeypatch.setattr(
        tracker_service, "get_participation_for_activity", lambda db, user_id, aid: None
    )
    monkeypatch.setattr(verification_service, "list_reported_activity_ids", lambda db, ids: [])
    monkeypatch.setattr(calendar_service, "get_connection", lambda db, user_id: None)
    monkeypatch.setattr(calendar_service, "busy_snapshot_covers", lambda *args: True)

    for client in _make_web_client(rec_env, uid, monkeypatch):
        home = client.get("/")
        assert home.status_code == 200
        assert "Trang chủ" in home.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in home.text
        assert "<script>alert(1)</script>" not in home.text

        # The M6 candidate query already supplies the venue, including off-campus addresses.
        with monkeypatch.context() as check:
            check.setattr(
                catalog_service,
                "get_activities",
                lambda *_args: pytest.fail("Unexpected second catalog lookup for venues"),
            )
            rec_page = client.get("/recommendations")
        assert rec_page.status_code == 200
        assert "Kết nối Google Calendar để kiểm tra trùng lịch chính xác hơn" in rec_page.text
        assert "<script>alert(1)</script>" not in rec_page.text
        assert "Chùa Kỳ Quang 2, Gò Vấp &lt;script&gt;alert(3)&lt;/script&gt;" in rec_page.text
        assert "Microsoft Teams" in rec_page.text
        assert "Chưa rõ địa điểm" not in rec_page.text
        cached = client.get("/recommendations")
        assert "Chùa Kỳ Quang 2, Gò Vấp" in cached.text
        assert "<script>alert(3)</script>" not in cached.text
        assert rec_page.text.count('class="cq-role-award"') == 1
        assert "Ước tính 5–15 ĐRL" in " ".join(rec_page.text.split())
        assert "Khi tham gia với vai trò tình nguyện viên" in rec_page.text
        assert "+5–15 điểm" not in rec_page.text

        with monkeypatch.context() as fallback:
            no_address = act_xss.model_copy(update={"location_text": None})
            campus_only = act_ok.model_copy(
                update={"campus_code": "nvc", "location_text": None, "online_platform": None}
            )
            fallback.setattr(
                catalog_service,
                "list_recommendable_activities",
                lambda db, now: [no_address, campus_only],
            )
            service._clear_cache()
            fallback_page = client.get("/recommendations")
            assert "Cơ sở Nguyễn Văn Cừ" in fallback_page.text
            assert "Chưa rõ địa điểm" in fallback_page.text
            service._clear_cache()

        # Filter by ONLINE keeps Workshop Kỹ năng Hợp lệ only
        filtered = client.get("/recommendations?formats=online")
        assert filtered.status_code == 200
        assert "Workshop Kỹ năng Hợp lệ" in filtered.text
        assert "Hội thảo XSS" not in filtered.text

        for params in (
            {"q": "ky nang"},
            {"topic": "academic"},
            {"campus": "online"},
            {"period": "week"},
        ):
            filtered = client.get("/recommendations", params=params)
            assert filtered.status_code == 200
            assert "Workshop Kỹ năng Hợp lệ" in filtered.text
            assert "Hội thảo XSS" not in filtered.text, params

        partial = client.get(f"/partials/for-me/{aid_ok}", headers=HTMX)
        assert partial.status_code == 200
        assert "<html" not in partial.text
        assert "Điều kiện tham gia" in partial.text
        assert "for-me-conflict" not in partial.text

        # Hide via HTMX returns empty fragment 200
        hide_htmx = client.post(
            "/recommendations/hide", data={"activity_id": str(aid_xss)}, headers=HTMX
        )
        assert hide_htmx.status_code == 200
        assert hide_htmx.text == ""
        assert "Hội thảo XSS" not in client.get("/recommendations").text

        # Not interested via HTMX returns HX-Redirect
        ni = client.post(
            "/recommendations/not-interested",
            data={"tag": ActivityTag.CAREER.value},
            headers=HTMX,
        )
        assert ni.status_code == 200
        assert ni.headers["HX-Redirect"] == "/recommendations"


def test_t7_8_recommendation_1000_activities_p95_under_2s_and_no_llm_calls(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T7.8 benchmark + privacy: rank 1,000 activities with cache cold; p95 <= 2.0 s and 0 LLM calls."""
    uid = rec_env.user()
    with rec_env.session() as db:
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

    profile = make_profile(uid, interest_tags=[ActivityTag.CAREER, ActivityTag.VOLUNTEER])
    summary = make_summary(uid, term_id)

    base_start = vn(2026, 11, 22, 8, 0)
    activities = []
    evaluations = {}
    tags_cycle = [
        ActivityTag.CAREER,
        ActivityTag.VOLUNTEER,
        ActivityTag.SPORTS,
        ActivityTag.ENVIRONMENT,
    ]
    for idx in range(1000):
        aid = uuid.uuid4()
        start = base_start + timedelta(hours=(idx % 240))
        act = make_activity(
            id=aid,
            title=f"Hoạt động {idx}",
            campus_code="nvc" if idx % 3 else "linh_trung",
            format=ActivityFormat.ONLINE if idx % 5 == 0 else ActivityFormat.OFFLINE,
            tags=[tags_cycle[idx % len(tags_cycle)]],
            start_at=start,
            end_at=start + timedelta(hours=2),
            registration_deadline=start - timedelta(days=1),
        )
        activities.append(act)
        evaluations[aid] = make_evaluation(
            aid,
            category_code=f"C{(idx % 5) + 1}",
            basis=DRLBasis.EXPLICIT if idx % 2 == 0 else DRLBasis.ESTIMATED,
            points_min=float((idx % 5) + 1),
            points_max=float((idx % 5) + 2),
        )

    def _fail_llm(*args, **kwargs):
        raise AssertionError("M7 recommendation must never call the LLM gateway in P0")

    monkeypatch.setattr(llm_gateway, "generate_structured", _fail_llm)
    monkeypatch.setattr(llm_gateway, "generate_text", _fail_llm)
    monkeypatch.setattr(llm_gateway, "embed_texts", _fail_llm)
    monkeypatch.setattr(profile_service, "get_profile", lambda db, user_id: profile)
    monkeypatch.setattr(
        profile_service, "resolve_term", lambda db, user_id: type("T", (), {"id": term_id})()
    )
    monkeypatch.setattr(drl_service, "get_score_summary", lambda db, user_id, tid: summary)
    monkeypatch.setattr(drl_service, "get_current_evaluations", lambda db, ids: evaluations)
    monkeypatch.setattr(
        catalog_service, "list_recommendable_activities", lambda db, now: activities
    )
    monkeypatch.setattr(
        tracker_service, "list_participations", lambda db, user_id, statuses=None: []
    )
    monkeypatch.setattr(verification_service, "list_reported_activity_ids", lambda db, ids: [])
    monkeypatch.setattr(calendar_service, "get_connection", lambda db, user_id: None)

    timings: list[float] = []
    with rec_env.session() as db:
        # Clear cycles left by earlier tests. Keep GC enabled during every request.
        gc.collect()
        for _ in range(7):
            service._clear_cache()
            t0 = time.perf_counter()
            res = service.get_recommendations(db, uid)
            elapsed = time.perf_counter() - t0
            assert len(res.items) == 20
            timings.append(elapsed)

    p95 = _percentile(sorted(timings), 0.95)
    sample_times = ", ".join(f"{elapsed:.3f}" for elapsed in timings)
    print(
        f"\nT7.8 benchmark (1,000 activities, {len(timings)} cold runs): "
        f"p95={p95:.3f}s, samples in run order (s): [{sample_times}]"
    )
    assert p95 <= 2.0, f"T7.8 ranking p95 too slow: {p95:.3f}s (samples: [{sample_times}])"


def test_recommendation_route_paginates_and_caps_candidate_fetch(
    rec_env: RecEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /recommendations bounds candidate fetches (never limit=-1) and paginates results."""
    from bs4 import BeautifulSoup

    from app.modules.recommendation import web as rec_web

    uid = rec_env.user()
    with rec_env.session() as db:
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

    profile = make_profile(
        uid, interest_tags=[ActivityTag.WORKSHOP_SKILLS], onboarding_completed=True
    )
    summary = make_summary(uid, term_id)
    base_start = vn(2026, 11, 25, 8, 0)
    activities = []
    evaluations = {}
    for idx in range(45):
        aid = rec_env.seed_activity_id()
        start = base_start + timedelta(hours=idx)
        activities.append(
            make_activity(
                id=aid,
                title=f"Gợi ý thứ {idx:02d}",
                campus_code="nvc",
                format=ActivityFormat.OFFLINE,
                tags=[ActivityTag.WORKSHOP_SKILLS],
                start_at=start,
                end_at=start + timedelta(hours=2),
            )
        )
        evaluations[aid] = make_evaluation(aid, points_min=float((idx % 5) + 1))

    seen_limits: list[int] = []
    real_get_recommendations = service.get_recommendations

    def spy_get_recommendations(db, user_id, filters=None):
        assert filters is not None
        seen_limits.append(filters.limit)
        return real_get_recommendations(db, user_id, filters)

    monkeypatch.setattr(profile_service, "get_profile", lambda db, user_id: profile)
    monkeypatch.setattr(
        profile_service, "resolve_term", lambda db, user_id: type("T", (), {"id": term_id})()
    )
    monkeypatch.setattr(drl_service, "get_score_summary", lambda db, user_id, tid: summary)
    monkeypatch.setattr(drl_regulation, "get_active_regulation", lambda db: make_regulation())
    monkeypatch.setattr(drl_service, "get_current_evaluations", lambda db, ids: evaluations)
    monkeypatch.setattr(
        catalog_service, "list_recommendable_activities", lambda db, now: activities
    )
    monkeypatch.setattr(
        tracker_service, "list_participations", lambda db, user_id, statuses=None: []
    )
    monkeypatch.setattr(verification_service, "list_reported_activity_ids", lambda db, ids: [])
    monkeypatch.setattr(calendar_service, "get_connection", lambda db, user_id: None)
    monkeypatch.setattr(calendar_service, "busy_snapshot_covers", lambda *args: True)
    monkeypatch.setattr(rec_web.service, "get_recommendations", spy_get_recommendations)

    for client in _make_web_client(rec_env, uid, monkeypatch):
        service._clear_cache()
        p2 = client.get("/recommendations?q=Goi+y&page=2")
        assert p2.status_code == 200
        assert seen_limits and all(lim == rec_web._MAX_RECOMMENDATION_ITEMS for lim in seen_limits)
        soup = BeautifulSoup(p2.text, "html.parser")
        assert len(soup.select(".cq-discovery-results .activity-card")) == 20
        assert soup.select_one(".results-count").get_text(strip=True) == "45 hoạt động"
        pager = soup.select_one("nav.pagination")
        assert pager is not None
        assert pager.select_one(".pagination-meta").get_text(strip=True) == "Trang 2 / 3"
        assert "q=Goi" in pager.find("a", rel="next")["href"]

        p3 = client.get("/recommendations?q=Goi+y&page=3")
        assert p3.status_code == 200
        assert (
            len(
                BeautifulSoup(p3.text, "html.parser").select(".cq-discovery-results .activity-card")
            )
            == 5
        )
