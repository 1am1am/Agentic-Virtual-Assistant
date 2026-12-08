"""Unit tests for T4.9 regulation passage indexing and retrieval ("Vì sao?").

Acceptance criterion (M04 §11): correct article appears in top-3 for 10 hand-written
Vietnamese queries over the HCMUS regulation rules.

Owner: M4 | Status: implemented
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import JSON, MetaData, create_engine, event
from sqlalchemy.orm import Session

from app.config import Settings
from app.core import events
from app.core.errors import LLMUnavailableError
from app.llm import gateway
from app.models.regulation import DrlCategory, DrlRule, RegulationPassage, RegulationVersion
from app.modules.drl import regulation as api
from app.modules.drl import regulation_loader as loader
from app.modules.drl import retrieval

DRAFT_YAML = Path(__file__).resolve().parents[3] / "data/regulation/hcmus_drl_tt40_2026_draft.yaml"

TEN_HANDWRITTEN_QUERIES: list[tuple[str, str]] = [
    ("Tham gia hiến máu tình nguyện có giấy chứng nhận được cộng mấy điểm?", "C4.BLOOD_DONATION"),
    ("Đánh giá trên 50% số môn học đã đăng ký trong học kỳ", "C1.COURSE_EVALUATION"),
    (
        "Tham gia hội thảo seminar học thuật workshop kỹ năng tư vấn hướng nghiệp",
        "C2.SEMINAR_WORKSHOP",
    ),
    ("Là tác giả đề tài nghiên cứu khoa học cấp Khoa", "C2.RESEARCH_AUTHOR"),
    ("Nhận học bổng vượt khó phấn đấu vươn lên trong học tập", "C2.ACADEMIC_HARDSHIP"),
    (
        "Giải chạy bộ ngày hội thể dục thể thao chứng nhận sức khỏe thể chất",
        "C3.SPORTS_FESTIVAL_FITNESS",
    ),
    ("Tình nguyện viên tham gia chiến dịch hoạt động vì cộng đồng", "C4.VOLUNTEER_CAMPAIGN"),
    ("Quyên góp cứu trợ do nhà trường đoàn thể phát động", "C4.DONATION_CHARITY"),
    ("Ban cán sự lớp Ban chấp hành Đoàn Hội hoàn thành tốt nhiệm vụ", "C5.CLASS_UNION_LEADER"),
    (
        "Đại biểu chính thức chương trình giao lưu trao đổi học thuật quốc tế",
        "C5.INTERNATIONAL_EXCHANGE",
    ),
]


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    for column in (
        DrlCategory.__table__.c.aliases,
        DrlRule.__table__.c.conditions,
        RegulationPassage.__table__.c.embedding,
    ):
        monkeypatch.setattr(column, "type", column.type.with_variant(JSON(), "sqlite"))
    metadata = MetaData()
    for model in (RegulationVersion, DrlCategory, DrlRule, RegulationPassage):
        table = model.__table__.to_metadata(metadata)
        for column in table.c:
            if column.name in {"aliases", "conditions", "embedding"}:
                column.server_default = None
        for index in list(table.indexes):
            if index.dialect_options["postgresql"].get("using") == "hnsw":
                table.indexes.remove(index)
                continue
            if index.dialect_options["postgresql"].get("where") is not None:
                index.dialect_options["sqlite"]["where"] = index.dialect_options["postgresql"][
                    "where"
                ]
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _register_sqlite_functions(dbapi_connection, _connection_record) -> None:
        dbapi_connection.create_function("char_length", 1, len)

    metadata.create_all(engine)
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(
        loader, "get_settings", lambda: Settings(_env_file=None, app_env="development")
    )
    gateway.install_memory_stores()
    try:
        with Session(engine, expire_on_commit=False) as session:
            yield session
    finally:
        gateway.reset_gateway()
        engine.dispose()


def _test_regulation_copy(tmp_path: Path) -> Path:
    lines = [
        line
        for line in DRAFT_YAML.read_text(encoding="utf-8").splitlines()
        if "# VERIFY" not in line
    ]
    out = tmp_path / "regulation_for_retrieval_test.yaml"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


@pytest.mark.parametrize("provider", ["gemini", "lexical"])
def test_retrieve_rule_passages_top3_on_ten_handwritten_queries(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    config = Settings(_env_file=None, text_embeddings_provider=provider)
    monkeypatch.setattr(retrieval, "get_settings", lambda: config)
    if provider == "lexical":

        def unexpected_embed(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Lexical passage indexing and queries avoid the gateway")

        monkeypatch.setattr(gateway, "embed_texts", unexpected_embed)
    version_id = api.load_regulation_file(
        db, _test_regulation_copy(tmp_path), activate=True, approved_by="M4, M5"
    )
    indexed = retrieval.index_regulation_passages(db, version_id)
    assert indexed >= 29

    # Re-indexing is idempotent
    assert retrieval.index_regulation_passages(db, version_id) == indexed

    for query, expected_rule_code in TEN_HANDWRITTEN_QUERIES:
        results = api.retrieve_rule_passages(db, query, k=3)
        assert len(results) == 3
        found_codes = [item.rule_code for item in results]
        assert expected_rule_code in found_codes, (
            f"Query {query!r} expected {expected_rule_code} in top-3, got {found_codes}"
        )


def test_retrieve_rule_passages_edge_cases_and_fallback(
    db: Session, tmp_path: Path, monkeypatch
) -> None:
    # No active regulation -> empty list
    assert api.retrieve_rule_passages(db, "hiến máu tình nguyện") == []

    version_id = api.load_regulation_file(
        db, _test_regulation_copy(tmp_path), activate=True, approved_by="M4, M5"
    )
    retrieval.index_regulation_passages(db, version_id)

    # Empty query or non-positive k -> empty list
    assert api.retrieve_rule_passages(db, "   ") == []
    assert api.retrieve_rule_passages(db, "hiến máu", k=0) == []

    # Feature flag off -> empty list
    monkeypatch.setenv("FEATURE_REGULATION_PASSAGES", "false")
    assert api.retrieve_rule_passages(db, "hiến máu tình nguyện") == []
    monkeypatch.delenv("FEATURE_REGULATION_PASSAGES", raising=False)

    # Graceful lexical fallback when LLM gateway is unavailable
    def _boom(*_args, **_kwargs):
        raise LLMUnavailableError("Gateway tạm ngưng.")

    monkeypatch.setattr(gateway, "embed_texts", _boom)
    fallback_results = api.retrieve_rule_passages(db, "hiến máu tình nguyện giấy chứng nhận", k=3)
    assert fallback_results
    assert fallback_results[0].rule_code == "C4.BLOOD_DONATION"
