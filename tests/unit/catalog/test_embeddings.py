"""Unit tests for private embedding adapter and storage vector validation (M6-026).

Covers:
1. `validate_storage_vector`:
   - 768-dimensional float32 storage validation for pgvector.
   - Component type/finiteness/overflow checks.
   - Nonzero norm and float32 storage representability.
   - Rejection of broad/bad types (str, bytes, non-Sequence, bool).
   - Detached copy return without modifying input.
2. `embed_activity` / `embed_activity_text`:
   - Strict signature: only title, summary, embed_texts, unavailable_errors.
   - Nonblank title validation before gateway call.
   - Exact public text format: `{title} — {summary}` when summary nonempty, else `{title}`.
   - Exactly one call to embed_texts([public_text], task="similarity").
   - Broad/built-in catch-all error rejection before gateway call.
   - Custom unavailable error fallback to None.
   - Programming/runtime error propagation.
   - Result shape validation: exactly 1 vector of 768 dimensions.
   - L2 unit norm enforcement (approx 1.0, tolerance 1e-5); no silent normalization.
   - Detached copy return.
"""

from __future__ import annotations

import inspect
import math
from typing import Any
from unittest.mock import Mock

import pytest

from app.modules.catalog.embeddings import (
    EMBEDDING_DIM,
    embed_activity,
    embed_activity_text,
    validate_storage_vector,
)


class CustomLLMUnavailableError(Exception):
    """Custom domain exception representing unavailable LLM provider."""


class CustomRateLimitError(Exception):
    """Custom domain exception representing rate limiting."""


class SubclassedValueError(ValueError):
    """Programming error subclass that must be rejected from unavailable tuple."""


class CustomDirectBaseException(BaseException):
    """Direct BaseException subclass that must be rejected from unavailable tuple."""


class UnlistedCustomBaseException(BaseException):
    """Unlisted direct BaseException subclass that must propagate if raised."""


def _unit_vector(val: float | None = None) -> list[float]:
    """Create a normalized 768-dimensional float vector."""
    if val is None:
        component = 1.0 / math.sqrt(EMBEDDING_DIM)
        return [component] * EMBEDDING_DIM
    # Single-axis unit vector
    vec = [0.0] * EMBEDDING_DIM
    vec[0] = val
    return vec


# --- Part 1: validate_storage_vector tests ----------------------------------------------------


def test_validate_storage_vector_success() -> None:
    vec = [0.1] * EMBEDDING_DIM
    result = validate_storage_vector(vec)
    assert len(result) == EMBEDDING_DIM
    assert result == vec
    assert result is not vec  # Detached copy


def test_validate_storage_vector_permits_non_unit_nonzero() -> None:
    # Candidate query builder permits arbitrary non-zero vectors
    vec = [5.0] * EMBEDDING_DIM
    result = validate_storage_vector(vec)
    assert len(result) == EMBEDDING_DIM
    assert result[0] == 5.0


def test_validate_storage_vector_accepts_tiny_float32_subnormal() -> None:
    # Smallest positive subnormal float32 component
    vec = [1.401298464324817e-45] + [0.0] * (EMBEDDING_DIM - 1)
    result = validate_storage_vector(vec)
    assert result[0] == 1.401298464324817e-45


def test_validate_storage_vector_accepts_tuple_and_array() -> None:
    from array import array

    vec_list = [0.1] * EMBEDDING_DIM
    vec_tuple = tuple(vec_list)
    vec_array = array("f", vec_list)

    res_tuple = validate_storage_vector(vec_tuple)
    assert isinstance(res_tuple, list)
    assert len(res_tuple) == EMBEDDING_DIM
    assert res_tuple[0] == pytest.approx(0.1, abs=1e-6)

    res_array = validate_storage_vector(vec_array)
    assert isinstance(res_array, list)
    assert len(res_array) == EMBEDDING_DIM
    assert res_array[0] == pytest.approx(0.1, abs=1e-6)


@pytest.mark.parametrize("bad_input", [None, 123, True, False, "not-a-vec", b"bytes-vec", {"a": 1}])
def test_validate_storage_vector_rejects_non_sequence(bad_input: Any) -> None:
    with pytest.raises(TypeError, match="embedding must be a sequence of floats or None"):
        validate_storage_vector(bad_input)


@pytest.mark.parametrize("bad_len", [0, 1, 767, 769, 1000])
def test_validate_storage_vector_rejects_wrong_dimension(bad_len: int) -> None:
    with pytest.raises(ValueError, match="embedding must have length 768"):
        validate_storage_vector([0.1] * bad_len)


def test_validate_storage_vector_rejects_non_numeric_component() -> None:
    bad_vec: list[Any] = [0.1] * (EMBEDDING_DIM - 1) + ["bad"]
    with pytest.raises(ValueError, match="must be a finite number"):
        validate_storage_vector(bad_vec)


@pytest.mark.parametrize("bool_val", [True, False])
def test_validate_storage_vector_rejects_bool_component(bool_val: bool) -> None:
    bad_vec: list[Any] = [0.1] * (EMBEDDING_DIM - 1) + [bool_val]
    with pytest.raises(ValueError, match="must be a finite number"):
        validate_storage_vector(bad_vec)


@pytest.mark.parametrize("non_finite", [math.nan, math.inf, -math.inf])
def test_validate_storage_vector_rejects_non_finite_component(non_finite: float) -> None:
    bad_vec = [0.1] * (EMBEDDING_DIM - 1) + [non_finite]
    with pytest.raises(ValueError, match="must be finite"):
        validate_storage_vector(bad_vec)


def test_validate_storage_vector_rejects_huge_int_overflow() -> None:
    bad_vec: list[Any] = [0.1] * (EMBEDDING_DIM - 1) + [10**1000]
    with pytest.raises(ValueError, match="must be finite"):
        validate_storage_vector(bad_vec)


@pytest.mark.parametrize("overflow_val", [1e100, -1e100])
def test_validate_storage_vector_rejects_float32_overflow(overflow_val: float) -> None:
    bad_vec = [overflow_val] * EMBEDDING_DIM
    with pytest.raises(
        ValueError, match="embedding must remain finite in pgvector float32 storage"
    ):
        validate_storage_vector(bad_vec)


def test_validate_storage_vector_rejects_all_zero_norm() -> None:
    zero_vec = [0.0] * EMBEDDING_DIM
    with pytest.raises(
        ValueError, match="embedding must have nonzero norm in pgvector float32 storage"
    ):
        validate_storage_vector(zero_vec)


@pytest.mark.parametrize("underflow_val", [1e-100, -1e-100])
def test_validate_storage_vector_rejects_float32_underflow_to_zero(underflow_val: float) -> None:
    # When all 768 elements underflow float32 to zero, the float32 norm is zero
    underflow_vec = [underflow_val] * EMBEDDING_DIM
    with pytest.raises(
        ValueError, match="embedding must have nonzero norm in pgvector float32 storage"
    ):
        validate_storage_vector(underflow_vec)


# --- Part 2: embed_activity signature and input validation ------------------------------------


def test_embed_activity_signature_and_alias() -> None:
    assert embed_activity is embed_activity_text
    sig = inspect.signature(embed_activity)
    params = list(sig.parameters)
    assert params == ["title", "summary", "embed_texts", "unavailable_errors"]
    assert sig.parameters["embed_texts"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["unavailable_errors"].kind is inspect.Parameter.KEYWORD_ONLY
    # Signature forbids user_id, actor_user_id, email, db, clock, or ActivityDTO
    for forbidden in ["user_id", "actor_user_id", "email", "db", "clock", "activity"]:
        assert forbidden not in params


@pytest.mark.parametrize("bad_title", [None, 123, True, [], {}])
def test_embed_activity_rejects_non_str_title(bad_title: Any) -> None:
    mock_embed = Mock()
    with pytest.raises(TypeError, match="title must be a str"):
        embed_activity(
            bad_title,
            summary="Hội thảo",
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )
    mock_embed.assert_not_called()


@pytest.mark.parametrize("blank_title", ["", "   ", "\t\n  "])
def test_embed_activity_rejects_blank_title(blank_title: str) -> None:
    mock_embed = Mock()
    with pytest.raises(ValueError, match="title must be a nonempty string"):
        embed_activity(
            blank_title,
            summary="Hội thảo",
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )
    mock_embed.assert_not_called()


@pytest.mark.parametrize("bad_summary", [123, True, [], {}])
def test_embed_activity_rejects_non_str_summary(bad_summary: Any) -> None:
    mock_embed = Mock()
    with pytest.raises(TypeError, match="summary must be a str or None"):
        embed_activity(
            "Tên hoạt động",
            summary=bad_summary,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )
    mock_embed.assert_not_called()


def test_embed_activity_rejects_non_callable_gateway() -> None:
    with pytest.raises(TypeError, match="embed_texts must be callable"):
        embed_activity(
            "Tên hoạt động",
            summary=None,
            embed_texts="not-callable",  # type: ignore[arg-type]
            unavailable_errors=CustomLLMUnavailableError,
        )


@pytest.mark.parametrize("bad_errors_type", [123, "error", ["error"], None])
def test_embed_activity_rejects_bad_unavailable_errors_type(bad_errors_type: Any) -> None:
    mock_embed = Mock()
    with pytest.raises(TypeError, match="unavailable_errors must be a tuple"):
        embed_activity(
            "Tên hoạt động",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=bad_errors_type,
        )
    mock_embed.assert_not_called()


def test_embed_activity_rejects_empty_unavailable_errors_tuple() -> None:
    mock_embed = Mock()
    with pytest.raises(ValueError, match="must contain at least one exception class"):
        embed_activity(
            "Tên hoạt động",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=(),
        )
    mock_embed.assert_not_called()


@pytest.mark.parametrize(
    "broad_class",
    [
        Exception,
        BaseException,
        KeyboardInterrupt,
        SystemExit,
        GeneratorExit,
        CustomDirectBaseException,
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        RuntimeError,
        SubclassedValueError,
    ],
)
def test_embed_activity_rejects_broad_or_builtin_unavailable_classes(
    broad_class: type[BaseException],
) -> None:
    mock_embed = Mock()
    with pytest.raises(ValueError, match="Broad|BaseException|Built-in|Programming"):
        embed_activity(
            "Tên hoạt động",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=(broad_class,),  # type: ignore[arg-type]
        )
    mock_embed.assert_not_called()


def test_embed_activity_rejects_custom_direct_base_exception_single_class() -> None:
    mock_embed = Mock()
    with pytest.raises(ValueError, match="Broad|BaseException"):
        embed_activity(
            "Tên hoạt động",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomDirectBaseException,  # type: ignore[arg-type]
        )
    mock_embed.assert_not_called()


# --- Part 3: Public text construction and gateway calls --------------------------------------


def test_embed_activity_public_text_title_only_when_summary_none() -> None:
    mock_embed = Mock(return_value=[_unit_vector(1.0)])
    result = embed_activity(
        "Hội thảo Nghiên cứu Khoa học",
        summary=None,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    mock_embed.assert_called_once_with(["Hội thảo Nghiên cứu Khoa học"], task="similarity")
    assert result is not None
    assert len(result) == EMBEDDING_DIM


def test_embed_activity_public_text_title_only_when_summary_empty_string() -> None:
    mock_embed = Mock(return_value=[_unit_vector(1.0)])
    result = embed_activity(
        "Hội thảo Nghiên cứu Khoa học",
        summary="",
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    mock_embed.assert_called_once_with(["Hội thảo Nghiên cứu Khoa học"], task="similarity")
    assert result is not None


@pytest.mark.parametrize("whitespace_summary", [" ", "   ", "\t\n  "])
def test_embed_activity_public_text_preserves_whitespace_summary_with_em_dash(
    whitespace_summary: str,
) -> None:
    mock_embed = Mock(return_value=[_unit_vector(1.0)])
    title = "Hội thảo Nghiên cứu Khoa học"
    result = embed_activity(
        title,
        summary=whitespace_summary,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    expected_text = f"{title} — {whitespace_summary}"
    mock_embed.assert_called_once_with([expected_text], task="similarity")
    assert result is not None


def test_embed_activity_public_text_title_and_summary_separated_by_em_dash() -> None:
    mock_embed = Mock(return_value=[_unit_vector(1.0)])
    title = "Hội thảo AI & Robotics"
    summary = "Giới thiệu các ứng dụng thực tế."
    result = embed_activity(
        title,
        summary=summary,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    expected_text = f"{title} — {summary}"
    mock_embed.assert_called_once_with([expected_text], task="similarity")
    assert result is not None


def test_embed_activity_preserves_untrusted_strings_without_normalization() -> None:
    mock_embed = Mock(return_value=[_unit_vector(1.0)])
    untrusted_title = "Tiêu đề 'có dấu nháy' & <script>alert(1)</script>"
    untrusted_summary = 'Mô tả "kép" \n\r và \t ký tự lạ.'
    embed_activity(
        untrusted_title,
        summary=untrusted_summary,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    expected_text = f"{untrusted_title} — {untrusted_summary}"
    mock_embed.assert_called_once_with([expected_text], task="similarity")


# --- Part 4: Unavailable fallback and error propagation ---------------------------------------


def test_embed_activity_catches_custom_unavailable_and_returns_none() -> None:
    mock_embed = Mock(side_effect=CustomLLMUnavailableError("Quota exceeded or 503"))
    result = embed_activity(
        "Hội thảo",
        summary=None,
        embed_texts=mock_embed,
        unavailable_errors=(CustomLLMUnavailableError, CustomRateLimitError),
    )
    assert result is None


def test_embed_activity_propagates_unlisted_runtime_errors() -> None:
    mock_embed = Mock(side_effect=RuntimeError("Unexpected connection abort"))
    with pytest.raises(RuntimeError, match="Unexpected connection abort"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_propagates_programming_errors() -> None:
    mock_embed = Mock(side_effect=TypeError("Bad argument in internal implementation"))
    with pytest.raises(TypeError, match="Bad argument"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_propagates_unlisted_custom_base_exception() -> None:
    mock_embed = Mock(side_effect=UnlistedCustomBaseException("Direct interruption abort"))
    with pytest.raises(UnlistedCustomBaseException, match="Direct interruption abort"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_propagates_keyboard_interrupt() -> None:
    mock_embed = Mock(side_effect=KeyboardInterrupt("User cancelled"))
    with pytest.raises(KeyboardInterrupt, match="User cancelled"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


# --- Part 5: Result format, dimension, and L2 unit norm checks -------------------------------


@pytest.mark.parametrize("bad_ret", [None, "vector", {"vec": []}, 123])
def test_embed_activity_rejects_non_list_result(bad_ret: Any) -> None:
    mock_embed = Mock(return_value=bad_ret)
    with pytest.raises(TypeError, match="embed_texts must return a list"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


@pytest.mark.parametrize("bad_count", [[], [_unit_vector(1.0), _unit_vector(1.0)]])
def test_embed_activity_rejects_wrong_vector_count(bad_count: list[Any]) -> None:
    mock_embed = Mock(return_value=bad_count)
    with pytest.raises(ValueError, match="embed_texts must return exactly 1 vector"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_rejects_inner_tuple_result() -> None:
    tuple_vec = tuple(_unit_vector(1.0))
    mock_embed = Mock(return_value=[tuple_vec])
    with pytest.raises(TypeError, match="embed_texts vector must be a list, got tuple"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_rejects_inner_array_result() -> None:
    from array import array

    array_vec = array("f", _unit_vector(1.0))
    mock_embed = Mock(return_value=[array_vec])
    with pytest.raises(TypeError, match="embed_texts vector must be a list, got array"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


@pytest.mark.parametrize("bad_inner", [None, 123, "vector", {"a": 1}])
def test_embed_activity_rejects_inner_non_list_result(bad_inner: Any) -> None:
    mock_embed = Mock(return_value=[bad_inner])
    with pytest.raises(TypeError, match="embed_texts vector must be a list"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


@pytest.mark.parametrize(
    ("malformed_vec", "err_type", "match_str"),
    [
        ([0.1] * 767, ValueError, "embedding must have length 768"),
        ([0.1] * 769, ValueError, "embedding must have length 768"),
        ([0.1] * 767 + ["bad"], ValueError, "must be a finite number"),
        ([0.1] * 767 + [True], ValueError, "must be a finite number"),
        ([0.1] * 767 + [math.nan], ValueError, "must be finite"),
        ([0.1] * 767 + [math.inf], ValueError, "must be finite"),
        ([1e100] * 768, ValueError, "remain finite in pgvector float32 storage"),
        ([0.0] * 768, ValueError, "nonzero norm in pgvector float32 storage"),
        ([2.0 / math.sqrt(EMBEDDING_DIM)] * 768, ValueError, "must be L2-normalized"),
    ],
)
def test_embed_activity_rejects_malformed_vector_through_adapter(
    malformed_vec: list[Any],
    err_type: type[Exception],
    match_str: str,
) -> None:
    mock_embed = Mock(return_value=[malformed_vec])
    with pytest.raises(err_type, match=match_str):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_rejects_non_unit_vector() -> None:
    # Norm = 2.0 (not unit)
    non_unit_vec = [2.0 / math.sqrt(EMBEDDING_DIM)] * EMBEDDING_DIM
    mock_embed = Mock(return_value=[non_unit_vec])
    with pytest.raises(ValueError, match="embedding vector must be L2-normalized"):
        embed_activity(
            "Hội thảo",
            summary=None,
            embed_texts=mock_embed,
            unavailable_errors=CustomLLMUnavailableError,
        )


def test_embed_activity_accepts_unit_vector_within_tolerance() -> None:
    # Exact normalized vector: norm = 1.0
    unit_vec = _unit_vector()
    mock_embed = Mock(return_value=[unit_vec])
    result = embed_activity(
        "Hội thảo",
        summary=None,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    assert result is not None
    assert len(result) == EMBEDDING_DIM
    assert abs(math.hypot(*result) - 1.0) <= 1e-5


def test_embed_activity_accepts_tiny_float32_subnormal_in_unit_vector() -> None:
    # Unit vector with one tiny subnormal component along axis 1 and 1.0 along axis 0
    tiny_val = 1.401298464324817e-45
    vec = [1.0, tiny_val] + [0.0] * (EMBEDDING_DIM - 2)
    mock_embed = Mock(return_value=[vec])
    result = embed_activity(
        "Hội thảo",
        summary=None,
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    assert result is not None
    assert result[1] == tiny_val
    assert abs(math.hypot(*result) - 1.0) <= 1e-5


def test_embed_activity_returns_valid_detached_list_witness() -> None:
    original = _unit_vector(1.0)
    returned_from_gateway = list(original)
    mock_embed = Mock(return_value=[returned_from_gateway])
    result = embed_activity(
        "Hội thảo",
        summary="Mô tả",
        embed_texts=mock_embed,
        unavailable_errors=CustomLLMUnavailableError,
    )
    assert result is not None
    assert isinstance(result, list)
    assert result == original
    assert result is not returned_from_gateway
    # Mutating result does not affect gateway payload
    result[0] = 999.0
    assert returned_from_gateway[0] == 1.0
    # Mutating gateway payload does not affect result
    returned_from_gateway[1] = 888.0
    assert result[1] == 0.0


def test_no_public_service_exports() -> None:
    import app.modules.catalog.service as catalog_service

    for name in (
        "embed_activity",
        "validate_storage_vector",
        "embed_activity_text",
        "EMBEDDING_DIM",
    ):
        assert name not in catalog_service.__all__
