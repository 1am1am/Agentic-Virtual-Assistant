"""Private embedding gateway adapter and storage vector validation.

Owner: M6 | Layer: L3 | Status: implementation (M6-026)
Private to this module: other modules must not import it.
Contract: docs/03 §4.4, §6 | Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Callable, Sequence

EMBEDDING_DIM = 768
_UNIT_NORM_TOLERANCE = 1e-5


def validate_storage_vector(embedding: Sequence[float]) -> list[float]:
    """Validate and copy a 768-dimensional float32 storage vector for pgvector.

    - Rejects non-Sequence, str, bytes, bool.
    - Requires exactly 768 elements.
    - Every component must be numeric, finite, non-bool, and convert to float without overflow.
    - Rejects if float32 representation contains NaN/inf or if float32 norm is all-zero.
    - Returns a new list[float] copy of the validated values.
    """
    if isinstance(embedding, (str, bytes)) or not isinstance(embedding, Sequence):
        raise TypeError(
            f"embedding must be a sequence of floats or None, got {type(embedding).__name__}"
        )
    if len(embedding) != EMBEDDING_DIM:
        raise ValueError(f"embedding must have length {EMBEDDING_DIM}, got {len(embedding)}")
    vec_copy: list[float] = []
    for i, val in enumerate(embedding):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(
                f"embedding[{i}] must be a finite number, got {type(val).__name__} ({val!r})"
            )
        try:
            f_val = float(val)
        except OverflowError as exc:
            raise ValueError(f"embedding[{i}] must be finite") from exc
        if not math.isfinite(f_val):
            raise ValueError(f"embedding[{i}] must be finite, got {f_val}")
        vec_copy.append(f_val)
    # pgvector's vector elements use float32. Validate that representation,
    # while retaining the caller's original values in the bound copy.
    stored = array("f", vec_copy)
    if any(not math.isfinite(value) for value in stored):
        raise ValueError("embedding must remain finite in pgvector float32 storage")
    if not any(stored):
        raise ValueError("embedding must have nonzero norm in pgvector float32 storage")
    return vec_copy


def embed_activity(
    title: str,
    summary: str | None,
    *,
    embed_texts: Callable[..., list[list[float]]],
    unavailable_errors: tuple[type[Exception], ...] | type[Exception],
) -> list[float] | None:
    """Private embedding adapter for activity title and optional summary (docs/03 §6).

    - Takes only public text fields: title (nonempty string) and summary (optional string).
    - Requires nonblank title before any gateway call.
    - Formats text as exact `{title} — {summary}` when summary is nonempty, else `{title}`.
    - Injected M1 embed_texts called exactly once with task='similarity'.
    - unavailable_errors must be custom non-broad Exception subclasses (rejects BaseException,
      direct BaseException subclasses, Exception, and built-in/programming errors).
    - If an error in unavailable_errors is raised, returns None.
    - Validates result is exactly 1 list vector of length 768.
    - Validates storage float32 representability via validate_storage_vector.
    - Requires L2 norm approximately 1.0 (tolerance 1e-5) using math.hypot; rejects non-unit.
    - Returns a detached list[float] copy.
    """
    if not isinstance(title, str):
        raise TypeError(f"title must be a str, got {type(title).__name__}")
    if not title.strip():
        raise ValueError("title must be a nonempty string")

    if summary is not None and not isinstance(summary, str):
        raise TypeError(f"summary must be a str or None, got {type(summary).__name__}")

    if not callable(embed_texts):
        raise TypeError("embed_texts must be callable")

    # Validate unavailable_errors tuple
    err_tuple: tuple[type[Exception], ...]
    if isinstance(unavailable_errors, type):
        err_tuple = (unavailable_errors,)
    elif isinstance(unavailable_errors, tuple):
        err_tuple = unavailable_errors
    else:
        raise TypeError(
            f"unavailable_errors must be a tuple of exception classes or an exception class, "
            f"got {type(unavailable_errors).__name__}"
        )

    if not err_tuple:
        raise ValueError("unavailable_errors must contain at least one exception class")

    for err_cls in err_tuple:
        if not isinstance(err_cls, type):
            raise TypeError(f"unavailable_errors element {err_cls!r} must be an exception class")
        if not issubclass(err_cls, Exception):
            raise ValueError(
                f"Broad/BaseException class {err_cls.__name__} cannot be used as an unavailable error; "
                f"must be a custom Exception subclass"
            )
        if err_cls is Exception:
            raise ValueError(
                "Broad exception class Exception cannot be used as an unavailable error"
            )
        if err_cls.__module__ == "builtins":
            raise ValueError(
                f"Built-in exception {err_cls.__name__} cannot be used as an unavailable error"
            )
        if issubclass(
            err_cls,
            (
                TypeError,
                ValueError,
                KeyError,
                IndexError,
                AttributeError,
                NameError,
                AssertionError,
                SyntaxError,
                MemoryError,
                RecursionError,
            ),
        ):
            raise ValueError(
                f"Programming error class {err_cls.__name__} cannot be used as an unavailable error"
            )

    # Construct public text: title + ' — ' + summary when summary nonempty, else title only
    public_text = f"{title} — {summary}" if (summary is not None and summary != "") else title

    try:
        raw_results = embed_texts([public_text], task="similarity")
    except err_tuple:
        return None

    if not isinstance(raw_results, list):
        raise TypeError(f"embed_texts must return a list, got {type(raw_results).__name__}")
    if len(raw_results) != 1:
        raise ValueError(f"embed_texts must return exactly 1 vector, got {len(raw_results)}")

    vec = raw_results[0]
    if not isinstance(vec, list):
        raise TypeError(f"embed_texts vector must be a list, got {type(vec).__name__}")

    stored_copy = validate_storage_vector(vec)

    # Check L2 unit norm
    norm = math.hypot(*stored_copy)
    if abs(norm - 1.0) > _UNIT_NORM_TOLERANCE:
        raise ValueError(f"embedding vector must be L2-normalized (norm approx 1.0, got {norm})")

    return list(stored_copy)


# Alias for callers preferring explicit naming
embed_activity_text = embed_activity
