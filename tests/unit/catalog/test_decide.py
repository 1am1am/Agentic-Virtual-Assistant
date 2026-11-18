"""Unit tests for catalog dedup decision helper and service public entry (M6).

Tests baseline pure decision rules according to spec §6.6.4 and doc 03 §4.4:
- exact 0.85/0.65 threshold boundaries and math.nextafter neighbors
- date=1.0 guard versus lower values
- same_url shortcut precedence and dates_disjoint absolute prohibition on SAME
- component bounds [0.0, 1.0] and non-finite rejection
- strict type validation without string/number bool coercion
- configurable threshold seam (_decide_with_thresholds)
- public service entry re-exports
- zero call-time file, clock, or network I/O and input immutability
"""

from __future__ import annotations

import copy
import datetime
import math
import socket
import time
from typing import Any

import pytest

from app.contracts.activity import SimilarityBreakdown
from app.contracts.enums import DuplicateDecision
from app.modules.catalog.config import DedupThresholds
from app.modules.catalog.dedup import _decide_with_thresholds
from app.modules.catalog.service import decide, dedup_features

# --- Helpers and Factories ---------------------------------------------------------------------


def make_sim(
    *,
    total: float = 0.5,
    date: float = 0.5,
    semantic: float = 0.5,
    fuzzy_title: float = 0.5,
    organizer: float = 0.5,
    location: float = 0.5,
    url: float = 0.5,
) -> SimilarityBreakdown:
    """Construct a SimilarityBreakdown with customizable component values."""
    return SimilarityBreakdown(
        semantic=semantic,
        fuzzy_title=fuzzy_title,
        date=date,
        organizer=organizer,
        location=location,
        url=url,
        total=total,
    )


# --- 1. Service Public Entry Tests ------------------------------------------------------------


def test_service_public_entry_exports():
    """service.py must explicitly export decide and dedup_features."""
    from app.modules.catalog import service

    assert hasattr(service, "decide")
    assert hasattr(service, "dedup_features")
    assert callable(service.decide)
    assert callable(service.dedup_features)
    assert "decide" in service.__all__
    assert "dedup_features" in service.__all__
    assert service.decide is decide
    assert service.dedup_features is dedup_features


def test_service_decide_invocable():
    """Calling decide through service must execute correctly."""
    sim = make_sim(total=0.9, date=1.0)
    decision = decide(sim, same_url=False, dates_disjoint=False)
    assert decision is DuplicateDecision.SAME


# --- 2. Baseline Threshold Boundaries (0.85 and 0.65) ------------------------------------------


def test_exact_same_threshold_and_date_1_returns_same():
    """total == 0.85 and date == 1.0 must return SAME."""
    sim = make_sim(total=0.85, date=1.0)
    assert decide(sim, same_url=False, dates_disjoint=False) is DuplicateDecision.SAME


def test_above_same_threshold_and_date_1_returns_same():
    """total > 0.85 and date == 1.0 must return SAME."""
    just_above = math.nextafter(0.85, 1.0)
    sim_just_above = make_sim(total=just_above, date=1.0)
    assert decide(sim_just_above, same_url=False, dates_disjoint=False) is DuplicateDecision.SAME

    sim_high = make_sim(total=0.99, date=1.0)
    assert decide(sim_high, same_url=False, dates_disjoint=False) is DuplicateDecision.SAME

    sim_max = make_sim(total=1.0, date=1.0)
    assert decide(sim_max, same_url=False, dates_disjoint=False) is DuplicateDecision.SAME


def test_just_below_same_threshold_with_date_1_returns_possible():
    """total < 0.85 (even by one epsilon) must not return SAME; returns POSSIBLE if >= 0.65."""
    just_below = math.nextafter(0.85, 0.0)
    sim = make_sim(total=just_below, date=1.0)
    assert decide(sim, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE


def test_exact_possible_threshold_returns_possible():
    """total == 0.65 returns POSSIBLE regardless of date score (when total < 0.85)."""
    sim_date_low = make_sim(total=0.65, date=0.0)
    assert decide(sim_date_low, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE

    sim_date_high = make_sim(total=0.65, date=1.0)
    assert decide(sim_date_high, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE


def test_just_above_possible_threshold_returns_possible():
    """total just above 0.65 returns POSSIBLE."""
    just_above = math.nextafter(0.65, 1.0)
    sim = make_sim(total=just_above, date=0.5)
    assert decide(sim, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE


def test_just_below_possible_threshold_returns_different():
    """total < 0.65 (even by one epsilon) returns DIFFERENT."""
    just_below = math.nextafter(0.65, 0.0)
    sim = make_sim(total=just_below, date=1.0)
    assert decide(sim, same_url=False, dates_disjoint=False) is DuplicateDecision.DIFFERENT

    sim_low = make_sim(total=0.3, date=0.5)
    assert decide(sim_low, same_url=False, dates_disjoint=False) is DuplicateDecision.DIFFERENT

    sim_zero = make_sim(total=0.0, date=0.0)
    assert decide(sim_zero, same_url=False, dates_disjoint=False) is DuplicateDecision.DIFFERENT


# --- 3. Date Score Guard (sim.date == 1.0 vs lower values) ------------------------------------


def test_high_total_with_date_less_than_1_returns_possible():
    """High total (>= 0.85) cannot return SAME if date is not exactly 1.0."""
    just_below_one = math.nextafter(1.0, 0.0)
    sim_near_one = make_sim(total=0.95, date=just_below_one)
    assert decide(sim_near_one, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE

    sim_date_point_nine = make_sim(total=0.90, date=0.9)
    assert (
        decide(sim_date_point_nine, same_url=False, dates_disjoint=False)
        is DuplicateDecision.POSSIBLE
    )

    sim_date_half = make_sim(total=0.85, date=0.5)
    assert decide(sim_date_half, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE

    sim_date_zero = make_sim(total=1.0, date=0.0)
    assert decide(sim_date_zero, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE


# --- 4. same_url Shortcut and dates_disjoint Guard Priority -----------------------------------


def test_same_url_shortcut_returns_same_when_dates_compatible():
    """same_url=True returns SAME directly when dates_disjoint=False, regardless of scores."""
    sim_low = make_sim(total=0.1, date=0.0)
    assert decide(sim_low, same_url=True, dates_disjoint=False) is DuplicateDecision.SAME

    sim_mid = make_sim(total=0.5, date=0.5)
    assert decide(sim_mid, same_url=True, dates_disjoint=False) is DuplicateDecision.SAME

    sim_high_date_low = make_sim(total=0.95, date=0.2)
    assert decide(sim_high_date_low, same_url=True, dates_disjoint=False) is DuplicateDecision.SAME


def test_dates_disjoint_prohibits_same_even_with_same_url():
    """known dates_disjoint=True is an absolute prohibition on SAME, even if same_url=True."""
    # Disjoint with high total: returns POSSIBLE, never SAME
    sim_high = make_sim(total=0.95, date=1.0)
    assert decide(sim_high, same_url=True, dates_disjoint=True) is DuplicateDecision.POSSIBLE

    sim_at_possible = make_sim(total=0.65, date=0.5)
    assert decide(sim_at_possible, same_url=True, dates_disjoint=True) is DuplicateDecision.POSSIBLE

    # Disjoint with low total: returns DIFFERENT
    sim_below_possible = make_sim(total=0.64, date=0.5)
    assert (
        decide(sim_below_possible, same_url=True, dates_disjoint=True)
        is DuplicateDecision.DIFFERENT
    )

    sim_low = make_sim(total=0.2, date=0.0)
    assert decide(sim_low, same_url=True, dates_disjoint=True) is DuplicateDecision.DIFFERENT


def test_dates_disjoint_with_different_url():
    """known dates_disjoint=True with same_url=False also prohibits SAME."""
    sim_high = make_sim(total=0.99, date=1.0)
    assert decide(sim_high, same_url=False, dates_disjoint=True) is DuplicateDecision.POSSIBLE

    sim_mid = make_sim(total=0.70, date=0.5)
    assert decide(sim_mid, same_url=False, dates_disjoint=True) is DuplicateDecision.POSSIBLE

    sim_low = make_sim(total=0.50, date=0.5)
    assert decide(sim_low, same_url=False, dates_disjoint=True) is DuplicateDecision.DIFFERENT


# --- 5. Component Bounds [0.0, 1.0] and Non-Finite Rejection ---------------------------------


def test_nonfinite_rejected_even_with_same_url():
    """Non-finite component values must raise ValueError and not be bypassed by same_url=True."""
    for bad_total in (float("nan"), float("inf"), float("-inf")):
        sim = make_sim(total=bad_total)
        with pytest.raises(ValueError, match="finite"):
            decide(sim, same_url=True, dates_disjoint=False)
        with pytest.raises(ValueError, match="finite"):
            decide(sim, same_url=False, dates_disjoint=False)


def test_out_of_range_components_raise_value_error():
    """Component values < 0.0 or > 1.0 must raise ValueError."""
    components = ("semantic", "fuzzy_title", "date", "organizer", "location", "url", "total")

    for comp in components:
        # Value > 1.0
        overrides_high = {comp: 1.0001}
        sim_high = make_sim(**overrides_high)
        with pytest.raises(ValueError, match="within \\[0.0, 1.0\\]"):
            decide(sim_high, same_url=False, dates_disjoint=False)

        # Value < 0.0
        overrides_low = {comp: -0.0001}
        sim_low = make_sim(**overrides_low)
        with pytest.raises(ValueError, match="within \\[0.0, 1.0\\]"):
            decide(sim_low, same_url=False, dates_disjoint=False)


def test_nonfinite_in_non_total_components_rejected():
    """Non-finite floats in any component raise ValueError."""
    components = ("semantic", "fuzzy_title", "date", "organizer", "location", "url")
    for comp in components:
        sim = make_sim(**{comp: float("nan")})
        with pytest.raises(ValueError, match="finite"):
            decide(sim, same_url=False, dates_disjoint=False)


# --- 6. Strict Type Validation -----------------------------------------------------------------


def test_invalid_sim_type_raises_type_error():
    """sim must be an instance of SimilarityBreakdown."""
    with pytest.raises(TypeError, match="SimilarityBreakdown"):
        decide(None, same_url=False, dates_disjoint=False)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="SimilarityBreakdown"):
        decide({"total": 0.9}, same_url=False, dates_disjoint=False)  # type: ignore[arg-type]


def test_invalid_same_url_flag_type_raises_type_error():
    """same_url must be a bool; no normalization from string or int."""
    sim = make_sim()
    for bad in ("true", "false", 1, 0, None, [True]):
        with pytest.raises(TypeError, match="same_url must be a bool"):
            decide(sim, same_url=bad, dates_disjoint=False)  # type: ignore[arg-type]


def test_invalid_dates_disjoint_flag_type_raises_type_error():
    """dates_disjoint must be a bool; no normalization from string or int."""
    sim = make_sim()
    for bad in ("true", "false", 1, 0, None, (False,)):
        with pytest.raises(TypeError, match="dates_disjoint must be a bool"):
            decide(sim, same_url=False, dates_disjoint=bad)  # type: ignore[arg-type]


def test_boolean_values_in_similarity_breakdown_rejected():
    """Boolean values for breakdown components must be rejected as invalid floats."""
    sim = make_sim()
    object.__setattr__(sim, "date", True)
    with pytest.raises(TypeError, match="must be a numeric float"):
        decide(sim, same_url=False, dates_disjoint=False)


@pytest.mark.parametrize(
    "component", ("semantic", "fuzzy_title", "date", "organizer", "location", "url", "total")
)
def test_oversized_score_is_validation_error_before_url_shortcut(component):
    # model_copy deliberately bypasses DTO validation, just as object.__setattr__
    # in the existing defensive-validation test. The public guard must still fail cleanly.
    sim = make_sim().model_copy(update={component: 10**1000})
    with pytest.raises(ValueError, match="finite"):
        decide(sim, same_url=True, dates_disjoint=False)


@pytest.mark.parametrize("name", ("same", "possible"))
def test_oversized_injected_threshold_is_validation_error(name):
    values = {"same": 0.85, "possible": 0.65, name: 10**1000}
    with pytest.raises(ValueError, match="finite"):
        _decide_with_thresholds(make_sim(), True, False, thresholds=DedupThresholds(**values))


# --- 7. Configurable Threshold Seam (_decide_with_thresholds) ---------------------------------


def test_custom_injected_thresholds_applied():
    """_decide_with_thresholds respects custom injected same/possible thresholds."""
    custom_thresholds = DedupThresholds(same=0.90, possible=0.70)

    # total = 0.88, date = 1.0:
    # Under default config (0.85) this would be SAME.
    # Under custom thresholds (0.90) this must be POSSIBLE.
    sim = make_sim(total=0.88, date=1.0)
    default_res = decide(sim, same_url=False, dates_disjoint=False)
    assert default_res is DuplicateDecision.SAME

    custom_res = _decide_with_thresholds(
        sim, same_url=False, dates_disjoint=False, thresholds=custom_thresholds
    )
    assert custom_res is DuplicateDecision.POSSIBLE

    # total = 0.91, date = 1.0: reaches custom same threshold
    sim_same = make_sim(total=0.91, date=1.0)
    assert (
        _decide_with_thresholds(
            sim_same, same_url=False, dates_disjoint=False, thresholds=custom_thresholds
        )
        is DuplicateDecision.SAME
    )

    # total = 0.68:
    # Under default config (0.65) this is POSSIBLE.
    # Under custom thresholds (0.70) this is DIFFERENT.
    sim_diff = make_sim(total=0.68, date=0.5)
    assert decide(sim_diff, same_url=False, dates_disjoint=False) is DuplicateDecision.POSSIBLE
    assert (
        _decide_with_thresholds(
            sim_diff, same_url=False, dates_disjoint=False, thresholds=custom_thresholds
        )
        is DuplicateDecision.DIFFERENT
    )


def test_custom_thresholds_validation():
    """_decide_with_thresholds strictly validates custom DedupThresholds."""
    sim = make_sim()

    # possible > same
    with pytest.raises(ValueError, match="cannot be greater than"):
        _decide_with_thresholds(
            sim,
            same_url=False,
            dates_disjoint=False,
            thresholds=DedupThresholds(same=0.6, possible=0.8),
        )

    # out of range
    with pytest.raises(ValueError, match="within \\[0.0, 1.0\\]"):
        _decide_with_thresholds(
            sim,
            same_url=False,
            dates_disjoint=False,
            thresholds=DedupThresholds(same=1.2, possible=0.5),
        )

    with pytest.raises(ValueError, match="within \\[0.0, 1.0\\]"):
        _decide_with_thresholds(
            sim,
            same_url=False,
            dates_disjoint=False,
            thresholds=DedupThresholds(same=0.8, possible=-0.1),
        )

    # non-finite
    with pytest.raises(ValueError, match="finite"):
        _decide_with_thresholds(
            sim,
            same_url=False,
            dates_disjoint=False,
            thresholds=DedupThresholds(same=float("nan"), possible=0.5),
        )

    # wrong type
    with pytest.raises(TypeError, match="DedupThresholds"):
        _decide_with_thresholds(
            sim,
            same_url=False,
            dates_disjoint=False,
            thresholds={"same": 0.85, "possible": 0.65},  # type: ignore[arg-type]
        )


# --- 8. Input Immutability and Zero Call-Time I/O ----------------------------------------------


def test_no_input_mutation():
    """decide must not mutate the input SimilarityBreakdown."""
    sim = make_sim(total=0.85, date=1.0)
    sim_copy = copy.deepcopy(sim)

    _ = decide(sim, same_url=False, dates_disjoint=False)
    assert sim == sim_copy


def test_no_call_time_file_clock_or_network_io(monkeypatch: pytest.MonkeyPatch):
    """decide helper must not perform file I/O, clock reads, or socket operations at call time."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Forbidden call-time IO/clock/network access detected!")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    monkeypatch.setattr(datetime, "datetime", forbidden)

    sim = make_sim(total=0.85, date=1.0)
    decision = decide(sim, same_url=False, dates_disjoint=False)
    assert decision is DuplicateDecision.SAME
