"""Unit tests for the pure helpers of app/llm/embeddings.py.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import math
from types import SimpleNamespace

import pytest

from app.llm.embeddings import (
    EMBEDDING_DIMS,
    MAX_EMBED_BATCH,
    TASK_TYPES,
    batched,
    extract_vectors,
    l2_normalize,
)


def test_constants_follow_the_contract() -> None:
    assert (EMBEDDING_DIMS, MAX_EMBED_BATCH) == (768, 100)


def test_l2_normalize_gives_unit_length() -> None:
    vector = l2_normalize([1.0, 2.0, 3.0, 4.0])
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0)
    assert vector[1] / vector[0] == pytest.approx(2.0)


def test_l2_normalize_leaves_zero_vector_alone_and_does_not_mutate() -> None:
    original = [3.0, 4.0]
    assert l2_normalize(original) == [0.6, 0.8]
    assert original == [3.0, 4.0]
    assert l2_normalize([0, 0]) == [0.0, 0.0]


def test_batched_splits_250_into_100_100_50() -> None:
    sizes = [len(b) for b in batched(list(range(250)))]
    assert sizes == [100, 100, 50]


def test_batched_edge_cases() -> None:
    assert list(batched([])) == []
    assert [list(b) for b in batched([1, 2, 3], 3)] == [[1, 2, 3]]
    with pytest.raises(ValueError):
        list(batched([1], 0))


def _response(*vectors: list[float]) -> SimpleNamespace:
    return SimpleNamespace(embeddings=[SimpleNamespace(values=v) for v in vectors])


def test_task_types_match_the_smoke_test() -> None:
    assert TASK_TYPES == {
        "similarity": "SEMANTIC_SIMILARITY",
        "retrieval_document": "RETRIEVAL_DOCUMENT",
        "retrieval_query": "RETRIEVAL_QUERY",
    }


def test_extract_vectors_normalizes_each_vector() -> None:
    vectors = extract_vectors(_response([2.0] * 768, [0.5] * 768), 2)
    assert len(vectors) == 2
    assert all(math.isclose(math.sqrt(sum(x * x for x in v)), 1.0) for v in vectors)


@pytest.mark.parametrize(
    "response",
    [
        _response([1.0] * 768),  # one vector, two expected
        _response([1.0] * 10, [1.0] * 10),  # wrong size
        SimpleNamespace(embeddings=None),
        SimpleNamespace(),
        SimpleNamespace(embeddings=[SimpleNamespace(values=None), SimpleNamespace(values=None)]),
    ],
)
def test_extract_vectors_rejects_wrong_shapes(response: SimpleNamespace) -> None:
    with pytest.raises(ValueError):
        extract_vectors(response, 2)
