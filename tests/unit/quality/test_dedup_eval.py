"""Unit tests for the dedup evaluation helpers (T3.6 building block).

Owner: M3 | Layer: test
Rules: spec §6.8.2 (0 unrelated activities merged; >= 80% of true pairs same or possible),
docs/modules/M03_AI_Quality_and_Safety.md §7. Synthetic items; no catalog import here.
"""

import doctest
from datetime import UTC, datetime
from typing import Any

import pytest

from app.contracts.enums import DuplicateDecision
from app.modules.quality import dedup_eval
from app.modules.quality.dedup_eval import (
    PairResult,
    activity_features,
    check_dedup_thresholds,
    dates_disjoint,
    score_dedup,
)
from app.modules.quality.golden import DupPair, GoldenItem


def golden(
    item_id: str, url: str | None = "https://example.edu.vn/a", **activity: Any
) -> GoldenItem:
    labels = {
        "title": "Tham quan công ty VNG",
        "start_date": "2026-11-26",
        "start_time": "09:00",
        "end_date": "2026-11-26",
        "end_time": "11:30",
        "location_text": "VNG Campus",
        **activity,
    }
    labels = {key: value for key, value in labels.items() if value is not ...}  # ... = drop the key
    return GoldenItem.model_validate(
        {
            "id": item_id,
            "source": {"type": "url" if url else "text", "url": url, "collected_on": "2026-11-19"},
            "reference_date": "2026-11-05",
            "text": "Đăng ký tham quan công ty VNG ngày 26/11, 09g00 – 11g30, VNG Campus.",
            "expected": {"is_activity": True, "activities": [labels]},
        }
    )


def result(same: bool, decision: DuplicateDecision, a: str = "G001", b: str = "G002") -> PairResult:
    return PairResult(
        a=a, b=b, same=same, decision=decision, total=0.5, same_url=False, dates_disjoint=False
    )


def test_doctests_pass() -> None:
    failures, _ = doctest.testmod(dedup_eval)
    assert failures == 0


# --- activity_features ---------------------------------------------------------------------


def test_features_copy_the_labels() -> None:
    features = activity_features(golden("G001", campus_code="nvc", organizer="Khoa CNTT"))
    assert features.title == "Tham quan công ty VNG"
    assert features.start_at == datetime(2026, 11, 26, 2, 0, tzinfo=UTC)
    assert features.end_at == datetime(2026, 11, 26, 4, 30, tzinfo=UTC)
    assert features.location_text == "VNG Campus"
    assert (features.campus_code, features.organizer) == ("nvc", "Khoa CNTT")
    assert features.canonical_url == "https://example.edu.vn/a"
    assert features.embedding is None
    assert features.summary is None
    assert features.session_starts == []


def test_features_of_unlabelled_values_are_none() -> None:
    features = activity_features(
        golden("G001", url=None, location_text=..., start_date=..., start_time=...)
    )
    assert features.start_at is None
    assert features.canonical_url is None


def test_features_need_exactly_one_activity() -> None:
    item = golden("G001")
    two = item.model_copy(
        update={
            "expected": item.expected.model_copy(
                update={"activities": item.expected.activities * 2}
            )
        }
    )
    with pytest.raises(ValueError, match="G001"):
        activity_features(two)


# --- dates_disjoint ------------------------------------------------------------------------


def test_same_day_is_not_disjoint() -> None:
    assert not dates_disjoint(activity_features(golden("G001")), activity_features(golden("G002")))


def test_different_days_are_disjoint() -> None:
    other = golden("G002", start_date="2026-11-12", end_date="2026-11-12")
    assert dates_disjoint(activity_features(golden("G001")), activity_features(other))


def test_overlapping_ranges_are_not_disjoint() -> None:
    week = golden(
        "G002", start_date="2026-11-23", start_time=..., end_date="2026-11-28", end_time=...
    )
    assert not dates_disjoint(activity_features(golden("G001")), activity_features(week))


def test_unknown_dates_are_not_disjoint() -> None:
    unknown = golden("G002", start_date=..., start_time=..., end_date=..., end_time=...)
    assert not dates_disjoint(activity_features(golden("G001")), activity_features(unknown))


def test_comparison_uses_local_dates() -> None:
    """23:30 local on 25/11 (16:30 UTC) and 00:30 local on 26/11 (17:30 UTC on 25/11)."""
    late = golden("G001", start_date="2026-11-25", start_time="23:30", end_date=..., end_time=...)
    early = golden("G002", start_date="2026-11-26", start_time="00:30", end_date=..., end_time=...)
    assert dates_disjoint(activity_features(late), activity_features(early))


# --- score_dedup ---------------------------------------------------------------------------


def test_false_same_counts_different_pairs_merged() -> None:
    metrics = score_dedup(
        [
            result(False, DuplicateDecision.SAME, "G001", "G002"),
            result(False, DuplicateDecision.POSSIBLE, "G003", "G004"),
            result(False, DuplicateDecision.DIFFERENT, "G005", "G006"),
        ]
    )
    assert metrics.false_same == 1
    assert metrics.false_same_pairs == ["G001-G002"]
    assert metrics.false_possible == 1


def test_true_pair_recall_counts_same_and_possible() -> None:
    metrics = score_dedup(
        [
            result(True, DuplicateDecision.SAME),
            result(True, DuplicateDecision.POSSIBLE),
            result(True, DuplicateDecision.DIFFERENT, "G007", "G008"),
        ]
    )
    assert (metrics.true_pair_recall.numerator, metrics.true_pair_recall.denominator) == (2, 3)
    assert metrics.missed_pairs == ["G007-G008"]
    assert metrics.true_same == 1


def test_empty_results_have_no_recall_value() -> None:
    metrics = score_dedup([])
    assert metrics.pairs == 0
    assert metrics.true_pair_recall.value is None


def test_thresholds_follow_spec() -> None:
    passing = score_dedup(
        [result(True, DuplicateDecision.SAME), result(False, DuplicateDecision.DIFFERENT)]
    )
    checks = {c.metric: c for c in check_dedup_thresholds(passing)}
    assert checks["false_same"].passed is True
    assert checks["true_pair_recall"].passed is True
    failing = score_dedup(
        [result(True, DuplicateDecision.DIFFERENT), result(False, DuplicateDecision.SAME)]
    )
    checks = {c.metric: c for c in check_dedup_thresholds(failing)}
    assert checks["false_same"].passed is False
    assert checks["true_pair_recall"].passed is False


def test_threshold_without_true_pairs_is_not_passed() -> None:
    checks = {c.metric: c for c in check_dedup_thresholds(score_dedup([]))}
    assert checks["true_pair_recall"].passed is None


def test_pair_lookup_by_id() -> None:
    items = {"G001": golden("G001"), "G002": golden("G002")}
    a, b = dedup_eval.pair_features(DupPair(a="G001", b="G002", same=True), items)
    assert (a.title, b.title) == ("Tham quan công ty VNG", "Tham quan công ty VNG")


def test_pair_features_carry_summaries_and_embeddings() -> None:
    items = {"G001": golden("G001"), "G002": golden("G002")}
    vector = [0.6, 0.8]
    a, b = dedup_eval.pair_features(
        DupPair(a="G001", b="G002", same=True),
        items,
        summaries={"G001": "Tham quan văn phòng VNG."},
        embeddings={"G001": vector},
    )
    assert (a.summary, a.embedding) == ("Tham quan văn phòng VNG.", vector)
    assert (b.summary, b.embedding) == (None, None)  # not given: semantic signal missing


def test_embedding_text_is_m6_public_text() -> None:
    """Same format as catalog/embeddings.py: "title — summary", or the title alone."""
    assert dedup_eval.embedding_text("A", "B") == "A — B"
    assert dedup_eval.embedding_text("A", "") == "A"
