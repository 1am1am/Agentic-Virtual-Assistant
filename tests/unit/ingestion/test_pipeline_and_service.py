"""Unit tests for M9 ingestion pipeline, hash reuse, SAVEPOINT isolation and poster validation (T9.1, T9.3, T9.9).

Owner: M9 | Layer: L5
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.contracts.activity import SimilarityBreakdown, UpsertOutcome
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    DuplicateDecision,
    ExtractionStatus,
    FetchStatus,
    PipelineOutcomeKind,
    RawStatus,
    UncertaintyCode,
    VerificationTaskType,
)
from app.contracts.extraction import (
    EligibilityConstraints,
    ExtractionResult,
    NormalizedActivity,
)
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.ingestion import pipeline as pipeline_mod
from app.modules.ingestion import poster as poster_mod
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.content import ValidationError
from app.modules.verification.tasks import (
    NotFoundError,
    plan_outcome_tasks_and_pipeline_outcome,
)


class FakeScalarResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None


class FakeNestedTx:
    def __init__(self, session: FakeSession) -> None:
        self._session = session
        self._snapshot_raws: dict[UUID, Any] = {}
        self._snapshot_tasks: list[Any] = []

    def __enter__(self) -> FakeNestedTx:
        self._snapshot_tasks = list(self._session.tasks)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            self._session.tasks = self._snapshot_tasks
        return False


class FakeSession:
    """In-memory session double supporting `add`, `flush`, `commit`, `begin_nested` and `scalars`."""

    def __init__(self) -> None:
        self.raws: list[RawAnnouncement] = []
        self.tasks: list[VerificationTask] = []
        self.committed: int = 0

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        pass

    def add(self, obj: Any) -> None:
        if isinstance(obj, RawAnnouncement) and obj not in self.raws:
            self.raws.append(obj)
        elif isinstance(obj, VerificationTask) and obj not in self.tasks:
            self.tasks.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.committed += 1

    def begin_nested(self) -> FakeNestedTx:
        return FakeNestedTx(self)

    def scalars(self, stmt: Any) -> FakeScalarResult:
        sql_str = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        if "FROM raw_announcements" in sql_str:
            rows = list(self.raws)
            for k, v in params.items():
                if "id" in k and isinstance(v, UUID):
                    rows = [r for r in rows if r.id == v]
                elif "content_hash" in k:
                    rows = [r for r in rows if r.content_hash == v]
                elif "status" in k:
                    rows = [r for r in rows if r.status == v]
                elif "extraction_prompt_version" in k:
                    rows = [r for r in rows if r.extraction_prompt_version == v]
            return FakeScalarResult(rows)
        if "FROM verification_tasks" in sql_str:
            rows = list(self.tasks)
            for k, v in params.items():
                if k.startswith("user_id"):
                    rows = [r for r in rows if r.user_id == v]
                elif k.startswith("type"):
                    rows = [r for r in rows if r.type == v]
                elif k.startswith("activity_id"):
                    rows = [r for r in rows if r.activity_id == v]
                elif k.startswith("status"):
                    rows = [r for r in rows if r.status == v]
            return FakeScalarResult(rows)
        return FakeScalarResult([])


def _sample_normalized_activity(
    title: str = "Hội thảo Khoa học Sinh viên 2026",
    uncertain: list[UncertainField] | None = None,
) -> NormalizedActivity:
    return NormalizedActivity(
        title=title,
        summary="Hội thảo khoa học thường niên.",
        organizer="Khoa CNTT",
        format=None,
        location_text="Hội trường I",
        campus_code="CS1",
        online_platform=None,
        start_at=datetime(2026, 11, 25, 1, 0, tzinfo=UTC),
        start_has_time=True,
        end_at=datetime(2026, 11, 25, 4, 0, tzinfo=UTC),
        sessions=[],
        attendance_requirement=AttendanceRequirement.ALL_SESSIONS,
        registration_url=None,
        registration_deadline=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[],
        required_evidence=None,
        tags=[],
        explicit_drl=[],
        is_cancellation_notice=False,
        is_past_event=False,
        confidence_level=ConfidenceLevel.HIGH if not uncertain else ConfidenceLevel.MEDIUM,
        missing_fields=[],
        warnings=[],
        uncertain_fields=uncertain or [],
        needs_user_confirmation=bool(uncertain),
        year_inferred=False,
        field_evidence={},
    )


def test_outcome_to_task_mapping_table_covers_all_5_branches() -> None:
    aid = uuid4()
    cand_id = uuid4()
    uf = [
        UncertainField(
            field=ActivityField.START,
            code=UncertaintyCode.YEAR_INFERRED,
            message_vi="Năm được suy đoán là 2026.",
        )
    ]

    # 1. created, published -> no task, created_published
    out1 = UpsertOutcome(
        decision=DuplicateDecision.DIFFERENT,
        activity_id=aid,
        created=True,
        status=ActivityStatus.PUBLISHED,
        candidate_activity_id=None,
        similarity=None,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=False,
    )
    tasks1, pipe1 = plan_outcome_tasks_and_pipeline_outcome(out1, [])
    assert tasks1 == []
    assert pipe1.kind == PipelineOutcomeKind.CREATED_PUBLISHED
    assert pipe1.activity_id == aid

    # 2. created, pending (uncertain) -> uncertain_fields task, needs_confirmation
    out2 = out1.model_copy(
        update={
            "status": ActivityStatus.PENDING_CONFIRMATION,
            "needs_user_confirmation": True,
        }
    )
    tasks2, pipe2 = plan_outcome_tasks_and_pipeline_outcome(out2, uf)
    assert len(tasks2) == 1
    assert tasks2[0].type == VerificationTaskType.UNCERTAIN_FIELDS
    assert tasks2[0].payload.uncertain_fields == uf
    assert pipe2.kind == PipelineOutcomeKind.NEEDS_CONFIRMATION

    # 3. POSSIBLE duplicate (+ uncertain_fields) -> possible_duplicate + uncertain_fields, needs_confirmation
    sim = SimilarityBreakdown(
        semantic=0.8,
        fuzzy_title=0.85,
        date=1.0,
        organizer=1.0,
        location=1.0,
        url=0.0,
        total=0.82,
    )
    out3 = out2.model_copy(
        update={
            "decision": DuplicateDecision.POSSIBLE,
            "candidate_activity_id": cand_id,
            "similarity": sim,
        }
    )
    tasks3, pipe3 = plan_outcome_tasks_and_pipeline_outcome(out3, uf)
    assert [t.type for t in tasks3] == [
        VerificationTaskType.POSSIBLE_DUPLICATE,
        VerificationTaskType.UNCERTAIN_FIELDS,
    ]
    assert tasks3[0].candidate_activity_id == cand_id
    assert pipe3.kind == PipelineOutcomeKind.NEEDS_CONFIRMATION

    # 4. SAME, no conflicts -> no task, merged ("Hoạt động này đã có")
    out4 = out1.model_copy(
        update={
            "decision": DuplicateDecision.SAME,
            "created": False,
            "needs_user_confirmation": False,
        }
    )
    tasks4, pipe4 = plan_outcome_tasks_and_pipeline_outcome(out4, [])
    assert tasks4 == []
    assert pipe4.kind == PipelineOutcomeKind.MERGED
    assert pipe4.message_vi == "Hoạt động này đã có"

    # 5. SAME with conflicts / cancellation_conflict -> conflicting_update, merged_needs_confirmation
    out5 = out4.model_copy(
        update={
            "cancellation_conflict": True,
            "needs_user_confirmation": True,
        }
    )
    tasks5, pipe5 = plan_outcome_tasks_and_pipeline_outcome(out5, [])
    assert len(tasks5) == 1
    assert tasks5[0].type == VerificationTaskType.CONFLICTING_UPDATE
    assert tasks5[0].payload.cancellation is True
    assert pipe5.kind == PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION


def test_submit_text_saves_before_pipeline_and_reuses_same_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    user1 = uuid4()
    user2 = uuid4()
    existing_aid = uuid4()

    linked_calls: list[tuple[UUID, UUID, str | None]] = []
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "link_source",
        lambda _db, aid, rid, url: linked_calls.append((aid, rid, url)),
    )

    text = "Thông báo tổ chức Hội thảo Khoa học Trí tuệ Nhân tạo năm 2026 tại Hội trường I cơ sở 1."
    sub1 = ingestion_service.submit_text(session, user1, text)  # type: ignore[arg-type]
    assert sub1.status == RawStatus.RECEIVED
    assert sub1.fetch_status == FetchStatus.NOT_APPLICABLE
    assert session.committed == 1

    # Simulate pipeline completing sub1 with current prompt version
    raw1 = session.raws[0]
    raw1.status = RawStatus.DONE.value
    raw1.extraction_prompt_version = ingestion_service._extraction_service.current_prompt_version()
    raw1.outcome = [
        {
            "kind": PipelineOutcomeKind.CREATED_PUBLISHED.value,
            "activity_id": str(existing_aid),
            "message_vi": "Đã tạo",
        }
    ]

    # Submit identical text again -> should reuse previous result without re-running pipeline
    sub2 = ingestion_service.submit_text(
        session,
        user2,
        "  Thông báo tổ chức Hội thảo Khoa học Trí tuệ Nhân tạo năm 2026 tại Hội trường I cơ sở 1.  ",
        source_url="https://fit.hcmus.edu.vn/hoi-thao?fbclid=123",
    )  # type: ignore[arg-type]
    assert sub2.status == RawStatus.DONE
    assert len(sub2.outcomes) == 1
    assert sub2.outcomes[0].kind == PipelineOutcomeKind.REUSED_PREVIOUS
    assert sub2.outcomes[0].activity_id == existing_aid
    assert len(linked_calls) == 1
    assert linked_calls[0][0] == existing_aid

    # get_submission enforces ownership (user1 cannot view user2's submission)
    with pytest.raises(NotFoundError):
        ingestion_service.get_submission(session, user1, sub2.raw_announcement_id)  # type: ignore[arg-type]


def test_pipeline_savepoint_isolates_failing_activity_and_keeps_successful_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    user_id = uuid4()
    raw_row = RawAnnouncement(
        id=uuid4(),
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text="Thông báo chuỗi 2 hoạt động sinh viên Khoa CNTT năm 2026.",
        content_hash="abc123",
        reference_date=date(2026, 11, 19),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_row)

    act1 = _sample_normalized_activity("Hoạt động 1: Thành công")
    act2 = _sample_normalized_activity("Hoạt động 2: Lỗi DB")
    aid1 = uuid4()

    def fake_extract(_db: Any, raw_dto: Any) -> ExtractionResult:
        return ExtractionResult(
            raw_announcement_id=raw_dto.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Có 2 hoạt động",
            activities=[act1, act2],
        )

    def fake_upsert(
        _db: Any,
        _raw_id: UUID,
        norm: NormalizedActivity,
        _submitter: UUID | None,
        _url: str | None,
    ) -> UpsertOutcome:
        if "Lỗi" in norm.title:
            raise RuntimeError("Simulated DB error inside second activity SAVEPOINT")
        return UpsertOutcome(
            decision=DuplicateDecision.DIFFERENT,
            activity_id=aid1,
            created=True,
            status=ActivityStatus.PUBLISHED,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )

    monkeypatch.setattr(pipeline_mod, "_extract_fn_override", fake_extract)
    monkeypatch.setattr(pipeline_mod._catalog_service, "upsert_from_extraction", fake_upsert)

    pipeline_mod.process_raw_announcement_in_session(session, raw_row.id)  # type: ignore[arg-type]
    assert raw_row.status == RawStatus.DONE.value
    assert raw_row.extraction_prompt_version == "extraction/v1"
    assert len(raw_row.outcome) == 2
    assert raw_row.outcome[0]["kind"] == PipelineOutcomeKind.CREATED_PUBLISHED.value
    assert raw_row.outcome[0]["activity_id"] == str(aid1)
    assert raw_row.outcome[1]["kind"] == PipelineOutcomeKind.FAILED.value


def test_poster_validation_magic_bytes_and_size_limit() -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    assert poster_mod.validate_poster_bytes(png_bytes, "image/png") == "image/png"

    with pytest.raises(ValidationError):
        poster_mod.validate_poster_bytes(b"not-an-image-at-all", "image/png")

    with pytest.raises(ValidationError):
        poster_mod.validate_poster_bytes(
            b"\x89PNG\r\n\x1a\n" + b"\x00" * (poster_mod.POSTER_MAX_BYTES + 1),
            "image/png",
        )
