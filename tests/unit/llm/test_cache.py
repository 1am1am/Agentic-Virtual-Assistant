"""Unit tests for app/llm/cache.py: normalization, cache keys, CacheEntry, MemoryCacheStore.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import pytest
from pydantic import ValidationError

from app.contracts.enums import LLMPurpose
from app.llm.cache import (
    CacheEntry,
    MemoryCacheStore,
    canonical_json,
    compute_cache_key,
    input_digest,
    normalize_embedding_input,
    normalize_input,
    normalize_text,
)
from app.llm.schema import Part

KEY = "a" * 64


def base_input(**overrides):
    args = {
        "system_instruction": "sys",
        "user_content": "user text",
        "schema_json": {"type": "object"},
        "temperature": 0.1,
    }
    args.update(overrides)
    return normalize_input(**args)


def key_for(**overrides) -> str:
    args = {
        "purpose": LLMPurpose.EXTRACTION,
        "model_id": "gemini-x",
        "prompt_version": "extraction/v1",
        "normalized_input": base_input(),
    }
    args.update(overrides)
    return compute_cache_key(**args)


def test_normalize_text() -> None:
    assert normalize_text("  a\r\nb\rc \n") == "a\nb\nc"
    assert normalize_text("e\u0301") == "\u00e9"  # NFC: e + combining accent == é


def test_canonical_json_is_order_independent() -> None:
    assert canonical_json({"b": [1, 2], "a": "é"}) == canonical_json({"a": "é", "b": [1, 2]})
    assert canonical_json({"a": "é"}) == '{"a":"é"}'


def test_equivalent_inputs_normalize_equal() -> None:
    assert base_input() == base_input(system_instruction=" sys\r\n", user_content="user text\n")
    assert base_input(temperature=0.1) == base_input(temperature=0.10000001)


@pytest.mark.parametrize(
    "change",
    [
        {"system_instruction": "other"},
        {"user_content": "other"},
        {"schema_json": {"type": "array"}},
        {"schema_json": None},
        {"temperature": 0.2},
        {"temperature": None},
    ],
)
def test_every_request_component_changes_the_input(change) -> None:
    assert base_input(**change) != base_input()


def test_binary_parts_are_hashed_not_embedded() -> None:
    a = base_input(user_content=[Part(mime_type="image/png", data=b"AAAA")])
    b = base_input(user_content=[Part(mime_type="image/png", data=b"BBBB")])
    c = base_input(user_content=[Part(mime_type="image/jpeg", data=b"AAAA")])
    assert len({a, b, c}) == 3
    assert "AAAA" not in a


def test_cache_key_is_a_sha256_hex_and_stable() -> None:
    assert key_for() == key_for()
    assert len(key_for()) == 64
    assert int(key_for(), 16) >= 0


@pytest.mark.parametrize(
    "change",
    [
        {"purpose": LLMPurpose.DRL_TAGGER},
        {"model_id": "gemini-y"},
        {"prompt_version": "extraction/v2"},
        {"prompt_version": None},
        {"normalized_input": base_input(user_content="other")},
    ],
)
def test_every_key_component_changes_the_key(change) -> None:
    assert key_for(**change) != key_for()


def test_key_parts_cannot_be_shifted_across_the_separator() -> None:
    first = key_for(model_id="ab", prompt_version="c")
    second = key_for(model_id="a", prompt_version="bc")
    assert first != second


def test_input_digest_ignores_the_model() -> None:
    assert input_digest(base_input()) == input_digest(base_input())
    assert len(input_digest("x")) == 64


def test_embedding_input_depends_on_text_task_and_dims() -> None:
    base = normalize_embedding_input("Hi", task="similarity", dims=768)
    assert normalize_embedding_input(" Hi\n", task="similarity", dims=768) == base
    assert normalize_embedding_input("Hi", task="retrieval_query", dims=768) != base
    assert normalize_embedding_input("Hi", task="similarity", dims=256) != base
    assert normalize_embedding_input("Ho", task="similarity", dims=768) != base


def test_cache_entry_rejects_timetable_and_bad_keys() -> None:
    with pytest.raises(ValidationError, match="never cached"):
        CacheEntry(cache_key=KEY, purpose=LLMPurpose.TIMETABLE, model_id="m", response_json={})
    with pytest.raises(ValidationError):
        CacheEntry(cache_key="short", purpose=LLMPurpose.EXTRACTION, model_id="m", response_json={})


def test_memory_store_round_trip_and_first_write_wins() -> None:
    store = MemoryCacheStore()
    assert store.get(KEY) is None
    first = CacheEntry(
        cache_key=KEY,
        purpose=LLMPurpose.EXTRACTION,
        model_id="m",
        prompt_version="extraction/v1",
        response_json={"n": 1},
    )
    second = first.model_copy(update={"response_json": {"n": 2}})
    store.put(first)
    store.put(second)
    assert store.get(KEY) == first
    assert len(store) == 1
