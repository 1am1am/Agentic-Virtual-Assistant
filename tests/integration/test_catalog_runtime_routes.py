"""Test the M6 router against the production app factory and PostgreSQL."""

from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityStatus, RevisionReason
from app.contracts.events import RegulationActivated
from app.core import timeutil
from app.models.catalog import Activity
from app.modules.catalog import service
from app.modules.drl import handlers as drl_handlers
from app.modules.tracker import handlers as tracker_handlers


def test_catalogue_wiring_saves_an_activity_and_protects_pending(
    make_client, make_user, login_as, session_factory, monkeypatch
):
    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    owner_id = make_user("catalogue-owner@example.test")
    owner = login_as("catalogue-owner@example.test")
    other = login_as("catalogue-other@example.test")
    start = timeutil.now() + timedelta(days=1)
    with session_factory.begin() as db:
        published = service.create_manual_activity(
            db,
            owner_id,
            None,
            ActivityEdit(
                title="Hội thảo catalogue",
                start_at=start,
                start_has_time=True,
                location_text="Phòng C",
            ),
        )
        assert published.status == ActivityStatus.PUBLISHED
        service.apply_user_changes(
            db,
            owner_id,
            published.activity_id,
            ActivityEdit(location_text="Phòng A"),
            RevisionReason.SUBMITTER_EDIT,
        )
        pending = Activity(
            title="Hoạt động cần xác nhận",
            status="pending_confirmation",
            confidence_level="high",
            created_by=owner_id,
        )
        db.add(pending)
        db.flush()
        pending_id = pending.id

    assert make_client().get("/activities").status_code == 303
    page = owner.get("/activities", params={"date_from": "", "date_to": "", "text": "hoi thao"})
    assert page.status_code == 200 and "Hội thảo catalogue" in page.text
    assert "Hoạt động cần xác nhận" not in page.text
    detail = other.get(f"/activities/{published.activity_id}")
    assert detail.status_code == 200 and "Phòng A" in detail.text
    history = other.get(
        f"/partials/revisions/{published.activity_id}", headers={"HX-Request": "true"}
    )
    assert history.status_code == 200 and "Phòng C" in history.text
    assert owner.get(f"/activities/{pending_id}").status_code == 200
    assert other.get(f"/activities/{pending_id}").status_code == 404
    assert owner.get(f"/partials/revisions/{pending_id}").status_code == 404
    assert owner.get(f"/activities/{uuid4()}").status_code == 404


def test_reversed_catalogue_dates_mark_only_the_start_field(login_as):
    client = login_as("catalogue-owner@example.test")
    params = {
        "date_from": "2026-12-10",
        "date_to": "2026-12-05",
        "text": "hoi thao",
        "formats": "offline",
    }

    invalid = client.get("/activities", params=params)
    assert invalid.status_code == 422
    assert 'id="catalog-filter-form"' in invalid.text
    assert 'name="date_from" value="2026-12-10" aria-invalid="true"' in invalid.text
    assert 'name="date_to" value="2026-12-05"' in invalid.text
    assert 'name="text" value="hoi thao"' in invalid.text
    assert 'name="formats" value="offline" checked' in invalid.text
    assert 'aria-label="Danh sách kết quả"' not in invalid.text
    assert "date_from &gt; date_to" not in invalid.text

    corrected = client.get("/activities", params={**params, "date_to": params["date_from"]})
    assert corrected.status_code == 200
    assert 'name="date_from" value="2026-12-10" aria-invalid="true"' not in corrected.text
    assert 'aria-label="Danh sách kết quả"' in corrected.text


def test_regulation_recheck_reaches_published_activity_without_end(
    app, session_factory, monkeypatch
):
    now = timeutil.now()
    monkeypatch.setattr(drl_handlers, "now", lambda: now)
    monkeypatch.setattr(drl_handlers, "get_session_factory", lambda: session_factory)
    evaluate = Mock()
    monkeypatch.setattr(drl_handlers, "evaluate_activity", evaluate)

    with session_factory.begin() as db:
        unknown_id, active_id = uuid4(), uuid4()
        db.add_all(
            [
                Activity(
                    id=activity_id,
                    title=title,
                    start_at=now + delta,
                    start_has_time=True,
                    end_at=end,
                    status=status.value,
                    confidence_level="high",
                )
                for activity_id, title, delta, end, status in (
                    (unknown_id, "Unknown end", -timedelta(days=1), None, ActivityStatus.PUBLISHED),
                    (
                        active_id,
                        "Known end",
                        timedelta(0),
                        now + timedelta(days=1),
                        ActivityStatus.PUBLISHED,
                    ),
                    (uuid4(), "Ended now", -timedelta(days=1), now, ActivityStatus.PUBLISHED),
                    (uuid4(), "Cancelled", timedelta(days=1), None, ActivityStatus.CANCELLED),
                )
            ]
        )

    with session_factory() as db:
        activities = service.list_recommendable_activities(db, now)
    assert [(item.id, item.end_at) for item in activities] == [
        (unknown_id, None),
        (active_id, now + timedelta(days=1)),
    ]
    drl_handlers.on_regulation_activated(RegulationActivated(regulation_version_id=uuid4()))
    assert [entry.args[1] for entry in evaluate.call_args_list] == [unknown_id, active_id]
    assert [entry.kwargs for entry in evaluate.call_args_list] == [{"force": True}, {"force": True}]
