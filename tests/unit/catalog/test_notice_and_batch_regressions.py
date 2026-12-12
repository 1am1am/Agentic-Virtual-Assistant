"""Exercise Catalog's notice and batch decisions against the real PostgreSQL models."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.contracts.enums import ActivityStatus, DuplicateDecision
from app.contracts.extraction import ActivityNotice, ExtractionResult
from app.core import events
from app.models.catalog import Activity, ActivitySourceLink
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service

_URL = "https://example.org/campus/margroup"
_OTHER_URL = "https://example.org/campus/other-notice"
_FIXTURE = Path(__file__).parents[2] / "fixtures/llm/extraction/t2-7-handoff/postponed-no-date.json"


@pytest.fixture
def notice():
    return ExtractionResult.model_validate_json(_FIXTURE.read_bytes()).activities[0]


@pytest.fixture
def owner(app, make_user, monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})
    io = service._upsert_io
    assert io is not None
    monkeypatch.setattr(
        service,
        "_upsert_io",
        replace(io, embed_texts=lambda *_args, **_kwargs: [[1.0, *([0.0] * 767)]]),
    )
    return make_user("notice-batch-regression@example.test")


def _add_raw(db, owner, url=_URL):
    raw = RawAnnouncement(
        input_type="url" if url else "text",
        submitted_by=owner,
        raw_text="Thông báo hoạt động dùng trong kiểm thử Catalog.",
        reference_date=date(2026, 11, 20),
        fetch_status="ok" if url else "not_applicable",
        status="received",
        url=url,
    )
    db.add(raw)
    db.flush()
    return raw.id


def _workshop(notice, *, pending=False):
    start = notice.notice.original_start_at
    end = notice.notice.original_end_at
    return notice.model_copy(
        update={
            "title": "Margroup: Workshop Nghiên cứu thị trường Chặng 1",
            "summary": "Workshop nghiên cứu thị trường.",
            "organizer": "Margroup",
            "is_cancellation_notice": False,
            "notice": ActivityNotice(),
            "start_at": start,
            "start_has_time": True,
            "end_at": end,
            "uncertain_fields": [],
            "needs_user_confirmation": pending,
        }
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("same_batch", DuplicateDecision.DIFFERENT),
        ("other_raw_same_url", DuplicateDecision.POSSIBLE),
        ("other_raw_other_url", DuplicateDecision.POSSIBLE),
        ("candidate_with_two_sources", DuplicateDecision.POSSIBLE),
        ("single_activity_batch", DuplicateDecision.SAME),
    ],
)
def test_similar_activities_are_filtered_only_for_exclusive_batch_siblings(
    owner, notice, session_factory, case, expected
):
    first = _workshop(notice)
    second = first.model_copy(
        update={
            "title": first.title.replace("Chặng 1", "Chặng 2"),
            "start_at": first.start_at + timedelta(days=1),
            "end_at": first.end_at + timedelta(days=1),
        }
    )
    other_raw = case.startswith("other_raw")
    incoming_url = _OTHER_URL if case == "other_raw_other_url" else _URL
    batch = 1 if case == "single_activity_batch" else 2
    with session_factory.begin() as db:
        raw_id = _add_raw(db, owner)
        original = service.upsert_from_extraction(
            db, raw_id, first, owner, _URL, batch_activity_count=2
        )
        assert original.created and original.decision == DuplicateDecision.DIFFERENT
        if case == "candidate_with_two_sources":
            extra_raw_id = _add_raw(db, owner, _OTHER_URL)
            db.add(
                ActivitySourceLink(
                    activity_id=original.activity_id,
                    raw_announcement_id=extra_raw_id,
                    url=_OTHER_URL,
                )
            )
            db.flush()
        incoming_raw_id = _add_raw(db, owner, incoming_url) if other_raw else raw_id
        outcome = service.upsert_from_extraction(
            db, incoming_raw_id, second, owner, incoming_url, batch_activity_count=batch
        )
        assert outcome.decision == expected
        assert outcome.created is (expected != DuplicateDecision.SAME)
        assert (outcome.activity_id == original.activity_id) is (expected == DuplicateDecision.SAME)
        assert outcome.candidate_activity_id == (
            original.activity_id if expected == DuplicateDecision.POSSIBLE else None
        )


@pytest.mark.parametrize(("url", "pending"), [(_URL, False), (None, True)])
def test_identical_batch_sibling_is_kept_as_same(owner, notice, session_factory, url, pending):
    activity = _workshop(notice, pending=pending)
    with session_factory.begin() as db:
        raw_id = _add_raw(db, owner, url)
        original = service.upsert_from_extraction(
            db, raw_id, activity, owner, url, batch_activity_count=2
        )
        duplicate = service.upsert_from_extraction(
            db, raw_id, activity, owner, url, batch_activity_count=2
        )
        assert duplicate.decision == DuplicateDecision.SAME
        assert duplicate.created is False
        assert duplicate.activity_id == original.activity_id
        assert duplicate.status == (
            ActivityStatus.PENDING_CONFIRMATION if pending else ActivityStatus.PUBLISHED
        )
        assert db.scalar(select(func.count()).select_from(Activity)) == 1
        assert db.scalar(select(func.count()).select_from(ActivitySourceLink)) == 1


def test_high_score_sibling_with_different_end_is_not_merged(owner, notice, session_factory):
    activity = _workshop(notice)
    modified = activity.model_copy(update={"end_at": activity.end_at + timedelta(minutes=30)})
    with session_factory.begin() as db:
        raw_id = _add_raw(db, owner)
        original = service.upsert_from_extraction(
            db, raw_id, activity, owner, _URL, batch_activity_count=2
        )
        outcome = service.upsert_from_extraction(
            db, raw_id, modified, owner, _URL, batch_activity_count=2
        )
        assert outcome.decision == DuplicateDecision.DIFFERENT
        assert outcome.created and outcome.activity_id != original.activity_id
        assert db.get(Activity, original.activity_id).end_at == activity.end_at


@pytest.mark.parametrize("mode", ["open", "admin_review"])
def test_batch_match_rechecks_exact_identity_after_ranking(
    owner, notice, session_factory, monkeypatch, mode
):
    monkeypatch.setenv("MODERATION_MODE", mode)
    activity = _workshop(notice)
    with session_factory.begin() as db:
        raw_id = _add_raw(db, owner)
        first = service.upsert_from_extraction(
            db, raw_id, activity, owner, _URL, batch_activity_count=2
        )
    expected_status = ActivityStatus.PUBLISHED if mode == "open" else ActivityStatus.PENDING_REVIEW
    assert first.status == expected_status
    rank = service._rank_upsert_candidates

    def rank_then_change_target(db, *args, **kwargs):
        result = rank(db, *args, **kwargs)
        db.execute(
            update(Activity)
            .where(Activity.id == first.activity_id)
            .values(end_at=activity.end_at + timedelta(minutes=30))
        )
        return result

    monkeypatch.setattr(service, "_rank_upsert_candidates", rank_then_change_target)
    with (
        pytest.raises(RuntimeError, match="SAME update target changed"),
        session_factory.begin() as db,
    ):
        service.upsert_from_extraction(db, raw_id, activity, owner, _URL, batch_activity_count=2)
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(ActivitySourceLink)) == 1
        assert db.get(Activity, first.activity_id).end_at == activity.end_at
