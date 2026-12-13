"""Manual activity forms enforce source visibility in the real app and PostgreSQL."""

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import FetchStatus, InputType, PipelineOutcomeKind, RawStatus
from app.contracts.ingestion import PipelineOutcome
from app.core.deps import CSRF_FAILED_VI
from app.core.timeutil import now, to_local
from app.models.catalog import Activity, ActivitySourceLink
from app.models.ingestion import RawAnnouncement

MANUAL_PATH = "/activities/new"
OWNER_EMAIL = "manual-source-owner@example.test"
VIEWER_EMAIL = "manual-source-viewer@example.test"
SOURCE_TEXT = "Thông báo kiểm thử M9 <b>nguồn tổng hợp</b>"
ACTIVITY_FORM = {"title": "Hội thảo kiểm thử M9", "start_at": "2026-12-21T09:00"}


def _make_source(
    db: Session,
    *,
    owner: UUID | None,
    input_type: InputType = InputType.TEXT,
    failed: bool = False,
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
            status=RawStatus.FAILED.value if failed else RawStatus.DONE.value,
            outcome=[
                PipelineOutcome(
                    kind=PipelineOutcomeKind.FAILED,
                    message_vi="AI không đọc được thông báo kiểm thử.",
                ).model_dump(mode="json")
            ]
            if failed
            else [],
        )
    )
    db.commit()
    return raw_id


def _manual_form_csrf(html: str) -> str:
    """Read the hidden CSRF field from the activity form itself."""
    field = BeautifulSoup(html, "html.parser").select_one(
        'form.activity-edit-form input[type="hidden"][name="csrf_token"]'
    )
    assert field is not None
    value = field.get("value")
    assert isinstance(value, str) and value, "The manual form has an empty CSRF field"
    return value


@pytest.mark.parametrize("source", ["owned", "public", "none"])
def test_manual_activity_accepts_visible_source_or_no_source(
    source: str,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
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

    created = client.post(
        MANUAL_PATH,
        params=params,
        data={**ACTIVITY_FORM, "csrf_token": _manual_form_csrf(form.text)},
    )
    assert created.status_code == 303
    activity_id = UUID(created.headers["location"].removeprefix("/activities/"))
    with session_factory() as db:
        activity = db.get(Activity, activity_id)
        assert activity is not None and activity.created_by == owner
        assert activity.start_has_time
        assert activity.start_at == datetime(2026, 12, 21, 2, tzinfo=UTC)
        links = db.scalars(select(ActivitySourceLink.raw_announcement_id)).all()
        assert links == ([raw_id] if raw_id else [])
    detail_html = client.get(created.headers["location"]).text
    assert "21/12/2026" in detail_html and "09:00" in detail_html
    edit_path = f"/activities/{activity_id}/edit"
    edit = BeautifulSoup(client.get(edit_path).text, "html.parser")
    assert edit.select_one("form.activity-edit-form")["action"] == edit_path
    assert edit.select_one('input[name="start_at"]')["value"] == "2026-12-21T09:00"


@pytest.mark.parametrize("has_time", [True, False])
def test_untouched_confirmation_keeps_ai_schedule_source(
    has_time: bool,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    owner = make_user(OWNER_EMAIL)
    client = login_as(OWNER_EMAIL)
    start_at = (
        datetime(2026, 12, 12, 1, tzinfo=UTC)
        if has_time
        else datetime(2026, 12, 11, 17, tzinfo=UTC)
    )
    with session_factory.begin() as db:
        activity = Activity(
            title="Hội thảo kiểm thử xác nhận",
            start_at=start_at,
            start_has_time=has_time,
            status="pending_confirmation",
            confidence_level="high",
            created_by=owner,
            field_sources={"start": "ai"},
        )
        db.add(activity)
        db.flush()
        activity_id = activity.id

    path = f"/confirm/{activity_id}"
    form = BeautifulSoup(client.get(path).text, "html.parser").select_one(
        "form.confirmation-main-form"
    )
    value = "2026-12-12T08:00" if has_time else "2026-12-12"
    assert form.select_one('input[name="start_at"]')["value"] == value
    confirmed = client.post(
        path,
        data={
            "start_at": value,
            "csrf_token": form.select_one('input[name="csrf_token"]')["value"],
        },
    )
    assert confirmed.status_code == 303
    detail = client.get(confirmed.headers["location"])
    assert "12/12/2026" in detail.text
    if has_time:
        assert "08:00" in detail.text
    else:
        assert "00:00" not in detail.text
    with session_factory() as db:
        saved = db.get(Activity, activity_id)
        assert saved.start_at == start_at
        assert saved.start_has_time is has_time
        assert saved.field_sources["start"] == "ai"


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


@pytest.mark.parametrize("token", [None, "invalid-test-csrf"])
def test_manual_activity_requires_valid_form_csrf(
    token: str | None,
    session_factory: sessionmaker[Session],
    login_as: Callable[..., TestClient],
) -> None:
    client = login_as(OWNER_EMAIL)
    form = ACTIVITY_FORM.copy()
    if token is not None:
        form["csrf_token"] = token

    rejected = client.post(MANUAL_PATH, data=form)
    assert rejected.status_code == 422
    assert CSRF_FAILED_VI in rejected.text
    with session_factory() as db:
        assert db.scalars(select(Activity.id)).first() is None


def test_ai_failure_fallback_keeps_csrf_after_missing_required_field(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    owner = make_user(OWNER_EMAIL)
    client = login_as(OWNER_EMAIL)
    with session_factory() as db:
        raw_id = _make_source(db, owner=owner, failed=True)

    status = client.get(f"/submissions/{raw_id}")
    assert status.status_code == 200
    assert "AI không đọc được thông báo kiểm thử." in status.text
    link = BeautifulSoup(status.text, "html.parser").select_one(
        f'a[href="{MANUAL_PATH}?from={raw_id}"]'
    )
    assert link is not None
    path = link.get("href")
    assert isinstance(path, str)

    form = client.get(path)
    assert form.status_code == 200
    rejected = client.post(
        path,
        data={"title": ACTIVITY_FORM["title"], "csrf_token": _manual_form_csrf(form.text)},
    )
    assert rejected.status_code == 422
    assert "Thời gian bắt đầu là bắt buộc." in rejected.text
    assert CSRF_FAILED_VI not in rejected.text
    with session_factory() as db:
        assert db.scalars(select(Activity.id)).first() is None

    created = client.post(
        path,
        data={**ACTIVITY_FORM, "csrf_token": _manual_form_csrf(rejected.text)},
    )
    assert created.status_code == 303
    activity_id = UUID(created.headers["location"].removeprefix("/activities/"))
    with session_factory() as db:
        linked_raw_id = db.scalar(
            select(ActivitySourceLink.raw_announcement_id).where(
                ActivitySourceLink.activity_id == activity_id
            )
        )
        assert linked_raw_id == raw_id
