"""The moderation card shows every fact an admin needs to approve or reject, and nothing more."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from bs4 import BeautifulSoup

from app.contracts.common import Page
from app.contracts.drl import AwardOptionDTO, EvaluationDTO
from app.contracts.enums import (
    ActivityFormat,
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
)
from app.contracts.extraction import EligibilityConstraints
from app.modules.moderation import service as moderation_service
from app.modules.moderation import web as moderation_web
from app.modules.moderation.policy import ModerationPolicy
from app.modules.moderation.service import ModerationQueueItem
from tests.unit.moderation.test_moderation_queue_upgrades import _make_client, _sample_activity


def _option(code: str | None, basis: DRLBasis, low: float | None, high: float | None):
    return AwardOptionDTO(
        category_code=code,
        category_name=None,
        basis=basis,
        points_min=low,
        points_max=high,
        role_condition=None,
        combination_group=1,
        confidence=ConfidenceLevel.HIGH,
        rule_code=None,
        citation=None,
        explanation="",
        evidence_excerpt=None,
    )


def _evaluation(activity_id, *options: AwardOptionDTO) -> EvaluationDTO:
    return EvaluationDTO(
        id=uuid4(),
        activity_id=activity_id,
        regulation_version_id=uuid4(),
        regulation_code="TEST-FIXTURE-0",
        is_test_regulation=True,
        evaluator_version="rules-1+drl_tagger/v1",
        overall_basis=OverallBasis.MIXED,
        drl_features=[],
        organizer_level=OrganizerLevel.UNIVERSITY,
        options=list(options),
        created_at=datetime(2026, 12, 8, tzinfo=UTC),
    )


def test_drl_lines_list_category_points_and_basis() -> None:
    evaluation = _evaluation(
        uuid4(),
        _option("C3", DRLBasis.EXPLICIT, 5, 5),
        _option("C2", DRLBasis.ESTIMATED, 2.5, 4),
        _option(None, DRLBasis.UNKNOWN, None, None),
    )
    assert moderation_web.drl_lines_vi(evaluation) == [
        "C3 · +5 (ghi rõ)",
        "C2 · +2,5–4 (ước tính)",
    ]
    assert moderation_web.drl_lines_vi(None) == []


def test_eligibility_text() -> None:
    assert moderation_web.eligibility_vi(EligibilityConstraints()) is None
    text = moderation_web.eligibility_vi(
        EligibilityConstraints(faculty_codes=["cntt"], cohorts=["K24"], other_conditions="Có xe")
    )
    assert text == "Khoa: cntt · Khóa: K24 · Có xe"


def test_detail_card_shows_the_decision_facts(monkeypatch) -> None:
    act = _sample_activity(title="Ngày hội hiến máu").model_copy(
        update={
            "end_at": datetime(2026, 12, 8, 11, 0, tzinfo=UTC),
            "registration_deadline": datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
            "format": ActivityFormat.HYBRID,
            "online_platform": "Zoom",
            "registration_url": "https://forms.example.edu.vn/hien-mau",
            "eligibility": EligibilityConstraints(open_to_all_students=True),
        }
    )
    item = ModerationQueueItem(
        activity=act,
        source_kind="url",
        raw_text="Nội dung gốc",
        raw_url="https://www.facebook.com/hcmus/posts/1",
        source_count=1,
        independent_source_count=1,
        submitter_email=None,
        submitted_at=datetime(2026, 12, 8, tzinfo=UTC),
    )
    monkeypatch.setattr(
        moderation_service,
        "_page_pending_queue",
        lambda db, **kw: Page[ModerationQueueItem](items=[item], total=1, page=1, page_size=12),
    )
    monkeypatch.setattr(
        moderation_service, "load_moderation_policy", lambda: ModerationPolicy(mode="admin_review")
    )
    monkeypatch.setattr(moderation_service, "list_activity_media_ids", lambda db, ids: {})
    monkeypatch.setattr(
        moderation_web.drl_service,
        "get_current_evaluations",
        lambda db, ids: {act.id: _evaluation(act.id, _option("C3", DRLBasis.EXPLICIT, 5, 5))},
    )
    client = _make_client(admin=True)

    detail = BeautifulSoup(client.get("/admin/moderation").text, "html.parser")
    card = detail.select_one(f"#moderation-item-{act.id}")
    facts = {
        dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(" ", strip=True)
        for dt in card.select(".cq-admin-facts dt")
    }
    assert facts["Thời gian"] == "Thứ Ba, 08/12/2026 · 16:00 → 18:00"
    assert facts["Địa điểm"] == "Hội trường I · Kết hợp (Zoom)"
    assert facts["Hạn đăng ký"] == "Thứ Hai, 07/12/2026 · 17:00"
    assert facts["ĐRL dự kiến"] == "C3 · +5 (ghi rõ)"
    assert facts["Đối tượng"] == "Mọi sinh viên"
    assert facts["Đăng ký"] == "Mở liên kết đăng ký"
    assert (
        card.select_one(".cq-admin-meta [class*=badge-status]") is None
    )  # always "Chờ duyệt": dropped
    assert not card.select_one(".cq-admin-source details").has_attr(
        "open"
    )  # raw text folded by default

    compact = BeautifulSoup(
        client.get("/admin/moderation", params={"view": "compact"}).text, "html.parser"
    )
    row = compact.select_one(f"#moderation-item-{act.id}")
    assert row.select_one(".cq-col-drl").get_text(strip=True) == "ĐRL dự kiến: C3 · +5 (ghi rõ)"
    assert "Hạn ĐK: Thứ Hai, 07/12/2026 · 17:00" in row.select_one(".cq-col-time").get_text(
        " ", strip=True
    )
