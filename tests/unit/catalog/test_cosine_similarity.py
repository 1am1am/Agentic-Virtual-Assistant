"""Numerical contract for the M6-private cosine helper; no model-quality claims."""

import math
import random

import pytest

from app.modules.catalog.dedup import _cosine_similarity


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ([0.8, 0.6], [1.0, 0.0], 0.8),
        ([1.0, 0.0], [0.0, 1.0], 0.0),
        ([1.0, 2.0], [-1.0, -2.0], -1.0),
        ([2.0, 0.0], [3.0, 0.0], 1.0),
        ([1e200, 0.0], [1e200, 0.0], 1.0),
        ([1e-200, 0.0], [1e-200, 0.0], 1.0),
        ([1e308, 1e308], [1e308, -1e308], 0.0),
        ([1e308, -1e308], [1e308, -1e308], 1.0),
        ([1e-320, 0.0], [1.0, 0.0], 1.0),
        ([1e308, 1e308], [1e-308, 1e-308], 1.0),
        ([0.8, 0.6] + [0.0] * 766, [1.0] + [0.0] * 767, 0.8),
        ([True, False], [1.0, 0.0], 1.0),
    ],
)
def test_known_angles_and_extreme_scales(a, b, expected):
    assert _cosine_similarity(a, b) == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (None, None),
        (None, [1.0]),
        ([1.0], None),
        ([], []),
        ([0.0, 0.0], [1.0, 0.0]),
        ([1.0, 0.0], [0.0, 0.0]),
    ],
)
def test_missing_or_zero_vectors_have_no_cosine(a, b):
    assert _cosine_similarity(a, b) is None


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ([], [1.0]),
        ([1.0], [1.0, 0.0]),
        ([math.nan], [1.0]),
        ([1.0], [math.nan]),
        ([math.inf], [1.0]),
        ([1.0], [-math.inf]),
        (["not-a-number"], [1.0]),
        ([10**1000], [1.0]),
    ],
)
def test_invalid_vectors_raise_value_error(a, b):
    with pytest.raises(ValueError):
        _cosine_similarity(a, b)


def test_symmetry_scaling_and_bounds_on_seeded_vectors():
    rng = random.Random(20261116)
    for _ in range(50):
        a = [rng.uniform(-1.0, 1.0) for _ in range(17)]
        b = [rng.uniform(-1.0, 1.0) for _ in range(17)]
        expected = _cosine_similarity(a, b)
        assert expected is not None
        assert -1.0 <= expected <= 1.0
        assert _cosine_similarity(b, a) == pytest.approx(expected, abs=1e-12)
        assert _cosine_similarity(
            [value * 1e200 for value in a], [value * 1e-200 for value in b]
        ) == pytest.approx(expected, abs=1e-12)
        assert _cosine_similarity(a, [-value for value in b]) == pytest.approx(-expected, abs=1e-12)


def test_helper_does_not_mutate_inputs():
    a = [0.8, 0.6]
    b = [1.0, 0.0]
    _cosine_similarity(a, b)
    assert a == [0.8, 0.6]
    assert b == [1.0, 0.0]
