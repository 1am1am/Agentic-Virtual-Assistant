"""Submit contract 1.3.1 notice forms through the real M9 and M6 app."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import ActivityStatus, TaskStatus
from app.contracts.extraction import ExtractionResult
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.ingestion import pipeline

FIXTURES = Path(__file__).parents[1] / "fixtures/llm/extraction/t2-7-handoff"
OLD_START = datetime(2026, 11, 21, 1, tzinfo=UTC)
OLD_END = datetime(2026, 11, 21, 4, tzinfo=UTC)


@pytest.mark.parametrize(
    ("case", "action"),
    [
        ("cancelled", "keep"),
        ("cancelled", "cancel"),
        ("postponed-with-date", "postpone"),
        ("postponed-no-date", "postpone"),
        ("mixed-link", "cancel"),
        ("multiple", "cancel"),
        ("legacy", "cancel"),
        ("ordinary", "keep"),
    ],
)
def test_notice_confirmation_form(
    case: str,
    action: str,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    email = "m9-notice-form@example.test"
    submitter = make_user(email)
    client = login_as(email)
    fixture = "cancelled" if case in {"multiple", "legacy", "ordinary"} else case
    extraction = ExtractionResult.model_validate_json((FIXTURES / f"{fixture}.json").read_bytes())
    notice = extraction.activities[0]
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: extraction)
    url = "https://example.test/m9-notice" if case in {"mixed-link", "multiple"} else None
    with session_factory.begin() as db:
        catalog_fields = dict(
            start_at=OLD_START,
            end_at=OLD_END,
            start_has_time=True,
            canonical_url=url,
            status="published",
            confidence_level="high",
        )
        original = Activity(title=notice.title, **catalog_fields)
        alternate = Activity(title="Hội thảo ứng viên thứ hai", **catalog_fields)
        raw = RawAnnouncement(
            id=extraction.raw_announcement_id,
            submitted_by=submitter,
            url=url,
            input_type="url" if url else "text",
            fetch_status="ok" if url else "not_applicable",
            raw_text="Thông báo tổng hợp <b>kiểm thử</b>",
            reference_date=date(2026, 11, 20),
            status="received",
        )
        db.add_all([raw, original])
        if case == "multiple":
            db.add(alternate)
        db.flush()
        pipeline.process_raw_announcement_in_session(db, raw.id)
        assert len(raw.outcome) == (2 if case == "mixed-link" else 1)
        anchor_id = UUID(raw.outcome[0]["activity_id"])
        task = db.scalar(select(VerificationTask).where(VerificationTask.activity_id == anchor_id))
        assert task is not None
        if case in {"legacy", "ordinary"}:
            task.payload = {"cancellation": case == "legacy"}
        task_id = task.id
        raw_id = raw.id
        original_id, alt_id = original.id, alternate.id
        mixed_id = UUID(raw.outcome[1]["activity_id"]) if case == "mixed-link" else None

    path = f"/confirm/{anchor_id}"
    page = client.get(path)
    assert page.status_code == 200
    assert "&lt;b&gt;kiểm thử&lt;/b&gt;" in page.text
    form = BeautifulSoup(page.text, "html.parser").select_one(f'form[action="{path}"]')
    assert form is not None
    token = form.select_one('input[name="csrf_token"]')
    assert token and token.get("value")
    data = {"csrf_token": token["value"], "notice_action": action}
    if case == "ordinary":
        assert client.post(path, data={**data, "notice_action": "cancel"}).status_code == 422
        return
    assert form.select_one(f'input[name="notice_action"][value="{action}"]') is not None
    assert form.select_one('input[name="choice_status"]') is None
    assert "21/11/2026" in form.text
    if case == "postponed-with-date":
        assert "28/11/2026" in form.text
    if case == "postponed-no-date":
        assert "Chưa có lịch mới" in form.text

    target = original_id
    if case == "multiple":
        options = form.select('select[name="notice_target_activity_id"] option[value]')
        expected_ids = {str(original_id), str(alt_id)}
        assert {option["value"] for option in options if option["value"]} == expected_ids
        target = alt_id if anchor_id == original_id else original_id
        keep_error = client.post(
            path,
            data={**data, "notice_action": "keep", "notice_target_activity_id": str(target)},
        )
        assert keep_error.status_code == 422
        error_form = BeautifulSoup(keep_error.text, "html.parser")
        retained = error_form.select_one(
            'select[name="notice_target_activity_id"] option[selected]'
        )
        assert retained and retained["value"] == str(target)
        assert error_form.select_one('input[name="notice_action"][value="keep"][checked]')
        for invalid in ("", "khong-phai-uuid", str(uuid4())):
            error = client.post(path, data={**data, "notice_target_activity_id": invalid})
            assert error.status_code == 422
        assert client.post(path, data={**data, "notice_action": "khong-hop-le"}).status_code == 422
        assert client.post(path, data={"notice_action": action}).status_code == 422
        with session_factory() as db:
            assert db.get(VerificationTask, task_id).status == TaskStatus.OPEN
        data["notice_target_activity_id"] = str(target)

    confirmed = client.post(path, data=data)
    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == f"/submissions/{raw_id}"
    submission_page = client.get(confirmed.headers["location"])
    assert submission_page.status_code == 200
    assert f"/activities/{target}?back=/submissions/{raw_id}" in submission_page.text
    if case != "mixed-link":
        assert "Cần kiểm tra thông tin" not in submission_page.text
    else:
        # Activity 2 in the mixed announcement still awaits confirmation while activity 1 is resolved.
        assert f'href="/confirm/{mixed_id}"' in submission_page.text
        assert f'href="/confirm/{anchor_id}"' not in submission_page.text
    with session_factory() as db:
        saved = db.get(Activity, target)
        expected_status = "cancelled" if action == "cancel" else "published"
        assert saved.status == expected_status
        moved = case == "postponed-with-date"
        assert saved.start_at == (notice.start_at if moved else OLD_START)
        assert saved.end_at == (notice.end_at if moved else OLD_END)
        assert db.get(VerificationTask, task_id).status == TaskStatus.ANSWERED
        if case == "multiple":
            assert db.get(Activity, anchor_id).status == ActivityStatus.PUBLISHED
        if mixed_id is not None:
            assert db.get(Activity, mixed_id).status == ActivityStatus.PENDING_CONFIRMATION
