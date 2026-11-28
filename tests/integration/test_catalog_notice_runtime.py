"""Use the T2.7 handoff fixtures with the real M9 and M6 services."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest

from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FetchStatus,
    NoticeAction,
    PipelineOutcomeKind,
    RawStatus,
    UncertaintyCode,
)
from app.contracts.extraction import ExtractionResult
from app.contracts.verification import ConfirmationAnswer
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import pipeline
from app.modules.verification import service as verification

_FIXTURES = Path(__file__).parents[1] / "fixtures" / "llm" / "extraction"
_ORIGINAL_START = datetime(2026, 11, 21, 1, tzinfo=UTC)
_ORIGINAL_END = datetime(2026, 11, 21, 4, tzinfo=UTC)


@pytest.mark.parametrize(
    ("case", "mode"),
    [
        ("cancelled", "confirm"),
        ("postponed-with-date", "confirm"),
        ("postponed-no-date", "confirm"),
        ("mixed-link", "confirm"),
        ("cancelled", "automatic"),
        ("postponed-with-date", "automatic"),
        ("postponed-no-date", "automatic"),
        ("cancelled", "missing_original"),
        ("postponed-with-date", "new_date_only"),
        ("postponed-with-date", "uncertain_schedule"),
    ],
)
def test_catalog_notice_handoff(case, mode, app, session_factory, make_user, monkeypatch):
    submitter = make_user("catalogue-notice@example.test")
    result = ExtractionResult.model_validate_json(
        (_FIXTURES / "t2-7-handoff" / f"{case}.json").read_text(encoding="utf-8")
    )
    notice = result.activities[0]
    assert notice.notice.original_start_at == _ORIGINAL_START
    if mode == "missing_original":
        notice = notice.model_copy(
            update={
                "notice": notice.notice.model_copy(
                    update={
                        "original_start_at": None,
                        "original_start_has_time": False,
                        "original_end_at": None,
                    }
                )
            }
        )
    if mode == "uncertain_schedule":
        uncertainty = UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.CONTRADICTORY_VALUES,
            message_vi="Ngày mới cần được xác nhận.",
        )
        notice = notice.model_copy(
            update={"uncertain_fields": [uncertainty], "needs_user_confirmation": True}
        )
    if mode in {"missing_original", "uncertain_schedule"}:
        result = result.model_copy(update={"activities": [notice]})
    inputs = json.loads((_FIXTURES / "t2-7-inputs.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(pipeline, "_extract_fn_override", lambda _db, _raw: result)
    mixed = case == "mixed-link"
    url = "https://example.org/campus-notice" if mixed or mode != "confirm" else None
    confirms = mode in {"confirm", "missing_original", "uncertain_schedule"}
    date_only_target = mode == "new_date_only"
    initial_start = notice.start_at if date_only_target else _ORIGINAL_START
    initial_end = notice.end_at if date_only_target else _ORIGINAL_END
    cancelled = case in {"cancelled", "mixed-link"}
    rescheduled = case == "postponed-with-date" and not date_only_target
    expected_status = ActivityStatus.CANCELLED if cancelled else ActivityStatus.PUBLISHED
    expected_start = notice.start_at if rescheduled else initial_start
    expected_end = notice.end_at if rescheduled else initial_end

    with session_factory.begin() as db:
        original = Activity(
            title=result.activities[0].title,
            start_at=initial_start,
            start_has_time=True,
            end_at=initial_end,
            canonical_url=url,
            status=ActivityStatus.PUBLISHED.value,
            confidence_level="high",
            created_by=submitter,
        )
        raw = RawAnnouncement(
            id=result.raw_announcement_id,
            input_type="url" if url else "text",
            submitted_by=submitter,
            url=url,
            raw_text=inputs["cases"][case],
            content_hash=f"catalog-t27-{case}",
            reference_date=date.fromisoformat(inputs["reference_date"]),
            fetch_status=(FetchStatus.OK if url else FetchStatus.NOT_APPLICABLE).value,
            status=RawStatus.RECEIVED.value,
            outcome=[],
        )
        db.add_all([original, raw])
        db.flush()
        original_id = original.id
        pipeline.process_raw_announcement_in_session(db, raw.id)
        assert raw.status == RawStatus.DONE
        expected_kind = {
            "automatic": PipelineOutcomeKind.MERGED,
            "new_date_only": PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND,
        }.get(mode, PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION)
        assert raw.outcome[0]["kind"] == expected_kind
        assert raw.outcome[0]["activity_id"] == (None if date_only_target else str(original_id))
        other_id = None
        if mixed:
            assert len(raw.outcome) == 2
            assert raw.outcome[1]["kind"] == PipelineOutcomeKind.NEEDS_CONFIRMATION
            other_id = UUID(raw.outcome[1]["activity_id"])

    if confirms:
        with session_factory.begin() as db:
            before = db.get(Activity, original_id)
            assert (before.status, before.start_at, before.end_at) == (
                ActivityStatus.PUBLISHED,
                initial_start,
                initial_end,
            )
            action = NoticeAction.CANCEL if cancelled else NoticeAction.POSTPONE
            verification.submit_confirmation(
                db,
                submitter,
                original_id,
                ConfirmationAnswer(notice_action=action, notice_target_activity_id=original_id),
            )

    with session_factory() as db:
        original = db.get(Activity, original_id)
        assert original is not None
        assert original.status == expected_status
        assert original.start_at == expected_start
        assert original.end_at == expected_end
        if other_id is not None:
            assert other_id != original_id
            other = db.get(Activity, other_id)
            assert other is not None
            assert other.title == result.activities[1].title
            assert other.status == ActivityStatus.PENDING_CONFIRMATION
