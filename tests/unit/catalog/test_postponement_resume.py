"""Verify the evidence required to reactivate a postponed Catalog activity."""

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.contracts.activity import ActivityEdit
from app.contracts.enums import ActivityField, DuplicateDecision, RevisionReason, ValueSource
from app.contracts.events import ActivityChanged
from app.contracts.extraction import ActivityNotice, ExtractionResult
from app.core import events
from app.models.catalog import Activity, ActivityRevision
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service

_URL = "https://example.org/campus/schedule"
_FIXTURE = Path(__file__).parents[2] / "fixtures/llm/extraction/t2-7-handoff/postponed-no-date.json"


def _raw(db, owner, url=_URL):
    raw = RawAnnouncement(
        input_type="url",
        submitted_by=owner,
        raw_text="Thông báo kiểm thử lịch hoạt động.",
        reference_date=date(2026, 11, 20),
        fetch_status="ok",
        status="received",
        url=url,
    )
    db.add(raw)
    db.flush()
    return raw.id


@pytest.fixture
def postponed(app, make_user, session_factory, monkeypatch, freeze_now):
    freeze_now("2026-11-20T01:00:00+00:00")
    monkeypatch.setattr(events, "_subscribers", {})
    owner = make_user("postponement-owner@example.test")
    notice = ExtractionResult.model_validate_json(_FIXTURE.read_bytes()).activities[0]
    ordinary = notice.model_copy(
        update={
            "notice": ActivityNotice(),
            "is_cancellation_notice": False,
            "start_at": notice.notice.original_start_at,
            "start_has_time": True,
            "end_at": notice.notice.original_end_at,
            "uncertain_fields": [],
            "needs_user_confirmation": False,
        }
    )
    sent = []
    events.subscribe(ActivityChanged, sent.append)
    with session_factory.begin() as db:
        outcome = service.upsert_from_extraction(
            db, _raw(db, owner), ordinary, owner, _URL, batch_activity_count=1
        )
        target = db.get(Activity, outcome.activity_id)
        target.field_sources = {**target.field_sources, ActivityField.START.value: ValueSource.USER}
        assert outcome.created and target.status == "published"
    with session_factory.begin() as db:
        for _ in range(2):
            outcome = service.upsert_from_extraction(
                db, _raw(db, owner), notice, owner, _URL, batch_activity_count=1
            )
            assert not outcome.needs_user_confirmation
        assert outcome.changed_fields == []
        assert sent == []
    assert len(sent) == 1
    return owner, outcome.activity_id, ordinary, notice, sent


@pytest.mark.parametrize(
    ("path", "resumed"),
    [
        ("manual_end_change", True),
        ("manual_repeat_old_start", False),
        ("manual_title_only", False),
        ("auto_same_source_change", True),
        ("auto_same_source_old", False),
        ("auto_same_source_uncertain", False),
        ("explicit_notice_same_time", True),
        ("manual_merge_accept_new_end", True),
        ("manual_merge_keep_end", False),
    ],
)
def test_schedule_resume_requires_evidence(postponed, session_factory, path, resumed):
    owner, activity_id, ordinary, notice, sent = postponed
    new_end = ordinary.end_at + timedelta(minutes=30)
    with session_factory.begin() as db:
        if path.startswith("auto_"):
            changed = path != "auto_same_source_old"
            source = ordinary.model_copy(
                update={
                    "end_at": new_end if changed else ordinary.end_at,
                    "needs_user_confirmation": path == "auto_same_source_uncertain",
                }
            )
            outcome = service.upsert_from_extraction(
                db, _raw(db, owner), source, owner, _URL, batch_activity_count=1
            )
            assert outcome.activity_id == activity_id and outcome.decision == DuplicateDecision.SAME
            assert (ActivityField.START in outcome.changed_fields) is resumed
        elif path == "explicit_notice_same_time":
            source = notice.model_copy(
                update={
                    "start_at": ordinary.start_at,
                    "start_has_time": True,
                    "end_at": ordinary.end_at,
                    "uncertain_fields": [],
                    "needs_user_confirmation": False,
                }
            )
            outcome = service.upsert_from_extraction(
                db, _raw(db, owner), source, owner, _URL, batch_activity_count=1
            )
            assert outcome.activity_id == activity_id and outcome.changed_fields == [
                ActivityField.START
            ]
        elif path.startswith("manual_merge_"):
            source = Activity(
                title=ordinary.title,
                status="pending_confirmation",
                created_by=owner,
                start_at=ordinary.start_at,
                start_has_time=True,
                end_at=new_end,
                confidence_level="high",
                field_sources={field.value: ValueSource.USER for field in ActivityField},
            )
            db.add(source)
            db.flush()
            revision = service.merge_into(
                db,
                owner,
                source.id,
                activity_id,
                {ActivityField.END: "new" if resumed else "existing"},
            )
            assert (revision is not None) is resumed
        else:
            edit = {
                "manual_end_change": ActivityEdit(end_at=new_end),
                "manual_repeat_old_start": ActivityEdit(
                    start_at=ordinary.start_at, start_has_time=True
                ),
                "manual_title_only": ActivityEdit(title=ordinary.title + " bản đính chính"),
            }[path]
            service.apply_user_changes(db, owner, activity_id, edit, RevisionReason.SUBMITTER_EDIT)
        assert len(sent) == 1  # Nothing queued in this transaction has been dispatched yet.

    with session_factory() as db:
        saved = db.get(Activity, activity_id)
        assert saved.schedule_postponed is not resumed
        assert saved.start_at == ordinary.start_at
        assert saved.field_sources[ActivityField.START] == ValueSource.USER
        revisions = db.scalar(select(func.count()).select_from(ActivityRevision))
        assert revisions == len(sent)
        if resumed:
            assert len(sent) == 2
            assert sent[1].changed_fields[0] == ActivityField.START
            assert sent[1].changes[0].old["schedule_postponed"] is True
            assert saved.end_at == (
                ordinary.end_at if path == "explicit_notice_same_time" else new_end
            )
        else:
            assert all(ActivityField.START not in event.changed_fields for event in sent[1:])


def test_manual_invalid_schedule_rejected_without_mutation(postponed, session_factory):
    from app.core.errors import ValidationError

    owner, activity_id, ordinary, _, sent = postponed
    with session_factory() as db:
        with pytest.raises(ValidationError) as caught:
            service.apply_user_changes(
                db,
                owner,
                activity_id,
                ActivityEdit(end_at=ordinary.start_at - timedelta(minutes=30)),
                RevisionReason.SUBMITTER_EDIT,
            )
        assert "end" in caught.value.details
        assert "không được trước" in caught.value.details["end"]
        db.rollback()
    with session_factory() as db:
        saved = db.get(Activity, activity_id)
        assert saved.schedule_postponed is True
        assert saved.start_at == ordinary.start_at
        assert saved.end_at == ordinary.end_at
        assert db.scalar(select(func.count()).select_from(ActivityRevision)) == 1
        assert len(sent) == 1


def test_resume_rollback_keeps_hold_and_revision_count(postponed, session_factory):
    owner, activity_id, ordinary, _, sent = postponed
    with session_factory() as db:
        service.apply_user_changes(
            db,
            owner,
            activity_id,
            ActivityEdit(end_at=ordinary.end_at + timedelta(minutes=30)),
            RevisionReason.SUBMITTER_EDIT,
        )
        assert not db.get(Activity, activity_id).schedule_postponed
        db.rollback()
    with session_factory() as db:
        assert db.get(Activity, activity_id).schedule_postponed
        assert db.scalar(select(func.count()).select_from(ActivityRevision)) == 1
        assert len(sent) == 1
