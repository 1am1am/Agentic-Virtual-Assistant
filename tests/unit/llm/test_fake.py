"""Unit tests for app/llm/fake.py: FakeLLM rules, fixtures, fake embeddings.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import math
from pathlib import Path

import pytest
from pydantic import BaseModel

from app.contracts.enums import LLMPurpose
from app.llm.fake import (
    FakeLLM,
    FakeRequest,
    fake_embedding,
    fixture_path,
    load_fixture_response,
    save_fixture_response,
)

DIGEST = "b" * 64


class Out(BaseModel):
    title: str


@pytest.fixture(autouse=True)
def _clean_registry():
    FakeLLM.clear()
    yield
    FakeLLM.clear()


def request(
    text: str = "hello", purpose: LLMPurpose = LLMPurpose.EXTRACTION, digest: str = DIGEST
) -> FakeRequest:
    return FakeRequest(
        purpose=purpose, prompt_version="extraction/v1", user_content=text, input_digest=digest
    )


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_no_rule_and_no_fixture_returns_none(tmp_path: Path) -> None:
    assert FakeLLM.resolve(request(), fixtures_dir=tmp_path) is None


def test_matcher_none_matches_everything() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, {"a": 1})
    answer = FakeLLM.resolve(request("anything"))
    assert answer is not None and answer.value == {"a": 1} and answer.source == "registered"


def test_matcher_and_purpose_filter(tmp_path: Path) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: "workshop" in r.user_content, {"a": 1})
    assert FakeLLM.resolve(request("a workshop"), fixtures_dir=tmp_path) is not None
    assert FakeLLM.resolve(request("a seminar"), fixtures_dir=tmp_path) is None
    assert (
        FakeLLM.resolve(request("a workshop", LLMPurpose.DRL_TAGGER), fixtures_dir=tmp_path) is None
    )


def test_newest_registration_wins() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, "old")
    FakeLLM.register(LLMPurpose.EXTRACTION, None, "new")
    assert FakeLLM.resolve(request()).value == "new"


def test_model_and_callable_responses() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, Out(title="T"))
    assert FakeLLM.resolve(request()).value == {"title": "T"}
    FakeLLM.register(LLMPurpose.EXTRACTION, None, lambda r: Out(title=r.user_content.upper()))
    assert FakeLLM.resolve(request("abc")).value == {"title": "ABC"}
    FakeLLM.register(LLMPurpose.EXTRACTION, None, lambda r: {"len": len(r.user_content)})
    assert FakeLLM.resolve(request("abcd")).value == {"len": 4}


def test_json_null_is_a_valid_response() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, None)
    answer = FakeLLM.resolve(request())
    assert answer is not None and answer.value is None


def test_clear_removes_rules(tmp_path: Path) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, "x")
    FakeLLM.clear()
    assert FakeLLM.resolve(request(), fixtures_dir=tmp_path) is None


def test_fixture_is_used_when_no_rule_matches_and_rules_win(tmp_path: Path) -> None:
    save_fixture_response(LLMPurpose.EXTRACTION, DIGEST, {"from": "fixture"}, fixtures_dir=tmp_path)
    answer = FakeLLM.resolve(request(), fixtures_dir=tmp_path)
    assert answer is not None and answer.value == {"from": "fixture"} and answer.source == "fixture"
    FakeLLM.register(LLMPurpose.EXTRACTION, None, {"from": "rule"})
    assert FakeLLM.resolve(request(), fixtures_dir=tmp_path).value == {"from": "rule"}


def test_fixture_round_trip_keeps_unicode(tmp_path: Path) -> None:
    path = save_fixture_response(
        LLMPurpose.DRL_TAGGER, DIGEST, Out(title="Hội thảo"), fixtures_dir=tmp_path
    )
    assert path == fixture_path(LLMPurpose.DRL_TAGGER, DIGEST, fixtures_dir=tmp_path)
    assert "Hội thảo" in path.read_text(encoding="utf-8")
    assert load_fixture_response(LLMPurpose.DRL_TAGGER, DIGEST, fixtures_dir=tmp_path).value == {
        "title": "Hội thảo"
    }


def test_corrupt_fixture_is_loud(tmp_path: Path) -> None:
    path = fixture_path(LLMPurpose.EXTRACTION, DIGEST, fixtures_dir=tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_fixture_response(LLMPurpose.EXTRACTION, DIGEST, fixtures_dir=tmp_path)


@pytest.mark.parametrize("digest", ["short", "../../etc/passwd", "B" * 64, "g" * 64])
def test_bad_digests_cannot_build_a_path(digest: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="64 lowercase hex"):
        fixture_path(LLMPurpose.EXTRACTION, digest, fixtures_dir=tmp_path)


def test_fake_embedding_is_a_deterministic_unit_vector() -> None:
    vector = fake_embedding("Workshop Python cho sinh viên")
    assert len(vector) == 768
    assert math.isclose(sum(x * x for x in vector), 1.0, rel_tol=1e-9)
    assert vector == fake_embedding("Workshop Python cho sinh viên")
    assert fake_embedding("a b c") == fake_embedding("  C  B a ")


def test_fake_embedding_similarity_follows_shared_words() -> None:
    base = fake_embedding("workshop python cho sinh viên năm nhất")
    near = fake_embedding("workshop python cho sinh viên")
    far = fake_embedding("hiến máu nhân đạo mùa hè xanh")
    assert cosine(base, base) == pytest.approx(1.0)
    assert cosine(base, near) > 0.6 > cosine(base, far)


def test_fake_embedding_handles_empty_text_and_other_sizes() -> None:
    assert math.isclose(sum(x * x for x in fake_embedding("")), 1.0, rel_tol=1e-9)
    assert len(fake_embedding("x", dims=16)) == 16
