"""Exercise the T6.8 setting, approval of generated text, and persistence."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.config import get_settings
from app.contracts.activity import ActivityEdit
from app.contracts.enums import LLMPurpose, RevisionReason
from app.llm import gateway
from app.models.catalog import Activity
from app.modules.catalog import service
from app.modules.tracker import handlers as tracker_handlers

SUMMARY = "Hội thảo chuyển sang Phòng A."


@pytest.mark.parametrize(
    ("enabled", "reply"),
    [
        (False, SUMMARY),
        (True, SUMMARY),
        (True, "Dời sang Phòng Z."),
        (True, "Hội thảo không chuyển sang Phòng A."),
    ],
    ids=["disabled", "valid-answer", "fallback", "contradiction"],
)
def test_catalogue_summary_flag_through_app(
    enabled, reply, login_as, make_user, session_factory, monkeypatch
):
    monkeypatch.setenv("FEATURE_LLM_CHANGE_SUMMARY", str(enabled).lower())
    get_settings.cache_clear()
    monkeypatch.setattr(tracker_handlers, "session_factory", session_factory)
    generate = Mock(return_value=SimpleNamespace(value=reply))
    monkeypatch.setattr(gateway, "generate_text", generate)
    owner = make_user("summary-owner@example.test")
    client = login_as("summary-owner@example.test")
    try:
        with session_factory.begin() as db:
            row = Activity(
                title="Hội thảo tóm tắt",
                status="published",
                confidence_level="high",
                location_text="Phòng C",
                created_by=owner,
            )
            db.add(row)
            db.flush()
            activity_id = row.id
            revision = service.apply_user_changes(
                db,
                owner,
                activity_id,
                ActivityEdit(location_text="Phòng A"),
                RevisionReason.SUBMITTER_EDIT,
            )
            assert revision is not None and revision.change_summary is not None
            expected = revision.change_summary

        if enabled:
            generate.assert_called_once()
            params = generate.call_args.kwargs
            assert params["purpose"] == LLMPurpose.CHANGE_SUMMARY
            assert params["user_content"].startswith("<announcement>\n")
            assert str(owner) not in params["user_content"]
        else:
            generate.assert_not_called()
        if enabled and reply == SUMMARY:
            assert expected == SUMMARY
        else:
            assert "Phòng C" in expected and "Phòng A" in expected and "Phòng Z" not in expected
        history = client.get(f"/partials/revisions/{activity_id}", headers={"HX-Request": "true"})
        assert history.status_code == 200 and expected in history.text
    finally:
        get_settings.cache_clear()
