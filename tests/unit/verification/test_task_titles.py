"""The task list resolves titles through viewer-scoped catalog APIs."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.contracts.activity import ActivityDTO
from app.contracts.common import CurrentUser
from app.contracts.enums import ActivityStatus, TaskStatus, VerificationTaskType
from app.contracts.verification import VerificationPayload, VerificationTaskDTO
from app.core.errors import NotFoundError
from app.modules.verification import web
from tests.unit.verification.test_web_and_templates import CombinedFakeSession, _build_test_app


def test_task_cards_show_titles_only_for_visible_activities(
    fixture_activities: dict[str, ActivityDTO], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = CurrentUser(id=uuid4(), email="tasks@example.test", display_name="Owner")
    public = fixture_activities["single_offline"]
    pending = public.model_copy(
        update={
            "id": uuid4(),
            "title": "Hoạt động chờ xác nhận <b>mẫu</b>",
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "created_by": user.id,
        }
    )
    second_pending = pending.model_copy(update={"id": uuid4(), "title": "Hoạt động thứ hai"})
    missing = uuid4()
    instant = datetime(2026, 12, 12, tzinfo=UTC)
    tasks = [
        VerificationTaskDTO(
            id=uuid4(),
            type=VerificationTaskType.UNCERTAIN_FIELDS,
            user_id=user.id,
            activity_id=activity_id,
            candidate_activity_id=None,
            raw_announcement_id=None,
            payload=VerificationPayload(),
            status=TaskStatus.OPEN,
            created_at=instant,
            expires_at=instant,
        )
        for activity_id in (pending.id, second_pending.id, public.id, missing)
    ]

    def list_tasks(_db: object, user_id: UUID) -> list[VerificationTaskDTO]:
        return tasks if user_id == user.id else []

    def batch(_db: object, ids: list[UUID]) -> list[ActivityDTO]:
        assert set(ids) == {pending.id, second_pending.id, public.id, missing}
        return [public]

    def one(_db: object, activity_id: UUID, *, viewer_user_id: UUID) -> ActivityDTO:
        assert viewer_user_id == user.id
        if activity_id == pending.id:
            return pending
        if activity_id == second_pending.id:
            return second_pending
        assert activity_id == missing
        raise NotFoundError()

    monkeypatch.setattr(web.verification_service, "list_open_tasks", list_tasks)
    monkeypatch.setattr(web._catalog_service, "get_activities", batch)
    monkeypatch.setattr(web._catalog_service, "get_activity", one)
    response = TestClient(_build_test_app(CombinedFakeSession(), user)).get("/tasks")
    assert response.status_code == 200
    cards = BeautifulSoup(response.text, "html.parser").select(".task-card")
    assert len(cards) == 4
    for task, card, title in zip(
        tasks,
        cards,
        (pending.title, second_pending.title, public.title, "Hoạt động chưa có tên"),
        strict=True,
    ):
        assert title in card.get_text()
        assert card.find("a")["href"] == f"/confirm/{task.activity_id}"
    other = user.model_copy(update={"id": uuid4()})
    other_page = TestClient(_build_test_app(CombinedFakeSession(), other)).get("/tasks")
    assert not BeautifulSoup(other_page.text, "html.parser").select(".task-card")
