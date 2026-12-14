"""HTTP confirmation validation preserves the submitted form values."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityStatus
from app.contracts.verification import ConfirmationAnswer, ConfirmationResult, ConfirmationView
from app.modules.verification import web as verification_web
from tests.unit.verification.test_web_and_templates import CombinedFakeSession, _build_test_app


def test_confirmation_validation_preserves_input_for_resubmission(
    fixture_activities: dict[str, ActivityDTO], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = CurrentUser(id=uuid4(), email="verify@example.test", display_name="Owner")
    candidate = fixture_activities["single_offline"]
    activity = candidate.model_copy(
        update={
            "id": uuid4(),
            "created_by": user.id,
            "status": ActivityStatus.PENDING_CONFIRMATION,
        }
    )
    view = ConfirmationView(
        activity=activity, source_text=None, source_url=None, tasks=[], candidate=candidate
    )
    submitted: list[ConfirmationAnswer] = []

    def confirm(
        _db: object, _user: UUID, _id: UUID, answer: ConfirmationAnswer
    ) -> ConfirmationResult:
        submitted.append(answer)
        return ConfirmationResult(
            activity_id=activity.id, status=ActivityStatus.PUBLISHED, message_vi="Đã công bố."
        )

    monkeypatch.setattr(
        verification_web.verification_service, "get_confirmation_view", lambda *_: view
    )
    monkeypatch.setattr(verification_web.verification_service, "submit_confirmation", confirm)
    client = TestClient(_build_test_app(CombinedFakeSession(), user), follow_redirects=False)
    path = f"/confirm/{activity.id}"
    values = {
        "title": 'Tên mới <b>"thử"</b>',
        "start_at": "giờ sai",
        "location_text": "",
        "format": "online",
        "duplicate_choice": "different",
        "confirmed_fields": ["title", "location"],
    }
    error = client.post(path, data=values)
    assert error.status_code == 422
    assert "Thời gian bắt đầu không đúng định dạng." in error.text
    assert "<b>" not in error.text
    form = BeautifulSoup(error.text, "html.parser").select_one(".confirmation-main-form")
    for name in ("title", "start_at", "location_text"):
        assert form.select_one(f'input[name="{name}"]')["value"] == values[name]
    assert form.select_one('option[value="online"][selected]')
    assert form.select_one('input[name="duplicate_choice"][value="different"][checked]')
    assert {
        element["value"] for element in form.select('input[name="confirmed_fields"][checked]')
    } == {"title", "location"}
    assert (
        "không đúng định dạng"
        in form.select_one("#confirm-start").find_parent(class_="form-field-box").get_text()
    )
    assert not submitted
    saved = client.post(path, data={**values, "start_at": "2026-12-12T08:00"})
    assert saved.status_code == 303
    assert len(submitted) == 1
    assert submitted[0].edit.start_at == datetime(2026, 12, 12, 1, tzinfo=UTC)
