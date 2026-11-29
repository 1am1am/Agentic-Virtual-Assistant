"""Manual activity forms enforce source visibility in the real app and PostgreSQL."""

from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import FetchStatus, InputType, RawStatus
from app.core.timeutil import now, to_local
from app.models.catalog import Activity, ActivitySourceLink
from app.models.ingestion import RawAnnouncement

MANUAL_PATH = "/activities/new"
OWNER_EMAIL = "manual-source-owner@example.test"
VIEWER_EMAIL = "manual-source-viewer@example.test"
SOURCE_TEXT = "Thông báo kiểm thử M9 <b>nguồn tổng hợp</b>"
ACTIVITY_FORM = {"title": "Hội thảo kiểm thử M9", "start_at": "2026-12-21T09:00"}


def _make_source(
    db: Session, *, owner: UUID | None, input_type: InputType = InputType.TEXT
) -> UUID:
    """Seed a synthetic source directly, without triggering a fetch or extraction."""
    raw_id = uuid4()
    is_url = input_type == InputType.URL
    db.add(
        RawAnnouncement(
            id=raw_id,
            input_type=input_type.value,
            submitted_by=owner,
            url="https://example.test/announcements/manual-source" if is_url else None,
            raw_text=SOURCE_TEXT,
            reference_date=to_local(now()).date(),
            fetch_status=(FetchStatus.OK if is_url else FetchStatus.NOT_APPLICABLE).value,
            status=RawStatus.DONE.value,
        )
    )
    db.commit()
    return raw_id


@pytest.mark.parametrize("source", ["owned", "public", "none"])
def test_manual_activity_accepts_visible_source_or_no_source(
    source: str,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    owner = make_user(OWNER_EMAIL)
    client = login_as(OWNER_EMAIL)
    raw_id = None
    with session_factory() as db:
        if source == "owned":
            raw_id = _make_source(db, owner=owner)
        elif source == "public":
            raw_id = _make_source(db, owner=None, input_type=InputType.URL)
    params = {"from": str(raw_id)} if raw_id else {}

    form = client.get(MANUAL_PATH, params=params)
    assert form.status_code == 200
    assert ("nguồn tổng hợp" in form.text) == (raw_id is not None)
    assert "<b>nguồn tổng hợp</b>" not in form.text
    if raw_id is not None:
        assert "&lt;b&gt;nguồn tổng hợp&lt;/b&gt;" in form.text

    # Use the app's supported CSRF header to exercise authorization independently of form rendering.
    created = client.post(
        MANUAL_PATH,
        params=params,
        data=ACTIVITY_FORM,
        headers={"X-CSRF-Token": csrf_for(client)},
    )
    assert created.status_code == 303
    activity_id = UUID(created.headers["location"].removeprefix("/activities/"))
    with session_factory() as db:
        activity = db.get(Activity, activity_id)
        assert activity is not None and activity.created_by == owner
        links = db.scalars(select(ActivitySourceLink.raw_announcement_id)).all()
        assert links == ([raw_id] if raw_id else [])


@pytest.mark.parametrize("source", ["other_account", "de_linked_text", "missing"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_manual_activity_rejects_inaccessible_source(
    method: str,
    source: str,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    owner = make_user(OWNER_EMAIL)
    client = login_as(VIEWER_EMAIL)
    with session_factory() as db:
        if source == "missing":
            raw_id = uuid4()
        else:
            raw_id = _make_source(db, owner=owner if source == "other_account" else None)

    arguments = (
        {"data": ACTIVITY_FORM, "headers": {"X-CSRF-Token": csrf_for(client)}}
        if method == "POST"
        else {}
    )
    response = client.request(method, MANUAL_PATH, params={"from": str(raw_id)}, **arguments)
    assert response.status_code == 404
    assert "nguồn tổng hợp" not in response.text
    assert str(raw_id) not in response.text
    with session_factory() as db:
        assert db.scalars(select(Activity.id)).first() is None
        assert db.scalars(select(ActivitySourceLink.id)).first() is None
