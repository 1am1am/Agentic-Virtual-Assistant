"""Embedding batching and L2 normalization (768 dims).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk C: pure helpers; the API call is in gateway.py)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import math
from collections.abc import Iterator, Sequence
from typing import Any

EMBEDDING_DIMS = 768
MAX_EMBED_BATCH = 100

# `task` of embed_texts (docs/03 §6) -> Gemini `task_type` (names confirmed by the T1.6 smoke test).
TASK_TYPES: dict[str, str] = {
    "similarity": "SEMANTIC_SIMILARITY",
    "retrieval_document": "RETRIEVAL_DOCUMENT",
    "retrieval_query": "RETRIEVAL_QUERY",
}


def l2_normalize(vector: Sequence[float]) -> list[float]:
    """Scale `vector` to unit length; a zero vector is returned unchanged (as floats).

    >>> l2_normalize([3.0, 4.0])
    [0.6, 0.8]
    >>> l2_normalize([0.0, 0.0])
    [0.0, 0.0]
    """
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        return [float(x) for x in vector]
    return [x / norm for x in vector]


def batched[T](items: Sequence[T], size: int = MAX_EMBED_BATCH) -> Iterator[Sequence[T]]:
    """Yield consecutive slices of at most `size` items (the API accepts at most 100 texts).

    >>> [list(b) for b in batched([1, 2, 3, 4, 5], 2)]
    [[1, 2], [3, 4], [5]]
    """
    if size < 1:
        raise ValueError("batch size must be at least 1")
    for start in range(0, len(items), size):
        yield items[start : start + size]


def extract_vectors(response: Any, expected_count: int) -> list[list[float]]:
    """Read `response.embeddings[i].values`, check count and size, L2-normalize each vector.

    The API returns 768-dimensional vectors that are NOT unit length (smoke test: norm ~0.59).
    Raises `ValueError` if the count or a dimension is wrong.
    """
    embeddings = getattr(response, "embeddings", None)
    if not isinstance(embeddings, Sequence) or len(embeddings) != expected_count:
        raise ValueError("embedding response does not match the number of texts")
    vectors: list[list[float]] = []
    for item in embeddings:
        values = getattr(item, "values", None)
        if not isinstance(values, Sequence) or len(values) != EMBEDDING_DIMS:
            raise ValueError(f"embedding must have {EMBEDDING_DIMS} dimensions")
        vectors.append(l2_normalize([float(x) for x in values]))
    return vectors
