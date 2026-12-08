"""Unit tests for T5.5 tagger prep functions and T5.6 ĐRL panel partial.

Owner: M5 | Status: implemented
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.activity import ActivityDTO, EligibilityConstraints
from app.contracts.common import CurrentUser
from app.contracts.drl import (
    AwardOptionDTO,
    CategoryDTO,
    EvaluationDTO,
    RegulationDTO,
    TaggerOutputLLM,
)
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ActivityTag,
    AttendanceRequirement,
    ConfidenceLevel,
    DRLBasis,
    LLMPurpose,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    TermScope,
    ValueSource,
)
from app.core.deps import get_db, require_user
from app.core.errors import LLMUnavailableError
from app.llm.fake import FakeLLM
from app.llm.gateway import install_memory_stores, reset_gateway
from app.llm.logging import capture_payloads
from app.modules.drl import web
from app.modules.drl.tagger import (
    JEV_PROMPT_VERSION,
    build_tagger_payload,
    fallback_tags,
    filter_tagger_output,
    tag_activity,
)


def _make_activity() -> ActivityDTO:
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    return ActivityDTO(
        id=uuid4(),
        title="Ngày hội Hiến máu HCMUS",
        summary="Hiến máu tình nguyện tại sảnh I",
        organizer="Đoàn trường KHTN",
        format=ActivityFormat.OFFLINE,
        campus_code=None,
        start_at=now,
        start_has_time=True,
        end_at=None,
        registration_deadline=None,
        tags=[ActivityTag.BLOOD_DONATION],
        status=ActivityStatus.PUBLISHED,
        overall_basis=OverallBasis.MIXED,
        location_text="Sảnh I",
        online_platform=None,
        sessions=[],
        attendance_requirement=AttendanceRequirement.UNKNOWN,
        registration_url=None,
        eligibility=EligibilityConstraints(),
        roles_offered=[ParticipantRole.PARTICIPANT],
        required_evidence=None,
        explicit_drl=[],
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        year_inferred=False,
        field_evidence={},
        field_sources={ActivityField.EXPLICIT_DRL: ValueSource.USER},
        created_by=uuid4(),
        confirmed_by=uuid4(),
        confirmed_at=now,
        canonical_url=None,
        source_urls=[],
        created_at=now,
        updated_at=now,
    )


def _make_regulation() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="HCMUS-2026",
        name="Quy định ĐRL",
        is_test_fixture=False,
        term_scope=TermScope.SEMESTER,
        categories=[CategoryDTO(code="C3", name="CT-XH", max_points=20.0, position=3)],
        rules=[],
        features=["blood_donation", "volunteer"],
        total_max=100.0,
    )


def test_build_tagger_payload_excludes_personal_fields_and_wraps_untrusted() -> None:
    act = _make_activity()
    reg = _make_regulation()

    payload = build_tagger_payload(act, reg)

    assert "Ngày hội Hiến máu HCMUS" in payload
    assert "blood_donation" in payload
    assert str(act.created_by) not in payload
    assert str(act.confirmed_by) not in payload
    assert "field_sources" not in payload
    assert "<untrusted" in payload or "<announcement" in payload


def test_filter_tagger_output_drops_unknown_and_duplicate_features() -> None:
    reg = _make_regulation()
    raw = TaggerOutputLLM(
        features=["volunteer", "invented_feature", "volunteer", "blood_donation"],
        organizer_level=OrganizerLevel.UNIVERSITY,
        evidence=["Hiến máu tình nguyện"],
    )

    filtered = filter_tagger_output(raw, reg)

    assert filtered.features == ["volunteer", "blood_donation"]
    assert filtered.organizer_level == OrganizerLevel.UNIVERSITY
    assert filtered.evidence == ["Hiến máu tình nguyện"]


def test_fallback_tags_maps_activity_tags_without_regulation_helper() -> None:
    feats, org_lvl = fallback_tags(_make_activity(), _make_regulation())
    assert feats == ["blood_donation"]
    assert org_lvl == OrganizerLevel.UNKNOWN


def test_tag_activity_uses_gateway_and_filters_features(monkeypatch) -> None:
    from app.contracts.enums import LLMPurpose

    monkeypatch.setenv("LLM_MODE", "fake")
    FakeLLM.clear()
    reset_gateway()
    install_memory_stores()
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        None,
        TaggerOutputLLM(
            features=["blood_donation", "hallucinated_feature"],
            organizer_level=OrganizerLevel.UNIVERSITY,
            evidence=["Hiến máu tình nguyện"],
        ),
    )
    try:
        feats, org_lvl, used_fallback = tag_activity(_make_activity(), _make_regulation())
        assert feats == ["blood_donation"]
        assert org_lvl == OrganizerLevel.UNIVERSITY
        assert used_fallback is False
    finally:
        FakeLLM.clear()
        reset_gateway()


def test_tag_activity_falls_back_when_gateway_unavailable(monkeypatch) -> None:
    def _raise_unavailable(**_kwargs: object) -> object:
        raise LLMUnavailableError(message_vi="Tạm ngưng")

    monkeypatch.setattr("app.modules.drl.tagger.generate_structured", _raise_unavailable)
    feats, org_lvl, used_fallback = tag_activity(_make_activity(), _make_regulation())
    assert feats == ["blood_donation"]
    assert org_lvl == OrganizerLevel.UNKNOWN
    assert used_fallback is True


def test_jev_tagger_uses_bounded_choices_and_separate_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, drl_tagger_provider="jev", llm_mode="fake")
    monkeypatch.setattr("app.modules.drl.tagger.get_settings", lambda: settings)
    FakeLLM.clear()
    stores = install_memory_stores()
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        lambda request: request.schema_name == "SystemOneResponse",
        {
            "model": "jev-1.14.0",
            "answers": {
                "main_feature": {
                    "type": "choice",
                    "choice": "blood_donation",
                    "confidence": 1.0,
                    "probabilities": {"blood_donation": 1.0, "volunteer": 0.0, "no_match": 0.0},
                },
                "organizer": {
                    "type": "choice",
                    "choice": "university",
                    "confidence": 1.0,
                    "probabilities": {
                        "university": 1.0,
                        "faculty": 0.0,
                        "class": 0.0,
                        "external": 0.0,
                        "unknown": 0.0,
                    },
                },
            },
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )
    activity = _make_activity()
    try:
        with capture_payloads() as payloads:
            assert tag_activity(activity, _make_regulation()) == (
                ["blood_donation"],
                OrganizerLevel.UNIVERSITY,
                False,
            )
        assert len(payloads) == len(stores.logs.entries) == 1
        assert stores.logs.entries[0].purpose == LLMPurpose.DRL_TAGGER
        assert stores.logs.entries[0].prompt_version == JEV_PROMPT_VERSION
        assert "<announcement>" in payloads[0].user_content
        assert str(activity.created_by) not in payloads[0].user_content
        assert str(activity.confirmed_by) not in payloads[0].user_content
    finally:
        FakeLLM.clear()
        reset_gateway()


def test_jev_tagger_failure_uses_python_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None, drl_tagger_provider="jev", llm_mode="fake")
    monkeypatch.setattr("app.modules.drl.tagger.get_settings", lambda: settings)

    def unavailable(**_kwargs: object) -> object:
        raise LLMUnavailableError()

    def gemini_called(**_kwargs: object) -> object:
        raise AssertionError("Jev failure must not silently call Gemini")

    monkeypatch.setattr("app.modules.drl.tagger.gateway.evaluate_jev", unavailable)
    monkeypatch.setattr("app.modules.drl.tagger.generate_structured", gemini_called)
    assert tag_activity(_make_activity(), _make_regulation()) == (
        ["blood_donation"],
        OrganizerLevel.UNKNOWN,
        True,
    )


def test_drl_panel_partial_renders_options_and_user_confirmation_note(monkeypatch) -> None:
    act = _make_activity()
    eval_dto = EvaluationDTO(
        id=uuid4(),
        activity_id=act.id,
        regulation_version_id=uuid4(),
        regulation_code="HCMUS-2026",
        is_test_regulation=False,
        evaluator_version="rules-1.0.0+drl_tagger/v1",
        overall_basis=OverallBasis.MIXED,
        drl_features=["blood_donation"],
        organizer_level=OrganizerLevel.UNIVERSITY,
        options=[
            AwardOptionDTO(
                category_code="C3",
                category_name="CT-XH",
                basis=DRLBasis.EXPLICIT,
                points_min=5.0,
                points_max=5.0,
                role_condition=ParticipantRole.PARTICIPANT,
                combination_group=1,
                confidence=ConfidenceLevel.HIGH,
                rule_code=None,
                citation=None,
                explanation="Thông báo ghi rõ: “Cộng 5 điểm tiêu chí 3”.",
                evidence_excerpt="Cộng 5 điểm tiêu chí 3",
            ),
            AwardOptionDTO(
                category_code="C2",
                category_name="Nội quy",
                basis=DRLBasis.ESTIMATED,
                points_min=2.0,
                points_max=3.0,
                role_condition=None,
                combination_group=1,
                confidence=ConfidenceLevel.MEDIUM,
                rule_code="R2.1",
                citation="Điều 17.2a",
                explanation="Ước tính theo Điều 17.2a: Tham gia hoạt động cấp trường.",
                evidence_excerpt=None,
            ),
        ],
        created_at=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
    )

    test_app = FastAPI()
    test_app.include_router(web.router)
    test_app.dependency_overrides[require_user] = lambda: CurrentUser(
        id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV"
    )
    test_app.dependency_overrides[get_db] = lambda: None

    monkeypatch.setattr(
        web.catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: act,
    )
    monkeypatch.setattr(web, "get_current_evaluation", lambda _db, _aid: eval_dto)

    client = TestClient(test_app)
    resp = client.get(f"/partials/drl-panel/{act.id}")

    assert resp.status_code == 200
    html = resp.text
    assert "Từ thông báo &amp; Ước tính" in html
    assert "HCMUS-2026" not in html
    assert "Thông tin hoạt động đã được người dùng xác nhận" in html
    assert "CT-XH" in html
    assert "5 điểm" in html
    assert "2–3 điểm" in html
    assert "Độ tin cậy: Cao" in html
    assert "Vai trò: Người tham gia" in html
    assert "chưa được xác nhận chính thức" not in html.lower()
    assert "Điều 17.2a" in html


def test_drl_panel_partial_renders_no_regulation_and_unevaluated_states(monkeypatch) -> None:
    act = _make_activity()
    test_app = FastAPI()
    test_app.include_router(web.router)
    test_app.dependency_overrides[require_user] = lambda: CurrentUser(
        id=uuid4(), email="sv@hcmus.edu.vn", display_name="SV"
    )
    test_app.dependency_overrides[get_db] = lambda: None

    monkeypatch.setattr(
        web.catalog_service,
        "get_activity",
        lambda _db, _aid, *, viewer_user_id=None: act,
    )
    monkeypatch.setattr(web, "get_current_evaluation", lambda _db, _aid: None)

    client = TestClient(test_app)

    monkeypatch.setattr(web, "_get_active_regulation", lambda _db: None)
    resp_no_reg = client.get(f"/partials/drl-panel/{act.id}")
    assert resp_no_reg.status_code == 200
    assert "Chưa có quy định ĐRL được kích hoạt." in resp_no_reg.text

    monkeypatch.setattr(web, "_get_active_regulation", lambda _db: _make_regulation())
    resp_uneval = client.get(f"/partials/drl-panel/{act.id}")
    assert resp_uneval.status_code == 200
    assert "Hoạt động này chưa được đánh giá ĐRL." in resp_uneval.text
