"""Unit tests for M9 ingestion pipeline, hash reuse, SAVEPOINT isolation and poster validation (T9.1, T9.3, T9.9).

Owner: M9 | Layer: L5
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md §9
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.config import Settings, get_settings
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
from app.contracts.ingestion import FetchResult
from app.models.ingestion import RawAnnouncement
from app.models.verification import VerificationTask
from app.modules.extraction import service as extraction_service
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
    settings = get_settings().model_copy(
        update={"extraction_provider": "gemini", "jev_gemini_assist": False}
    )
    monkeypatch.setattr(extraction_service, "get_settings", lambda: settings)

    linked_calls: list[tuple[UUID, UUID, str | None]] = []
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "link_source",
        lambda _db, aid, rid, url: linked_calls.append((aid, rid, url)),
    )
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "get_activity_for_admin",
        lambda _db, _aid: SimpleNamespace(status=ActivityStatus.PUBLISHED, created_by=user1),
    )

    text = "Thông báo tổ chức Hội thảo Khoa học Trí tuệ Nhân tạo năm 2026 tại Hội trường I cơ sở 1."
    sub1 = ingestion_service.submit_text(session, user1, text)  # type: ignore[arg-type]
    assert sub1.status == RawStatus.RECEIVED
    assert sub1.fetch_status == FetchStatus.NOT_APPLICABLE
    assert session.committed == 1

    # Simulate pipeline completing sub1 with current prompt version
    raw1 = session.raws[0]
    raw1.status = RawStatus.DONE.value
    raw1.extraction_prompt_version = extraction_service.current_prompt_version()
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

    # Cutover submits a new extraction instead of reusing a result from the old version.
    settings = settings.model_copy(update={"extraction_provider": "jev"})
    after_cutover = ingestion_service.submit_text(session, user2, text)  # type: ignore[arg-type]
    assert after_cutover.status == RawStatus.RECEIVED
    assert not after_cutover.outcomes
    assert len(linked_calls) == 1

    # Rollback can still reuse the previously published Gemini result.
    settings = settings.model_copy(update={"extraction_provider": "gemini"})
    after_rollback = ingestion_service.submit_text(session, user2, text)  # type: ignore[arg-type]
    assert after_rollback.status == RawStatus.DONE
    assert after_rollback.outcomes[0].kind == PipelineOutcomeKind.REUSED_PREVIOUS
    assert after_rollback.outcomes[0].activity_id == existing_aid

    # get_submission enforces ownership (user1 cannot view user2's submission)
    with pytest.raises(NotFoundError):
        ingestion_service.get_submission(session, user1, sub2.raw_announcement_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("through_url", [False, True])
def test_submission_hash_reuse_stays_with_the_canary_prompt_version(
    monkeypatch: pytest.MonkeyPatch, through_url: bool
) -> None:
    session = FakeSession()
    regular, enrolled = uuid4(), uuid4()
    settings = Settings(
        _env_file=None, extraction_provider="gemini", jev_canary_user_ids=frozenset({enrolled})
    )
    monkeypatch.setattr(pipeline_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(extraction_service, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_service._catalog_service, "link_source", lambda *_args: None)
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "get_activity_for_admin",
        lambda *_args: SimpleNamespace(status=ActivityStatus.PUBLISHED, created_by=regular),
    )
    monkeypatch.setattr(
        ingestion_service._catalog_service, "find_by_canonical_url", lambda *_a, **_kw: None
    )
    text = "Thông báo tổ chức hội thảo khoa học cho sinh viên tại hội trường I cơ sở 1."
    url = "https://fit.hcmus.edu.vn/hoi-thao"
    fetched = FetchResult(
        status=FetchStatus.OK,
        final_url=url,
        text=text,
        published_date=None,
        error_code=None,
        error_vi=None,
    )
    monkeypatch.setattr(ingestion_service, "fetch_url", lambda _url: fetched)

    for user_id, version, activity_id in (
        (regular, "extraction/v7", uuid4()),
        (enrolled, "extraction/v23", uuid4()),
    ):
        first = ingestion_service.submit_text(session, user_id, text)  # type: ignore[arg-type]
        assert first.status == RawStatus.RECEIVED
        pending = next(row for row in session.raws if row.id == first.raw_announcement_id)
        pending.status = RawStatus.DONE.value
        pending.extraction_prompt_version = version
        pending.outcome = [
            {
                "kind": PipelineOutcomeKind.CREATED_PUBLISHED.value,
                "activity_id": str(activity_id),
            }
        ]

        submit = ingestion_service.submit_url if through_url else ingestion_service.submit_text
        repeated = submit(session, user_id, url if through_url else text)  # type: ignore[arg-type]
        assert repeated.status == RawStatus.DONE
        assert repeated.outcomes[0].kind == PipelineOutcomeKind.REUSED_PREVIOUS
        assert repeated.outcomes[0].activity_id == activity_id
        stored = next(row for row in session.raws if row.id == repeated.raw_announcement_id)
        assert stored.extraction_prompt_version == version

    settings = settings.model_copy(update={"jev_canary_user_ids": frozenset()})
    after = submit(session, enrolled, url if through_url else text)  # type: ignore[arg-type]
    stored = next(row for row in session.raws if row.id == after.raw_announcement_id)
    assert stored.extraction_prompt_version == "extraction/v7"
    assert after.outcomes[0].activity_id == UUID(session.raws[0].outcome[0]["activity_id"])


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


def _fake_structured(seen: dict[str, Any], text: str | None) -> Any:
    from app.llm.schema import LLMResult

    def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return LLMResult(
            value=kwargs["schema"](text=text),
            model_id="fake",
            prompt_version=kwargs["prompt_version"],
            cache_hit=False,
            latency_ms=1,
        )

    return fake


def test_submit_poster_sends_the_image_itself_to_the_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug fix: /submit/poster used to send only a "[image/png:N bytes]" text, never the image."""
    from app.llm import gateway
    from app.llm.schema import Part

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    seen: dict[str, Any] = {}
    text = "Hội thảo Trí tuệ nhân tạo tại Hội trường I, 08:00 ngày 20/12/2026"
    monkeypatch.setattr(gateway, "generate_structured", _fake_structured(seen, text))
    session = FakeSession()

    ingestion_service.submit_poster(session, uuid4(), png, "image/png")  # type: ignore[arg-type]

    assert seen["user_content"] == [Part(mime_type="image/png", data=png)]
    assert seen["prompt_version"] == "poster/v2"
    assert session.raws[0].raw_text is not None and session.raws[0].raw_text.startswith("Hội thảo")
    assert session.raws[0].input_type == "poster"


def test_submit_poster_without_readable_text_asks_for_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm import gateway

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    monkeypatch.setattr(gateway, "generate_structured", _fake_structured({}, None))
    session = FakeSession()
    with pytest.raises(ValidationError, match="Không đọc được chữ"):
        ingestion_service.submit_poster(session, uuid4(), png, "image/png")  # type: ignore[arg-type]
    assert session.raws == []


def test_b01_pipeline_passes_batch_activity_count_for_multi_activity_and_multi_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B01: Two activities sharing URL/day pass batch_activity_count=2; one multi-session activity passes 1."""
    from app.contracts.extraction import NormalizedSession

    session = FakeSession()
    user_id = uuid4()
    url = "https://fit.hcmus.edu.vn/chuoi-su-kien-2026"

    raw_multi = RawAnnouncement(
        id=uuid4(),
        input_type="url",
        submitted_by=user_id,
        url=url,
        raw_text="Thông báo tổ chức Hội thảo A và Cuộc thi B trong cùng ngày 25/11/2026.",
        content_hash="hash_multi",
        reference_date=date(2026, 11, 20),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.OK.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_multi)

    act_a = _sample_normalized_activity("Hội thảo A")
    act_b = _sample_normalized_activity("Cuộc thi B")

    recorded_calls: list[tuple[str, int | None, str | None]] = []

    def fake_upsert_with_batch(
        _db: Any,
        _raw_id: UUID,
        norm: NormalizedActivity,
        _submitter: UUID | None,
        source_url: str | None,
        *,
        batch_activity_count: int | None = None,
    ) -> UpsertOutcome:
        recorded_calls.append((norm.title, batch_activity_count, source_url))
        return UpsertOutcome(
            decision=DuplicateDecision.DIFFERENT,
            activity_id=uuid4(),
            created=True,
            status=ActivityStatus.PUBLISHED,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )

    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="2 hoạt động",
            activities=[act_a, act_b],
        ),
    )
    monkeypatch.setattr(
        pipeline_mod._catalog_service, "upsert_from_extraction", fake_upsert_with_batch
    )

    pipeline_mod.process_raw_announcement_in_session(session, raw_multi.id)  # type: ignore[arg-type]
    assert raw_multi.status == RawStatus.DONE.value
    assert recorded_calls == [
        ("Hội thảo A", 2, url),
        ("Cuộc thi B", 2, url),
    ]

    # Re-running already-DONE raw announcement is a strict no-op (idempotent rerun)
    pipeline_mod.process_raw_announcement_in_session(session, raw_multi.id)  # type: ignore[arg-type]
    assert len(recorded_calls) == 2

    # Single activity with multiple sessions still counts as 1 item (batch_activity_count=1)
    recorded_calls.clear()
    raw_single_multisession = RawAnnouncement(
        id=uuid4(),
        input_type="url",
        submitted_by=user_id,
        url=url,
        raw_text="Khóa tập huấn kỹ năng nghiên cứu khoa học gồm 2 buổi sáng và chiều.",
        content_hash="hash_single_ms",
        reference_date=date(2026, 11, 20),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.OK.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_single_multisession)

    act_multisession = _sample_normalized_activity("Khóa tập huấn 2 buổi").model_copy(
        update={
            "sessions": [
                NormalizedSession(
                    label="Buổi 1",
                    start_at=datetime(2026, 11, 25, 1, 0, tzinfo=UTC),
                    start_has_time=True,
                    end_at=datetime(2026, 11, 25, 4, 0, tzinfo=UTC),
                    location_text="Phòng I.23",
                    campus_code="CS1",
                ),
                NormalizedSession(
                    label="Buổi 2",
                    start_at=datetime(2026, 11, 26, 1, 0, tzinfo=UTC),
                    start_has_time=True,
                    end_at=datetime(2026, 11, 26, 4, 0, tzinfo=UTC),
                    location_text="Phòng I.23",
                    campus_code="CS1",
                ),
            ]
        }
    )
    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="1 hoạt động 2 buổi",
            activities=[act_multisession],
        ),
    )

    pipeline_mod.process_raw_announcement_in_session(session, raw_single_multisession.id)  # type: ignore[arg-type]
    assert recorded_calls == [("Khóa tập huấn 2 buổi", 1, url)]


def test_old_url_with_one_activity_shortcut_then_refetch_adds_second_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a URL had 1 activity A and the author edits the article to add B, refetch processes both."""
    from app.contracts.ingestion import FetchResult
    from tests.unit.verification.test_tasks_forms_feedback_jobs import _make_activity_dto

    session = FakeSession()
    user_id = uuid4()
    url = "https://fit.hcmus.edu.vn/thong-bao-cap-nhat"
    aid_a = uuid4()
    aid_b = uuid4()

    # 1. While catalog has only Activity A, submit_url takes early shortcut (find_by_canonical_url -> aid_a)
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "find_by_canonical_url",
        lambda _db, _url, *, viewer_user_id=None: aid_a,
    )
    sub_shortcut = ingestion_service.submit_url(session, user_id, url)  # type: ignore[arg-type]
    assert sub_shortcut.status == RawStatus.DONE
    assert len(sub_shortcut.outcomes) == 1
    assert sub_shortcut.outcomes[0].kind == PipelineOutcomeKind.MERGED
    assert sub_shortcut.outcomes[0].activity_id == aid_a

    # 2. Student clicks "Kiểm tra cập nhật" (refetch_activity_source) after article was edited to add B
    act_a_dto = _make_activity_dto(aid_a, created_by=user_id).model_copy(
        update={"canonical_url": url, "source_urls": [url]}
    )
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: act_a_dto,
    )
    monkeypatch.setattr(
        ingestion_service,
        "fetch_url",
        lambda _u: FetchResult(
            status=FetchStatus.OK,
            text="Nội dung bài viết đã cập nhật thêm Cuộc thi B bên cạnh Hội thảo A tại Khoa CNTT.",
            final_url=url,
            published_date=date(2026, 11, 21),
            error_code=None,
            error_vi=None,
        ),
    )

    refetch_sub = ingestion_service.refetch_activity_source(session, user_id, aid_a)  # type: ignore[arg-type]
    assert refetch_sub.status == RawStatus.RECEIVED

    norm_a = _sample_normalized_activity("Hội thảo A")
    norm_b = _sample_normalized_activity("Cuộc thi B")
    batch_counts_seen: list[int | None] = []

    def fake_upsert_refetch(
        _db: Any,
        _raw_id: UUID,
        norm: NormalizedActivity,
        _submitter: UUID | None,
        _source_url: str | None,
        *,
        batch_activity_count: int | None = None,
    ) -> UpsertOutcome:
        batch_counts_seen.append(batch_activity_count)
        if norm.title == "Hội thảo A":
            return UpsertOutcome(
                decision=DuplicateDecision.SAME,
                activity_id=aid_a,
                created=False,
                status=ActivityStatus.PUBLISHED,
                candidate_activity_id=None,
                similarity=None,
                changed_fields=[],
                conflicts=[],
                cancellation_conflict=False,
                needs_user_confirmation=False,
            )
        return UpsertOutcome(
            decision=DuplicateDecision.DIFFERENT,
            activity_id=aid_b,
            created=True,
            status=ActivityStatus.PUBLISHED,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=False,
        )

    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Bài cập nhật có 2 hoạt động",
            activities=[norm_a, norm_b],
        ),
    )
    monkeypatch.setattr(
        pipeline_mod._catalog_service, "upsert_from_extraction", fake_upsert_refetch
    )

    pipeline_mod.process_raw_announcement_in_session(
        session,
        refetch_sub.raw_announcement_id,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(
        ingestion_service._catalog_service,
        "submission_posts",
        lambda db, user, *, linked_ids: [
            _make_activity_dto(aid, created_by=user_id) for aid in linked_ids
        ],
    )
    after_refetch = ingestion_service.get_submission(
        session,
        user_id,
        refetch_sub.raw_announcement_id,  # type: ignore[arg-type]
    )
    assert after_refetch.status == RawStatus.DONE
    assert batch_counts_seen == [2, 2]
    assert [o.kind for o in after_refetch.outcomes] == [
        PipelineOutcomeKind.MERGED,
        PipelineOutcomeKind.CREATED_PUBLISHED,
    ]
    assert [o.activity_id for o in after_refetch.outcomes] == [aid_a, aid_b]


def test_b02_missing_embedding_possible_and_targetless_notice_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B02 keeps POSSIBLE with new pending ID + old candidate ID; targetless notice returns submission-level outcome."""
    from types import SimpleNamespace

    session = FakeSession()
    user_id = uuid4()
    new_pending_id = uuid4()
    old_candidate_id = uuid4()

    # 1. B02: missing embedding downgraded to POSSIBLE
    sim_b02 = SimilarityBreakdown(
        semantic=0.0,
        fuzzy_title=0.92,
        date=1.0,
        organizer=1.0,
        location=1.0,
        url=0.0,
        total=0.95,
    )
    out_b02 = UpsertOutcome(
        decision=DuplicateDecision.POSSIBLE,
        activity_id=new_pending_id,
        created=True,
        status=ActivityStatus.PENDING_CONFIRMATION,
        candidate_activity_id=old_candidate_id,
        similarity=sim_b02,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=True,
    )
    specs_b02, pipe_b02 = plan_outcome_tasks_and_pipeline_outcome(out_b02, [])
    assert len(specs_b02) == 1
    assert specs_b02[0].type == VerificationTaskType.POSSIBLE_DUPLICATE
    assert specs_b02[0].candidate_activity_id == old_candidate_id
    assert specs_b02[0].payload.similarity == sim_b02
    assert pipe_b02.kind == PipelineOutcomeKind.NEEDS_CONFIRMATION
    assert pipe_b02.activity_id == new_pending_id

    # 2. Targetless notice (no matching activity in catalog -> no task created, submission outcome explains reason)
    targetless_outcome = SimpleNamespace(
        decision=DuplicateDecision.DIFFERENT,
        activity_id=None,
        created=False,
        status=None,
        candidate_activity_id=None,
        similarity=None,
        changed_fields=[],
        conflicts=[],
        cancellation_conflict=False,
        needs_user_confirmation=False,
        notice_target_missing=True,
    )
    raw_notice = RawAnnouncement(
        id=uuid4(),
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text="Thông báo hoãn hội thảo chưa từng có trong danh mục cho đến khi có thông báo mới.",
        content_hash="hash_targetless",
        reference_date=date(2026, 11, 21),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_notice)

    monkeypatch.setattr(
        pipeline_mod,
        "_extract_fn_override",
        lambda _db, raw: ExtractionResult(
            raw_announcement_id=raw.id,
            extraction_run_id=uuid4(),
            prompt_version="extraction/v1",
            status=ExtractionStatus.OK,
            is_activity=True,
            detection_reason="Notice hủy/hoãn",
            activities=[_sample_normalized_activity("Thông báo hoãn hội thảo X")],
        ),
    )
    monkeypatch.setattr(
        pipeline_mod._catalog_service,
        "upsert_from_extraction",
        lambda *_args, **_kwargs: targetless_outcome,
    )

    pipeline_mod.process_raw_announcement_in_session(session, raw_notice.id)  # type: ignore[arg-type]
    assert raw_notice.status == RawStatus.DONE.value
    assert len(session.tasks) == 0
    assert len(raw_notice.outcome) == 1
    assert raw_notice.outcome[0]["kind"] == PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND.value
    assert raw_notice.outcome[0]["activity_id"] is None
    assert "Không tìm thấy hoạt động gốc" in raw_notice.outcome[0]["message_vi"]

    # 3. Contracts 1.3.1: M6 raises NoticeTargetNotFoundError -> caught outside SAVEPOINT -> NOTICE_TARGET_NOT_FOUND
    from app.core.errors import NoticeTargetNotFoundError

    raw_notice_err = RawAnnouncement(
        id=uuid4(),
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text="Thông báo hủy hội thảo không có trong danh mục.",
        content_hash="hash_targetless_err",
        reference_date=date(2026, 11, 21),
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_notice_err)

    def _raise_notice_target_not_found(*_a: Any, **_kw: Any) -> UpsertOutcome:
        raise NoticeTargetNotFoundError(
            message_vi="Không tìm thấy hoạt động gốc để áp dụng thông báo hủy."
        )

    monkeypatch.setattr(
        pipeline_mod._catalog_service,
        "upsert_from_extraction",
        _raise_notice_target_not_found,
    )
    pipeline_mod.process_raw_announcement_in_session(session, raw_notice_err.id)  # type: ignore[arg-type]
    assert raw_notice_err.status == RawStatus.DONE.value
    assert len(raw_notice_err.outcome) == 1
    assert raw_notice_err.outcome[0]["kind"] == PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND.value
    assert raw_notice_err.outcome[0]["activity_id"] is None


def test_t2_7_handoff_fixtures_pipeline_task_planning_and_batch_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M9 pipeline against all 4 T2.7 handoff ExtractionResult fixtures (cancelled, postponed-with-date, postponed-no-date, mixed-link)."""
    import json
    from pathlib import Path

    from app.contracts.enums import NoticeKind

    repo_root = Path(__file__).resolve().parents[3]
    handoff_dir = repo_root / "tests" / "fixtures" / "llm" / "extraction" / "t2-7-handoff"
    inputs_path = repo_root / "tests" / "fixtures" / "llm" / "extraction" / "t2-7-inputs.json"
    inputs_data = json.loads(inputs_path.read_text(encoding="utf-8"))
    ref_date = date.fromisoformat(inputs_data["reference_date"])

    def _load_handoff(name: str) -> ExtractionResult:
        raw_json = (handoff_dir / f"{name}.json").read_text(encoding="utf-8")
        return ExtractionResult.model_validate_json(raw_json)

    workshop_id = uuid4()
    showcase_id = uuid4()
    user_id = uuid4()
    orig_start = datetime(2026, 11, 21, 1, 0, tzinfo=UTC)
    orig_end = datetime(2026, 11, 21, 4, 0, tzinfo=UTC)

    # 1. Cancelled: match 21/11 original slot -> CONFLICTING_UPDATE with notice_kind=CANCELLED, notice_edit=None
    session = FakeSession()
    res_cancelled = _load_handoff("cancelled")
    raw_cancelled = RawAnnouncement(
        id=res_cancelled.raw_announcement_id,
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text=inputs_data["cases"]["cancelled"],
        content_hash="t27_cancelled",
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_cancelled)

    seen_calls: list[
        tuple[str, NoticeKind, datetime | None, datetime | None, int | None, str | None]
    ] = []

    def fake_upsert(
        _db: Any,
        _raw_id: UUID,
        norm: NormalizedActivity,
        _submitter: UUID | None,
        source_url: str | None,
        *,
        batch_activity_count: int | None = None,
    ) -> UpsertOutcome:
        seen_calls.append(
            (
                norm.title,
                norm.notice.kind,
                norm.notice.original_start_at,
                norm.notice.original_end_at,
                batch_activity_count,
                source_url,
            )
        )
        if norm.is_cancellation_notice:
            assert norm.notice.original_start_at == orig_start
            return UpsertOutcome(
                decision=DuplicateDecision.SAME,
                activity_id=workshop_id,
                created=False,
                status=ActivityStatus.PUBLISHED,
                candidate_activity_id=None,
                similarity=None,
                changed_fields=[],
                conflicts=[],
                cancellation_conflict=True,
                needs_user_confirmation=True,
                notice_target_ids=[],
            )
        return UpsertOutcome(
            decision=DuplicateDecision.DIFFERENT,
            activity_id=showcase_id,
            created=True,
            status=ActivityStatus.PENDING_CONFIRMATION,
            candidate_activity_id=None,
            similarity=None,
            changed_fields=[],
            conflicts=[],
            cancellation_conflict=False,
            needs_user_confirmation=True,
        )

    monkeypatch.setattr(pipeline_mod._catalog_service, "upsert_from_extraction", fake_upsert)
    monkeypatch.setattr(pipeline_mod, "_extract_fn_override", lambda _db, _raw: res_cancelled)

    pipeline_mod.process_raw_announcement_in_session(session, raw_cancelled.id)  # type: ignore[arg-type]
    assert raw_cancelled.status == RawStatus.DONE.value
    assert raw_cancelled.extraction_prompt_version == "extraction/v7"
    assert seen_calls == [
        ("Hội thảo Dữ liệu Mở", NoticeKind.CANCELLED, orig_start, orig_end, 1, None)
    ]
    assert len(session.tasks) == 1
    task_cancelled = pipeline_mod._verification_service.row_to_task_dto(session.tasks[0])  # type: ignore[attr-defined]
    assert task_cancelled.type == VerificationTaskType.CONFLICTING_UPDATE
    assert task_cancelled.activity_id == workshop_id
    assert task_cancelled.payload.cancellation is True
    assert task_cancelled.payload.notice_kind == NoticeKind.CANCELLED
    assert task_cancelled.payload.notice_target_ids == []
    assert task_cancelled.payload.notice_edit is None

    # 2. Postponed with date: match 21/11 and propose the new 28/11 start and end (original schedule stays outside edit)
    session = FakeSession()
    seen_calls.clear()
    res_postponed_date = _load_handoff("postponed-with-date")
    raw_postponed_date = RawAnnouncement(
        id=res_postponed_date.raw_announcement_id,
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text=inputs_data["cases"]["postponed-with-date"],
        content_hash="t27_postponed_date",
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_postponed_date)
    monkeypatch.setattr(pipeline_mod, "_extract_fn_override", lambda _db, _raw: res_postponed_date)

    pipeline_mod.process_raw_announcement_in_session(session, raw_postponed_date.id)  # type: ignore[arg-type]
    assert seen_calls == [
        ("Hội thảo Dữ liệu Mở", NoticeKind.POSTPONED, orig_start, orig_end, 1, None)
    ]
    assert len(session.tasks) == 1
    task_postponed_date = pipeline_mod._verification_service.row_to_task_dto(session.tasks[0])  # type: ignore[attr-defined]
    assert task_postponed_date.activity_id == workshop_id
    assert task_postponed_date.payload.notice_kind == NoticeKind.POSTPONED
    assert task_postponed_date.payload.notice_target_ids == []
    assert task_postponed_date.payload.notice_edit is not None
    assert task_postponed_date.payload.notice_edit.model_fields_set == {
        "start_at",
        "start_has_time",
        "end_at",
    }
    assert task_postponed_date.payload.notice_edit.start_at == datetime(
        2026, 11, 28, 2, 0, tzinfo=UTC
    )
    assert task_postponed_date.payload.notice_edit.start_has_time is True
    assert task_postponed_date.payload.notice_edit.end_at == datetime(
        2026, 11, 28, 5, 0, tzinfo=UTC
    )

    # 3. Postponed without date: match 21/11 and preserve existing schedule (notice_edit is None)
    session = FakeSession()
    seen_calls.clear()
    res_postponed_no_date = _load_handoff("postponed-no-date")
    raw_postponed_no_date = RawAnnouncement(
        id=res_postponed_no_date.raw_announcement_id,
        input_type="text",
        submitted_by=user_id,
        url=None,
        raw_text=inputs_data["cases"]["postponed-no-date"],
        content_hash="t27_postponed_no_date",
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_postponed_no_date)
    monkeypatch.setattr(
        pipeline_mod, "_extract_fn_override", lambda _db, _raw: res_postponed_no_date
    )

    pipeline_mod.process_raw_announcement_in_session(session, raw_postponed_no_date.id)  # type: ignore[arg-type]
    assert seen_calls == [
        ("Hội thảo Dữ liệu Mở", NoticeKind.POSTPONED, orig_start, orig_end, 1, None)
    ]
    assert len(session.tasks) == 1
    task_postponed_no_date = pipeline_mod._verification_service.row_to_task_dto(session.tasks[0])  # type: ignore[attr-defined]
    assert task_postponed_no_date.activity_id == workshop_id
    assert task_postponed_no_date.payload.notice_kind == NoticeKind.POSTPONED
    assert task_postponed_no_date.payload.notice_target_ids == []
    assert task_postponed_no_date.payload.notice_edit is None

    # 4. Two activities, one cancelled (mixed-link): batch_activity_count=2 with https://example.org/campus-notice
    session = FakeSession()
    seen_calls.clear()
    shared_url = "https://example.org/campus-notice"
    res_mixed = _load_handoff("mixed-link")
    raw_mixed = RawAnnouncement(
        id=res_mixed.raw_announcement_id,
        input_type="url",
        submitted_by=user_id,
        url=shared_url,
        raw_text=inputs_data["cases"]["mixed-link"],
        content_hash="t27_mixed_link",
        reference_date=ref_date,
        extraction_prompt_version=None,
        fetch_status=FetchStatus.OK.value,
        fetch_error=None,
        status=RawStatus.RECEIVED.value,
        outcome=[],
    )
    session.add(raw_mixed)
    monkeypatch.setattr(pipeline_mod, "_extract_fn_override", lambda _db, _raw: res_mixed)

    pipeline_mod.process_raw_announcement_in_session(session, raw_mixed.id)  # type: ignore[arg-type]
    assert seen_calls == [
        ("Hội thảo Dữ liệu Mở", NoticeKind.CANCELLED, orig_start, None, 2, shared_url),
        ("Ngày hội Dự án Sinh viên", NoticeKind.NONE, None, None, 2, shared_url),
    ]
    assert [o["kind"] for o in raw_mixed.outcome] == [
        PipelineOutcomeKind.MERGED_NEEDS_CONFIRMATION.value,
        PipelineOutcomeKind.NEEDS_CONFIRMATION.value,
    ]
    assert [o["activity_id"] for o in raw_mixed.outcome] == [
        str(workshop_id),
        str(showcase_id),
    ]
    assert len(session.tasks) == 2
    t_workshop = pipeline_mod._verification_service.row_to_task_dto(session.tasks[0])  # type: ignore[attr-defined]
    t_showcase = pipeline_mod._verification_service.row_to_task_dto(session.tasks[1])  # type: ignore[attr-defined]
    assert t_workshop.activity_id == workshop_id
    assert t_workshop.type == VerificationTaskType.CONFLICTING_UPDATE
    assert t_workshop.payload.cancellation is True
    assert t_workshop.payload.notice_kind == NoticeKind.CANCELLED
    assert t_showcase.activity_id == showcase_id
    assert t_showcase.type == VerificationTaskType.UNCERTAIN_FIELDS
    assert t_showcase.payload.cancellation is False
    assert t_showcase.payload.notice_kind is None
