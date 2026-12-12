"""Route and template tests for T4.7 (/regulation).

Owner: M4 | Status: implemented
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.contracts.common import CurrentUser
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleConditions, RuleDTO
from app.contracts.enums import TermScope
from app.core.deps import get_db, require_user
from app.modules.drl import web


def _make_user() -> CurrentUser:
    return CurrentUser(id=uuid4(), email="student@hcmus.edu.vn", display_name="Sinh viên A")


def _make_regulation(
    *,
    is_test_fixture: bool,
    name: str = "Quy chế ĐRL HCMUS",
    source_text: str = "Tham gia hoạt động tình nguyện cấp Trường.",
) -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="TEST-FIXTURE-0" if is_test_fixture else "HCMUS-DRL-2026",
        name=name,
        is_test_fixture=is_test_fixture,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C2", name="Học tập", max_points=20.0, position=2),
            CategoryDTO(code="C1", name="Chấp hành nội quy", max_points=25.0, position=1),
        ],
        rules=[
            RuleDTO(
                id=uuid4(),
                code="C1.R1",
                category_code="C1",
                description="Tham gia sinh hoạt công dân",
                conditions=RuleConditions(features_any=["civic_week"]),
                points_min=5.0,
                points_max=5.0,
                per_term_cap=10.0,
                citation="Điều 17, khoản 1",
                source_text=source_text,
                specificity=1,
            ),
            RuleDTO(
                id=uuid4(),
                code="C2.R1",
                category_code="C2",
                description="Nghiên cứu khoa học cấp Khoa",
                conditions=RuleConditions(features_any=["research"]),
                points_min=None,
                points_max=None,
                per_term_cap=None,
                citation="Điều 17, khoản 2",
                source_text="Mức điểm do hội đồng đánh giá.",
                specificity=1,
            ),
        ],
        features=["civic_week", "research"],
        total_max=100.0,
    )


def _build_client(monkeypatch, reg: RegulationDTO | None) -> TestClient:
    app = FastAPI()
    app.include_router(web.router)
    user = _make_user()
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: None
    monkeypatch.setattr(web, "_get_active_regulation", lambda _db: reg)
    return TestClient(app)


def test_regulation_page_renders_test_fixture_banner_and_rules(monkeypatch) -> None:
    client = _build_client(monkeypatch, _make_regulation(is_test_fixture=True))
    resp = client.get("/regulation")
    assert resp.status_code == 200
    body = resp.text
    assert "Dữ liệu quy định thử nghiệm" in body
    assert "TEST-FIXTURE-0" not in body.partition("</main>")[0]
    assert "Chấp hành nội quy" in body and ">C1<" not in body
    assert "C1.R1" not in body and "Mã quy tắc" not in body
    assert "5 điểm" in body and "Tối đa 10 điểm/kỳ" in body
    assert "Điều 17, khoản 1" in body
    assert "Chưa rõ" in body
    # Categories ordered by position (C1 before C2)
    assert body.index("Chấp hành nội quy") < body.index("Học tập")


def test_regulation_page_hides_test_banner_for_official_regulation(monkeypatch) -> None:
    client = _build_client(monkeypatch, _make_regulation(is_test_fixture=False))
    resp = client.get("/regulation")
    assert resp.status_code == 200
    assert "Dữ liệu quy định thử nghiệm" not in resp.text
    assert "HCMUS-DRL-2026" not in resp.text.partition("</main>")[0]
    assert "Theo học kỳ" in resp.text


def test_regulation_page_renders_empty_state_when_no_active_regulation(monkeypatch) -> None:
    client = _build_client(monkeypatch, None)
    resp = client.get("/regulation")
    assert resp.status_code == 200
    assert "Chưa có quy định điểm rèn luyện được kích hoạt" in resp.text


def test_regulation_page_escapes_html_against_xss(monkeypatch) -> None:
    payload = "<script>alert(1)</script>"
    reg = _make_regulation(
        is_test_fixture=False,
        name=f"Quy chế {payload}",
        source_text=f"Trích dẫn {payload}",
    )
    client = _build_client(monkeypatch, reg)
    resp = client.get("/regulation")
    assert resp.status_code == 200
    assert payload not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text
