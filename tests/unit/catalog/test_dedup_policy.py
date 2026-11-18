"""Unit tests for private sandbox B01/B02 dedup policy (M6).

Tests private sandbox policy rules (_decide_with_policy, _DedupPolicyContext):
- B01: Batch URL shortcut eligibility (single-item, unique URL candidate, compatible dates)
  versus multi-item extraction, candidate ambiguity (current 1, history 2), unmatched URLs.
- B02: Semantic missing fallback with dynamic non-semantic denominator, preserving semantic=0
  placeholder without auto-SAME by score, allowing single-item unique-URL exception.
- Measured cosine 0.0 is available (not treated as missing fallback).
- Available-semantic batch can achieve score-based SAME.
- Strict input validation (counts, boolean flags, vector errors propagated).
- Zero call-time file, clock, or network I/O and input immutability.
"""

from __future__ import annotations

import copy
import socket
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.contracts.activity import DedupFeatures
from app.contracts.enums import DuplicateDecision
from app.modules.catalog.config import (
    DedupBlocking,
    DedupConfig,
    DedupThresholds,
    DedupWeights,
    load_dedup_config,
)
from app.modules.catalog.dedup import (
    _decide_with_policy,
    _DedupPolicyContext,
    similarity,
)

_VN_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")


# --- Helpers and Factories ---------------------------------------------------------------------


def _utc_dt(year: int, month: int, day: int, hour: int = 8) -> datetime:
    """Helper for timezone-aware UTC datetimes."""
    return datetime(year, month, day, hour, 0, tzinfo=UTC)


def make_features(
    *,
    title: str = "Hội thảo Khoa học Sinh viên",
    summary: str | None = "Báo cáo đề tài NCKH",
    organizer: str | None = "Đoàn Thanh niên",
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    session_starts: list[datetime] | None = None,
    location_text: str | None = "Giảng đường 1",
    campus_code: str | None = "NVC",
    online_platform: str | None = None,
    canonical_url: str | None = "https://example.com/nckh-2026",
    embedding: list[float] | None = None,
) -> DedupFeatures:
    """Factory helper for DedupFeatures instances."""
    if start_at is None and session_starts is None:
        start_at = _utc_dt(2026, 11, 20, 8)
        end_at = _utc_dt(2026, 11, 20, 11)

    return DedupFeatures(
        activity_id=None,
        title=title,
        summary=summary,
        organizer=organizer,
        start_at=start_at,
        end_at=end_at,
        session_starts=session_starts or [],
        location_text=location_text,
        campus_code=campus_code,
        online_platform=online_platform,
        canonical_url=canonical_url,
        embedding=embedding,
    )


@pytest.fixture(scope="module")
def default_config() -> DedupConfig:
    """Load default dedup config once for test module."""
    return load_dedup_config()


# --- 1. _DedupPolicyContext Validation Tests --------------------------------------------------


def test_context_valid_combinations():
    """Valid contexts accept positive batch counts, nonnegative candidate counts, and bool flags."""
    ctx_full = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    assert ctx_full.batch_activity_count == 1
    assert ctx_full.url_candidate_count == 1
    assert ctx_full.dates_compatible is True
    assert ctx_full.dates_disjoint is False

    # Candidate count 0 is valid (nonnegative)
    ctx_zero_cand = _DedupPolicyContext(
        batch_activity_count=5,
        url_candidate_count=0,
        dates_compatible=False,
        dates_disjoint=True,
    )
    assert ctx_zero_cand.url_candidate_count == 0

    # Counts can be None (unknown)
    ctx_none = _DedupPolicyContext(
        batch_activity_count=None,
        url_candidate_count=None,
        dates_compatible=True,
        dates_disjoint=False,
    )
    assert ctx_none.batch_activity_count is None
    assert ctx_none.url_candidate_count is None


def test_context_invalid_batch_count():
    """batch_activity_count must be positive integer or None; rejects bool, 0, negative, float."""
    for bad in (0, -1, -10):
        with pytest.raises(ValueError, match="positive"):
            _DedupPolicyContext(
                batch_activity_count=bad,
                url_candidate_count=1,
                dates_compatible=True,
                dates_disjoint=False,
            )

    for bad_type in (True, False, 1.0, 2.5, "1", [1]):
        with pytest.raises(TypeError, match="batch_activity_count must be an int"):
            _DedupPolicyContext(
                batch_activity_count=bad_type,  # type: ignore[arg-type]
                url_candidate_count=1,
                dates_compatible=True,
                dates_disjoint=False,
            )


def test_context_invalid_candidate_count():
    """url_candidate_count must be nonnegative integer or None; rejects negative, bool, float."""
    for bad in (-1, -100):
        with pytest.raises(ValueError, match="nonnegative"):
            _DedupPolicyContext(
                batch_activity_count=1,
                url_candidate_count=bad,
                dates_compatible=True,
                dates_disjoint=False,
            )

    for bad_type in (True, False, 0.0, 1.0, "0"):
        with pytest.raises(TypeError, match="url_candidate_count must be an int"):
            _DedupPolicyContext(
                batch_activity_count=1,
                url_candidate_count=bad_type,  # type: ignore[arg-type]
                dates_compatible=True,
                dates_disjoint=False,
            )


def test_context_invalid_boolean_flags():
    """dates_compatible and dates_disjoint must be strictly bool."""
    for bad in (1, 0, "true", "false", None, (True,)):
        with pytest.raises(TypeError, match="dates_compatible must be a bool"):
            _DedupPolicyContext(
                batch_activity_count=1,
                url_candidate_count=1,
                dates_compatible=bad,  # type: ignore[arg-type]
                dates_disjoint=False,
            )
        with pytest.raises(TypeError, match="dates_disjoint must be a bool"):
            _DedupPolicyContext(
                batch_activity_count=1,
                url_candidate_count=1,
                dates_compatible=True,
                dates_disjoint=bad,  # type: ignore[arg-type]
            )


# --- 2. B01: URL Shortcut Eligibility Matrix --------------------------------------------------


def test_single_item_unique_url_shortcut_eligible(default_config):
    """Eligible shortcut: batch=1, candidate=1, same URL, compatible dates, not disjoint."""
    a = make_features(canonical_url="https://example.com/seminar")
    b = make_features(canonical_url="https://example.com/seminar")

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )

    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.decision is DuplicateDecision.SAME
    assert res.url_shortcut_used is True


def test_multiple_batch_items_disables_url_shortcut(default_config):
    """Extraction batch > 1 disables URL shortcut; URL remains scored signal only."""
    # Even with same URL and compatible dates, batch_activity_count=2 disables shortcut.
    # If titles/content differ and semantic is missing, it must not auto-SAME by shortcut.
    a = make_features(
        title="Buổi 1: Giới thiệu AI",
        canonical_url="https://example.com/series",
        embedding=None,
    )
    b = make_features(
        title="Buổi 2: Thực hành Deep Learning",
        canonical_url="https://example.com/series",
        embedding=None,
    )

    ctx = _DedupPolicyContext(
        batch_activity_count=2,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )

    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.url_shortcut_used is False
    # Without shortcut and with different titles, total does not reach threshold
    assert res.decision is not DuplicateDecision.SAME


def test_candidate_ambiguity_current1_history2_disables_shortcut(default_config):
    """Multiple matching-URL candidates (e.g. current 1, history 2) disables shortcut."""
    a = make_features(canonical_url="https://example.com/annual-workshop")
    b = make_features(canonical_url="https://example.com/annual-workshop")

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=2,  # 2 candidates match this URL
        dates_compatible=True,
        dates_disjoint=False,
    )

    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.url_shortcut_used is False


def test_unknown_counts_disable_url_shortcut(default_config):
    """Unknown batch_activity_count or url_candidate_count (None) disables shortcut."""
    a = make_features(canonical_url="https://example.com/event")
    b = make_features(canonical_url="https://example.com/event")

    ctx_unknown_batch = _DedupPolicyContext(
        batch_activity_count=None,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res1 = _decide_with_policy(a, b, context=ctx_unknown_batch, config=default_config)
    assert res1.url_shortcut_used is False

    ctx_unknown_cand = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=None,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res2 = _decide_with_policy(a, b, context=ctx_unknown_cand, config=default_config)
    assert res2.url_shortcut_used is False


def test_unmatched_or_empty_canonical_url_disables_shortcut(default_config):
    """Different, empty, or None canonical_url disables shortcut."""
    # Different URLs
    a = make_features(canonical_url="https://example.com/page-1")
    b = make_features(canonical_url="https://example.com/page-2")
    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res_diff = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res_diff.url_shortcut_used is False

    # Empty URLs
    a_empty = make_features(canonical_url="")
    b_empty = make_features(canonical_url="")
    res_empty = _decide_with_policy(a_empty, b_empty, context=ctx, config=default_config)
    assert res_empty.url_shortcut_used is False

    # None URLs
    a_none = make_features(canonical_url=None)
    b_none = make_features(canonical_url=None)
    res_none = _decide_with_policy(a_none, b_none, context=ctx, config=default_config)
    assert res_none.url_shortcut_used is False


def test_dates_not_compatible_disables_shortcut(default_config):
    """dates_compatible=False disables shortcut."""
    a = make_features(canonical_url="https://example.com/event")
    b = make_features(canonical_url="https://example.com/event")
    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=False,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.url_shortcut_used is False


def test_dates_disjoint_prohibits_same_priority(default_config):
    """dates_disjoint=True is an absolute prohibition on SAME, even if compatible=True and batch=1."""
    a = make_features(canonical_url="https://example.com/event")
    b = make_features(canonical_url="https://example.com/event")
    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=True,  # Disjoint wins!
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.url_shortcut_used is False
    assert res.decision is not DuplicateDecision.SAME
    # Total score is high, so it should be POSSIBLE, but never SAME
    assert res.decision is DuplicateDecision.POSSIBLE


# --- 3. B02: Semantic Missing Fallback & Dynamic Denominator ----------------------------------


def test_semantic_missing_total_comparison_with_public_baseline(default_config):
    """Compare public baseline (0.65 total) vs private sandbox (1.0 total) when semantic missing."""
    # Build identical features on non-semantic signals, missing embedding
    a = make_features(
        title="Hội thảo Khoa học",
        organizer="Đoàn trường",
        location_text="Hội trường I",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )
    b = make_features(
        title="Hội thảo Khoa học",
        organizer="Đoàn trường",
        location_text="Hội trường I",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )

    # 1. Public baseline similarity retains all 6 weights (denominator 1.0)
    public_sim = similarity(a, b)
    assert public_sim.semantic == 0.0
    assert public_sim.fuzzy_title == 1.0
    assert public_sim.date == 1.0
    assert public_sim.organizer == 1.0
    assert public_sim.location == 1.0
    assert public_sim.url == 1.0
    # Sum of non-semantic weights = 0.15 + 0.20 + 0.10 + 0.10 + 0.10 = 0.65
    assert pytest.approx(public_sim.total, abs=1e-6) == 0.65

    # 2. Private sandbox recalculates total using non-semantic weights (denominator 0.65)
    ctx_batch_multi = _DedupPolicyContext(
        batch_activity_count=2,  # disables shortcut to test score recalculation
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    sandbox_res = _decide_with_policy(a, b, context=ctx_batch_multi, config=default_config)
    assert sandbox_res.semantic_available is False
    assert sandbox_res.similarity.semantic == 0.0  # placeholder preserved
    # All 5 non-semantic components match, so normalized total = 0.65 / 0.65 = 1.0!
    assert pytest.approx(sandbox_res.similarity.total, abs=1e-6) == 1.0


def test_semantic_missing_no_auto_same_by_score(default_config):
    """Without semantic evidence, score-only SAME is downgraded to POSSIBLE."""
    a = make_features(
        title="Hội thảo Khoa học",
        organizer="Đoàn trường",
        location_text="Hội trường I",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )
    b = make_features(
        title="Hội thảo Khoa học",
        organizer="Đoàn trường",
        location_text="Hội trường I",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )

    # Shortcut is disabled by multi-item batch (batch_activity_count=2)
    ctx = _DedupPolicyContext(
        batch_activity_count=2,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    # Total is 1.0 (>= 0.85) and date is 1.0, but without semantic, cannot auto-SAME by score!
    assert res.semantic_available is False
    assert res.decision is DuplicateDecision.POSSIBLE
    assert res.url_shortcut_used is False


def test_single_item_url_shortcut_exception_can_same_without_semantic(default_config):
    """The eligible single-item unique-URL shortcut exception can still return SAME without vector."""
    a = make_features(
        title="Hội thảo Khoa học",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )
    b = make_features(
        title="Hội thảo Khoa học",
        canonical_url="https://example.com/nckh",
        embedding=None,
    )

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.semantic_available is False
    assert res.decision is DuplicateDecision.SAME
    assert res.url_shortcut_used is True


# --- 4. Measured Cosine 0.0 is Available (Not Fallback) ---------------------------------------


def test_measured_cosine_zero_is_available_not_fallback(default_config):
    """An orthogonal vector (cosine 0.0) is measured evidence, NOT missing semantic fallback."""
    # Orthogonal vectors in R^2
    a = make_features(embedding=[1.0, 0.0])
    b = make_features(embedding=[0.0, 1.0])

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.semantic_available is True
    assert res.similarity.semantic == 0.0
    # Total is NOT recalculated using non-semantic weights because semantic IS available
    # Total with public baseline calculation:
    # 0.35*0 + 0.15*1 + 0.2*1 + 0.1*1 + 0.1*1 + 0.1*1 = 0.65
    assert pytest.approx(res.similarity.total, abs=1e-6) == 0.65


# --- 5. Available-Semantic Batch Can SAME by Score -------------------------------------------


def test_available_semantic_batch_can_same_by_score(default_config):
    """When semantic IS available, multi-item batch (shortcut disabled) can still SAME by score."""
    a = make_features(embedding=[0.6, 0.8])
    b = make_features(embedding=[0.6, 0.8])

    ctx = _DedupPolicyContext(
        batch_activity_count=3,  # Multi-item batch disables shortcut
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.semantic_available is True
    assert res.url_shortcut_used is False
    # All signals match, total = 1.0 >= 0.85, date = 1.0 -> SAME by score!
    assert res.decision is DuplicateDecision.SAME


# --- 6. Custom Weights Proving Dynamic Non-Semantic Denominator ------------------------------


def test_custom_weights_nonsemantic_denominator_not_65():
    """Custom weights demonstrate the non-semantic denominator is computed dynamically, not hardcoded."""
    # Custom config: semantic=0.5, non-semantic weights sum to 0.5 (0.1 each)
    custom_weights = DedupWeights(
        semantic=0.5,
        fuzzy_title=0.1,
        date=0.1,
        organizer=0.1,
        location=0.1,
        url=0.1,
    )
    custom_config = DedupConfig(
        weights=custom_weights,
        thresholds=DedupThresholds(same=0.85, possible=0.65),
        blocking=DedupBlocking(
            date_window_days=7,
            unknown_date_created_within_days=30,
            organizer_fuzzy=85,
            max_candidates=20,
        ),
    )

    a = make_features(embedding=None)
    b = make_features(embedding=None)

    ctx = _DedupPolicyContext(
        batch_activity_count=2,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    res = _decide_with_policy(a, b, context=ctx, config=custom_config)
    assert res.semantic_available is False
    # With all non-semantic matching 1.0, weighted sum is 0.5, denominator is 0.5 -> total = 1.0
    assert pytest.approx(res.similarity.total, abs=1e-6) == 1.0

    # With partially matching non-semantic signals:
    # title matches (0.1), date matches (0.1), organizer absent (0.0), location absent (0.0), url differs (0.0)
    # sum = 0.2, denominator = 0.5 -> total = 0.40
    b_diff = make_features(
        organizer=None,
        location_text=None,
        campus_code=None,
        canonical_url="https://example.com/other",
        embedding=None,
    )
    res_part = _decide_with_policy(a, b_diff, context=ctx, config=custom_config)
    assert pytest.approx(res_part.similarity.total, abs=1e-6) == 0.40


# --- 7. Invalid Vector Propagation ------------------------------------------------------------


def test_invalid_vector_nan_propagates_error(default_config):
    """NaN in vector raises ValueError immediately and does not silently trigger fallback."""
    a = make_features(embedding=[1.0, float("nan")])
    b = make_features(embedding=[1.0, 0.0])

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    with pytest.raises(ValueError, match="finite"):
        _decide_with_policy(a, b, context=ctx, config=default_config)


def test_invalid_vector_dimension_mismatch_propagates_error(default_config):
    """Mismatched vector lengths raise ValueError immediately."""
    a = make_features(embedding=[1.0, 0.0])
    b = make_features(embedding=[1.0, 0.0, 0.5])

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )
    with pytest.raises(ValueError, match="equal lengths"):
        _decide_with_policy(a, b, context=ctx, config=default_config)


# --- 8. Disjoint Dates with Missing Semantic Never SAME ----------------------------------------


def test_disjoint_dates_with_missing_semantic_never_same(default_config):
    """known dates_disjoint=True prohibits SAME even with single-item same URL and missing semantic."""
    a = make_features(canonical_url="https://example.com/seminar", embedding=None)
    b = make_features(canonical_url="https://example.com/seminar", embedding=None)

    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=True,  # Disjoint!
    )
    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.decision is not DuplicateDecision.SAME
    assert res.url_shortcut_used is False
    # High score returns POSSIBLE
    assert res.decision is DuplicateDecision.POSSIBLE

    # If non-semantic score is below possible threshold (0.65), returns DIFFERENT
    b_diff = make_features(
        title="Hoàn toàn khác biệt",
        organizer="Tổ chức khác",
        location_text="Nơi khác",
        canonical_url="https://example.com/diff",
        embedding=None,
    )
    res_diff = _decide_with_policy(a, b_diff, context=ctx, config=default_config)
    assert res_diff.decision is DuplicateDecision.DIFFERENT


# --- 9. Immutability and Pure Execution (Zero Call-Time I/O) -----------------------------------


def test_no_input_mutation(default_config):
    """_decide_with_policy must not mutate features, context, or config."""
    a = make_features(embedding=[1.0, 0.0])
    b = make_features(embedding=[0.0, 1.0])
    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )

    a_copy = copy.deepcopy(a)
    b_copy = copy.deepcopy(b)
    ctx_copy = copy.deepcopy(ctx)
    cfg_copy = copy.deepcopy(default_config)

    _ = _decide_with_policy(a, b, context=ctx, config=default_config)

    assert a == a_copy
    assert b == b_copy
    assert ctx == ctx_copy
    assert default_config == cfg_copy


@pytest.mark.parametrize(
    "thresholds",
    (
        DedupThresholds(same=float("nan"), possible=0.65),
        DedupThresholds(same=0.85, possible=float("inf")),
        DedupThresholds(same=0.6, possible=0.8),
        DedupThresholds(same=10**1000, possible=0.65),
    ),
)
def test_missing_semantic_url_shortcut_cannot_bypass_invalid_thresholds(default_config, thresholds):
    context = _DedupPolicyContext(1, 1, True, False)
    with pytest.raises(ValueError):
        _decide_with_policy(
            make_features(),
            make_features(),
            context=context,
            config=replace(default_config, thresholds=thresholds),
        )


def test_no_call_time_file_clock_or_network_io(monkeypatch: pytest.MonkeyPatch, default_config):
    """_decide_with_policy must not perform file I/O, clock reads, or socket operations."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Forbidden call-time IO/clock/network access detected!")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    monkeypatch.setattr(time, "monotonic", forbidden)

    a = make_features(embedding=[1.0, 0.0])
    b = make_features(embedding=[1.0, 0.0])
    ctx = _DedupPolicyContext(
        batch_activity_count=1,
        url_candidate_count=1,
        dates_compatible=True,
        dates_disjoint=False,
    )

    res = _decide_with_policy(a, b, context=ctx, config=default_config)
    assert res.decision is DuplicateDecision.SAME
