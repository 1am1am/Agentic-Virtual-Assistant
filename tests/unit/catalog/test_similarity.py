"""Baseline signal characterization, not calibrated dedup/integration evidence."""

import builtins
import math
import random
import socket
import time
import unicodedata
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from app.contracts.activity import DedupFeatures
from app.modules.catalog.config import DedupWeights
from app.modules.catalog.dedup import _CONFIG, _similarity_with_config, _weighted_score
from app.modules.catalog.service import similarity


def dt(day, hour=0):
    return datetime(2026, 11, day, hour, tzinfo=UTC)


def feature(**updates):
    values = dict(
        activity_id=None,
        title="Ngày hội sinh viên",
        summary=None,
        organizer="Đoàn trường",
        start_at=dt(20),
        end_at=None,
        session_starts=[],
        location_text="Phòng A",
        campus_code="NVC",
        online_platform=None,
        canonical_url="https://example.org/event",
        embedding=[1.0, 0.0],
    )
    return DedupFeatures(**(values | updates))


def test_identical_known_facts_score_one_via_public_entry():
    result = similarity(feature(), feature())
    assert set(result.model_dump().values()) == {1.0}


def test_known_cosine_three_fifths_gives_documented_weighted_total():
    result = similarity(feature(), feature(embedding=[3.0, 4.0]))
    assert result.semantic == pytest.approx(0.6)
    assert result.total == pytest.approx(0.86)


def test_missing_and_measured_zero_have_same_baseline_but_different_evidence():
    missing = _similarity_with_config(feature(embedding=None), feature(), _CONFIG)
    measured = _similarity_with_config(feature(), feature(embedding=[0, 1]), _CONFIG)
    assert missing.breakdown.semantic == measured.breakdown.semantic == 0
    assert missing.breakdown.total == measured.breakdown.total == 0.65
    assert missing.semantic_available is False
    assert measured.semantic_available is True
    # Public baseline keeps the .35 semantic weight. It has not applied B02's
    # available-only normalization or made an availability-dependent decision.
    assert similarity(feature(embedding=None), feature()).total == 0.65


def test_negative_cosine_is_zero_score_with_real_measurement():
    result = _similarity_with_config(feature(), feature(embedding=[-1, 0]), _CONFIG)
    assert result.breakdown.semantic == 0
    assert result.semantic_available is True
    assert result.breakdown.total == 0.65


@pytest.mark.parametrize("vector", (None, [0, 0], []))
def test_missing_zero_and_two_empty_vectors_do_not_claim_measurement(vector):
    result = _similarity_with_config(feature(embedding=vector), feature(embedding=vector), _CONFIG)
    assert result.semantic_available is False
    assert result.breakdown.total == 0.65


@pytest.mark.parametrize("bad", ([math.nan], [math.inf], [-math.inf]))
def test_invalid_supplied_vector_not_hidden_by_missing_other_vector(bad):
    with pytest.raises(ValueError, match="finite"):
        similarity(feature(embedding=None), feature(embedding=bad))
    with pytest.raises(ValueError, match="finite"):
        similarity(feature(embedding=bad), feature(embedding=None))


@pytest.mark.parametrize("a,b", (([], [1]), ([1], [1, 2])))
def test_dimension_mismatch_still_raises(a, b):
    with pytest.raises(ValueError, match="length"):
        similarity(feature(embedding=a), feature(embedding=b))


def test_unknown_text_and_urls_do_not_earn_agreement():
    a = feature(title=" ", organizer=None, location_text=None, campus_code=None, canonical_url=None)
    result = similarity(a, a)
    assert (result.fuzzy_title, result.organizer, result.location, result.url) == (0, 0, 0, 0)
    assert result.total == pytest.approx(0.55)  # semantic .35 + known date .20


def test_fuzzy_text_scores_and_no_input_normalization():
    a = feature(title="AB", organizer="AB")
    b = feature(title="AC", organizer="AC")
    result = similarity(a, b)
    assert result.fuzzy_title == result.organizer == 0.5
    assert result.total == pytest.approx(0.875)
    original = "  NGÀY   HỘI SINH VIÊN  "
    a = feature(title=original)
    b = feature(title=unicodedata.normalize("NFD", "ngày hội sinh viên"))
    assert similarity(a, b).fuzzy_title == 1
    assert a.title == original


def test_location_uses_known_venue_campus_or_platform_without_unknown_reward():
    assert similarity(feature(location_text=None), feature(location_text=None)).location == 1
    a = feature(location_text=None, campus_code=None, online_platform="Zoom")
    b = feature(location_text=None, campus_code=None, online_platform=" zoom ")
    assert similarity(a, b).location == 1
    assert similarity(a, feature(location_text=None, campus_code=None)).location == 0


@pytest.mark.parametrize("url", (None, ""))
def test_absent_urls_not_equal_evidence(url):
    assert similarity(feature(canonical_url=url), feature(canonical_url=url)).url == 0


def test_urls_are_explicit_and_not_recanonicalized():
    assert similarity(feature(), feature(canonical_url="https://example.org/event/")).url == 0


@pytest.mark.parametrize(
    "a,b,expected",
    ((dt(20, 23), dt(21, 1), 1), (dt(20, 16), dt(20, 18), 0)),
)
def test_same_day_means_vietnam_calendar_day(a, b, expected):
    assert similarity(feature(start_at=a), feature(start_at=b)).date == expected


def test_known_ranges_overlap_without_same_start_day():
    a, b = feature(start_at=dt(20), end_at=dt(23)), feature(start_at=dt(21), end_at=dt(24))
    assert similarity(a, b).date == 0.5
    assert similarity(a, feature(start_at=dt(25))).date == 0


@pytest.mark.parametrize("end", (None, dt(22, 10)))
def test_touching_half_open_ranges_or_start_points_do_not_overlap(end):
    a = feature(start_at=dt(20, 10), end_at=dt(21, 10))
    b = feature(start_at=dt(21, 10), end_at=end)
    assert similarity(a, b).date == 0
    assert similarity(b, a).date == 0
    # One hour earlier genuinely intersects, regardless of known B duration.
    assert similarity(a, feature(start_at=dt(21, 9), end_at=end)).date == 0.5


def test_unknown_dates_do_not_guess_from_end_only():
    unknown = feature(start_at=None, end_at=dt(25))
    assert similarity(unknown, feature()).date == 0.5
    assert similarity(unknown, unknown).date == 0.5


def test_sparse_sessions_do_not_create_days_between_them():
    a = feature(start_at=dt(20), end_at=dt(24), session_starts=[dt(20), dt(24)])
    b = feature(start_at=dt(22), session_starts=[dt(22)])
    assert similarity(a, b).date == 0
    assert similarity(a, feature(session_starts=[dt(24), dt(24)])).date == 1
    # Neither caller's order nor duplicates were canonicalized/mutated.
    assert a.session_starts == [dt(20), dt(24)]


@pytest.mark.parametrize(
    "bad",
    (datetime(2026, 11, 20), datetime(2026, 11, 20, tzinfo=timezone(timedelta(hours=7)))),
)
def test_non_utc_timestamp_rejected_even_if_unused_by_session_scoring(bad):
    a = feature(start_at=bad, session_starts=[dt(20)])
    with pytest.raises(ValueError, match="UTC"):
        similarity(a, feature())


def test_reversed_explicit_range_rejected():
    with pytest.raises(ValueError, match="precede"):
        similarity(feature(start_at=dt(22), end_at=dt(20)), feature())


@pytest.mark.parametrize("weight", (1e308, 1e-308, 5e-324))
def test_nonunit_extreme_relative_weights_do_not_overflow_or_underflow(weight):
    names = ("semantic", "fuzzy_title", "date", "organizer", "location", "url")
    weights = DedupWeights(**dict.fromkeys(names, weight))
    assert _weighted_score(dict.fromkeys(names, 0.5), weights) == pytest.approx(0.5)
    config = replace(_CONFIG, weights=weights)
    assert _similarity_with_config(feature(), feature(), config).breakdown.total == 1


def test_huge_relative_semantic_weight_can_dominate_without_an_upper_cap():
    weights = replace(_CONFIG.weights, semantic=1e308)
    result = _similarity_with_config(
        feature(), feature(embedding=[3, 4]), replace(_CONFIG, weights=weights)
    )
    assert result.breakdown.total == pytest.approx(0.6)


def test_relative_weight_arithmetic_against_independent_decimal_reference():
    rng = random.Random(617)
    names = ("semantic", "fuzzy_title", "date", "organizer", "location", "url")
    with localcontext() as context:
        context.prec = 80
        for _ in range(100):
            raw_weights = {name: 10.0 ** rng.uniform(-320, 308) for name in names}
            scores = {name: rng.random() for name in names}
            decimal_weights = {
                name: Decimal.from_float(value) for name, value in raw_weights.items()
            }
            numerator = sum(
                decimal_weights[name] * Decimal.from_float(scores[name]) for name in names
            )
            expected = float(numerator / sum(decimal_weights.values()))
            actual = _weighted_score(scores, DedupWeights(**raw_weights))
            assert math.isfinite(actual) and 0 <= actual <= 1
            assert actual == pytest.approx(expected, rel=2e-15, abs=2e-15)


@pytest.mark.parametrize("bad", (0, -1, math.nan, math.inf, True, 10**1000))
def test_invalid_weight_guard_is_explicit(bad):
    names = ("semantic", "fuzzy_title", "date", "organizer", "location", "url")
    weights = DedupWeights(**dict.fromkeys(names, bad))
    with pytest.raises(ValueError):
        _weighted_score(dict.fromkeys(names, 0.5), weights)


def test_symmetric_bounded_immutable_scoring_and_no_calltime_io(monkeypatch):
    a = feature(session_starts=[dt(20), dt(22)])
    b = feature(embedding=[3, 4], title="Ngày hội sinh viên 2026", session_starts=[dt(22)])
    snapshots = (a.model_dump(), b.model_dump())

    def forbidden(*args, **kwargs):
        raise AssertionError("No file, network or clock reads during pure scoring")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    forward, backward = similarity(a, b), similarity(b, a)
    assert forward == backward
    assert all(math.isfinite(value) and 0 <= value <= 1 for value in forward.model_dump().values())
    assert (a.model_dump(), b.model_dump()) == snapshots
