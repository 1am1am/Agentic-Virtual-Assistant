"""Test the M6 router against the production app factory and PostgreSQL."""

from datetime import timedelta
from uuid import uuid4

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityStatus, RevisionReason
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
