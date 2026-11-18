"""Blocking, similarity and decide (pure parts).

Owner: M6 | Layer: L3 | Status: partial (feature adapter, baseline similarity/decide)
Private to this module: other modules must not import it.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from math import fsum, isfinite, sqrt
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from rapidfuzz.fuzz import ratio

from app.contracts.activity import (
    ActivityDTO,
    DedupFeatures,
    SessionDTO,
    SimilarityBreakdown,
)
from app.contracts.enums import DuplicateDecision
from app.contracts.extraction import NormalizedActivity, NormalizedSession
from app.modules.catalog.config import DedupConfig, DedupThresholds, DedupWeights, load_dedup_config

_CONFIG = load_dedup_config()
_DEFAULT_THRESHOLDS = _CONFIG.thresholds
_VN_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")

_SIMILARITY_COMPONENTS: tuple[str, ...] = (
    "semantic",
    "fuzzy_title",
    "date",
    "organizer",
    "location",
    "url",
    "total",
)


def dedup_features(
    activity: NormalizedActivity | ActivityDTO,
    embedding: list[float] | None,
    canonical_url: str | None,
) -> DedupFeatures:
    """[pure] Build a DedupFeatures from a NormalizedActivity or ActivityDTO.

    Copies title, summary, organizer, start_at, end_at, location_text,
    campus_code, online_platform exactly. session_starts contains each
    non-None session.start_at in source order (retains duplicates; no
    sorting, guessed dates, end fallback, dedup or overall-date replacement).

    ActivityDTO contributes its id to activity_id; NormalizedActivity has
    no id, so activity_id=None. The explicit embedding and canonical_url
    arguments are authoritative (including None); this function does not
    silently use ActivityDTO.canonical_url/source_urls, fetch vectors,
    generate embeddings or canonicalize URLs.

    Returns a fresh frozen DTO with independent lists (copied embedding,
    independent session_starts) so mutation does not alias inputs.
    Preserves None versus [] for embedding.

    Parameters:
        activity: The source activity DTO.
        embedding: Pre-computed embedding vector, or None if unavailable.
        canonical_url: Already-canonical URL supplied by orchestration, or None.

    Returns:
        A fresh DedupFeatures DTO.

    Examples:
        >>> from datetime import datetime, timezone
        >>> from app.contracts.extraction import NormalizedActivity, NormalizedSession, EligibilityConstraints
        >>> from app.contracts.enums import AttendanceRequirement, ConfidenceLevel
        >>> na = NormalizedActivity(
        ...     title="Test", summary=None, organizer=None,
        ...     format=None, location_text=None, campus_code=None,
        ...     online_platform=None, start_at=None, start_has_time=False,
        ...     end_at=None, sessions=[], attendance_requirement=AttendanceRequirement.UNKNOWN,
        ...     registration_url=None, registration_deadline=None,
        ...     eligibility=EligibilityConstraints(), roles_offered=[], required_evidence=None,
        ...     tags=[], explicit_drl=[], is_past_event=False,
        ...     is_cancellation_notice=False, year_inferred=False,
        ...     confidence_level=ConfidenceLevel.LOW, missing_fields=[],
        ...     warnings=[], uncertain_fields=[], needs_user_confirmation=False,
        ...     field_evidence={},
        ... )
        >>> result = dedup_features(na, None, None)
        >>> result.activity_id is None
        True
        >>> result.title
        'Test'
    """
    # Determine activity_id: ActivityDTO has .id, NormalizedActivity does not.
    activity_id: UUID | None = activity.id if isinstance(activity, ActivityDTO) else None

    # Extract session_starts: each non-None start_at in source order.
    sessions: Sequence[SessionDTO] | Sequence[NormalizedSession] = activity.sessions
    session_starts = [s.start_at for s in sessions if s.start_at is not None]

    # Copy embedding to a fresh list if not None, preserving None vs [].
    copied_embedding: list[float] | None = list(embedding) if embedding is not None else None

    return DedupFeatures(
        activity_id=activity_id,
        title=activity.title,
        summary=activity.summary,
        organizer=activity.organizer,
        start_at=activity.start_at,
        end_at=activity.end_at,
        session_starts=session_starts,
        location_text=activity.location_text,
        campus_code=activity.campus_code,
        online_platform=activity.online_platform,
        canonical_url=canonical_url,
        embedding=copied_embedding,
    )


def _cosine_similarity(a: Sequence[float] | None, b: Sequence[float] | None) -> float | None:
    """Compute cosine without overflowing on large finite vector components.

    Missing, empty or zero vectors have no cosine and return None. This helper
    leaves their interpretation to its caller; it does not select a fallback,
    convert a negative cosine into a semantic score, or apply dedup thresholds.
    Model dimensions are validated at the embedding boundary, not here.
    Boolean components retain Python's numeric 0/1 meaning in this private helper;
    this does not define which values the embedding boundary accepts.
    """
    if a is None or b is None:
        return None
    if len(a) != len(b):
        raise ValueError("Cosine vectors must have equal lengths")
    if len(a) == 0:
        return None

    try:
        finite = all(isfinite(value) for value in a) and all(isfinite(value) for value in b)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Cosine vectors must contain finite numbers") from exc
    if not finite:
        raise ValueError("Cosine vectors must contain finite numbers")

    scale_a = max(abs(value) for value in a)
    scale_b = max(abs(value) for value in b)
    if scale_a == 0 or scale_b == 0:
        return None

    scaled_a = [value / scale_a for value in a]
    scaled_b = [value / scale_b for value in b]
    dot = fsum(left * right for left, right in zip(scaled_a, scaled_b, strict=True))
    norm_a = sqrt(fsum(value * value for value in scaled_a))
    norm_b = sqrt(fsum(value * value for value in scaled_b))
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def _validate_unit_value(value: object, name: str) -> None:
    """Reject invalid score/threshold numbers without leaking conversion overflow."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a numeric float, got {type(value).__name__}")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} must be representable as a finite number") from exc
    if not isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be within [0.0, 1.0]")


def _validate_similarity_breakdown(sim: Any) -> None:
    """Validate that sim is a SimilarityBreakdown with finite components in [0.0, 1.0]."""
    if not isinstance(sim, SimilarityBreakdown):
        raise TypeError(f"sim must be a SimilarityBreakdown instance, got {type(sim).__name__}")

    for component in _SIMILARITY_COMPONENTS:
        _validate_unit_value(getattr(sim, component), f"SimilarityBreakdown.{component}")


def _decide_with_thresholds(
    sim: SimilarityBreakdown,
    same_url: bool,
    dates_disjoint: bool,
    *,
    thresholds: DedupThresholds,
) -> DuplicateDecision:
    """[pure] Evaluate duplicate decision with explicitly injected thresholds.

    Baseline rule order (spec §6.6.4):
    1. Known dates_disjoint is an absolute prohibition on SAME, including URL shortcut.
       If dates_disjoint is True: returns POSSIBLE if total >= possible_threshold,
       else DIFFERENT.
    2. Otherwise, same_url supplied by caller is the baseline same-URL compatible-date
       shortcut and returns SAME.
    3. Otherwise, total >= same_threshold and date == 1 returns SAME.
    4. All remaining total >= possible_threshold returns POSSIBLE.
    5. All other cases return DIFFERENT.

    Parameters:
        sim: Validated SimilarityBreakdown with finite numeric components in [0.0, 1.0].
        same_url: Whether caller established compatible same-URL shortcut.
        dates_disjoint: Whether dates are known to be disjoint.
        thresholds: Injected DedupThresholds (same >= possible in [0.0, 1.0]).

    Returns:
        DuplicateDecision: SAME, POSSIBLE, or DIFFERENT.

    Raises:
        TypeError: If sim is not a SimilarityBreakdown, flags are not bools,
            or thresholds is not a DedupThresholds instance.
        ValueError: If any component of sim or thresholds is non-finite,
            out of range [0.0, 1.0], or if thresholds.possible > thresholds.same.
    """
    _validate_similarity_breakdown(sim)

    if not isinstance(same_url, bool):
        raise TypeError(f"same_url must be a bool, got {type(same_url).__name__}")
    if not isinstance(dates_disjoint, bool):
        raise TypeError(f"dates_disjoint must be a bool, got {type(dates_disjoint).__name__}")

    if not isinstance(thresholds, DedupThresholds):
        raise TypeError(
            f"thresholds must be a DedupThresholds instance, got {type(thresholds).__name__}"
        )
    for name in ("same", "possible"):
        _validate_unit_value(getattr(thresholds, name), f"thresholds.{name}")
    if thresholds.possible > thresholds.same:
        raise ValueError(
            f"thresholds.possible ({thresholds.possible}) cannot be greater than thresholds.same ({thresholds.same})"
        )

    if dates_disjoint:
        if sim.total >= thresholds.possible:
            return DuplicateDecision.POSSIBLE
        return DuplicateDecision.DIFFERENT

    if same_url:
        return DuplicateDecision.SAME

    if sim.total >= thresholds.same and sim.date == 1:
        return DuplicateDecision.SAME

    if sim.total >= thresholds.possible:
        return DuplicateDecision.POSSIBLE

    return DuplicateDecision.DIFFERENT


def decide(sim: SimilarityBreakdown, same_url: bool, dates_disjoint: bool) -> DuplicateDecision:
    """[pure] Determine if an activity is duplicate (SAME, POSSIBLE, or DIFFERENT).

    Evaluates similarity breakdown and deterministic flags according to
    spec §6.6.4 and doc 03 §4.4:
    1. Known dates_disjoint is an absolute prohibition on SAME (even with same_url).
    2. Otherwise, same_url (with compatible dates) shortcuts directly to SAME.
    3. Otherwise, total >= same_threshold (0.85) AND date == 1 returns SAME.
    4. Otherwise, total >= possible_threshold (0.65) returns POSSIBLE.
    5. All other cases return DIFFERENT.

    Thresholds are loaded once at module import from data/config/dedup.yaml (IO-18).

    Parameters:
        sim: SimilarityBreakdown with finite components in [0.0, 1.0].
        same_url: Whether caller established compatible same-URL shortcut.
        dates_disjoint: Whether dates are known to be disjoint (> 1 day apart).

    Returns:
        DuplicateDecision: SAME, POSSIBLE, or DIFFERENT.

    Raises:
        TypeError: If sim is not a SimilarityBreakdown or flags are not bools.
        ValueError: If any SimilarityBreakdown component is non-finite or outside [0.0, 1.0].

    Examples:
        >>> from app.contracts.activity import SimilarityBreakdown
        >>> from app.contracts.enums import DuplicateDecision
        >>> sim_same = SimilarityBreakdown(
        ...     semantic=0.85, fuzzy_title=0.85, date=1.0, organizer=0.85,
        ...     location=0.85, url=0.85, total=0.85
        ... )
        >>> decide(sim_same, same_url=False, dates_disjoint=False)
        <DuplicateDecision.SAME: 'same'>
        >>> decide(sim_same, same_url=False, dates_disjoint=True)
        <DuplicateDecision.POSSIBLE: 'possible'>
    """
    return _decide_with_thresholds(
        sim,
        same_url,
        dates_disjoint,
        thresholds=_DEFAULT_THRESHOLDS,
    )


@dataclass(frozen=True)
class _ScoredPair:
    """Internal availability evidence; a measured zero is not a missing vector."""

    breakdown: SimilarityBreakdown
    semantic_available: bool


def _scoring_text(value: str | None) -> str:
    """Normalize a temporary scoring string, never a stored/merged field."""
    return " ".join(unicodedata.normalize("NFC", value or "").casefold().split())


def _text_score(left: str | None, right: str | None) -> float:
    a, b = _scoring_text(left), _scoring_text(right)
    return ratio(a, b) / 100.0 if a and b else 0.0


def _local_day(value: datetime) -> date:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("Dedup timestamps must be timezone-aware UTC (IO-31)")
    return value.astimezone(_VN_ZONE).date()


def _validate_feature_dates(features: DedupFeatures) -> None:
    for value in (features.start_at, features.end_at, *features.session_starts):
        if value is not None:
            _local_day(value)
    if (
        features.start_at is not None
        and features.end_at is not None
        and features.end_at < features.start_at
    ):
        raise ValueError("Dedup end_at cannot precede start_at")


def _date_ranges(features: DedupFeatures) -> list[tuple[datetime, datetime | None]]:
    # Explicit session dates are points, not a fabricated continuous range.
    if features.session_starts:
        return [(value, None) for value in features.session_starts]
    if features.start_at is None:
        return []
    return [(features.start_at, features.end_at)]


def _date_facts_overlap(
    a: tuple[datetime, datetime | None], b: tuple[datetime, datetime | None]
) -> bool:
    """Check explicit half-open intervals or known start instants (IO-34)."""
    start_a, end_a = a
    start_b, end_b = b
    if end_a is not None and end_b is not None:
        return max(start_a, start_b) < min(end_a, end_b)
    if end_a is not None:
        return start_a <= start_b < end_a
    if end_b is not None:
        return start_b <= start_a < end_b
    return start_a == start_b


def _date_score(a: DedupFeatures, b: DedupFeatures) -> float:
    """Characterize known local days without inventing dates between sessions.

    Same known start day scores 1; explicit range overlap scores .5; absent
    start facts score .5; nonoverlapping known days score 0. An absent end
    is represented by the known start instant only, not guessed duration. These
    scoring choices do not implement the separate caller's disjoint-date guard.
    """
    left, right = _date_ranges(a), _date_ranges(b)
    if not left or not right:
        return 0.5
    if {_local_day(start) for start, _ in left} & {_local_day(start) for start, _ in right}:
        return 1.0
    if any(_date_facts_overlap(a_fact, b_fact) for a_fact in left for b_fact in right):
        return 0.5
    return 0.0


def _location_score(a: DedupFeatures, b: DedupFeatures) -> float:
    # Codes/platforms compare exactly after scoring-only text normalization;
    # venue text can partially match. Unknown pairs never earn agreement.
    scores = [_text_score(a.location_text, b.location_text)]
    for left, right in ((a.campus_code, b.campus_code), (a.online_platform, b.online_platform)):
        normalized_left, normalized_right = _scoring_text(left), _scoring_text(right)
        scores.append(float(bool(normalized_left and normalized_left == normalized_right)))
    return max(scores)


def _weighted_score(scores: Mapping[str, float], weights: DedupWeights) -> float:
    """Compute a relative weighted mean without overflowing finite weights.

    Default repository weights already sum to 1: retain their direct fsum
    formula. For non-unit configurations weights remain relative, without
    mutating configuration or capping a valid individual weight. Scale before
    summing huge/tiny weights. All six weights participate even when semantic
    evidence is unavailable; normalization of available-only signals is B02,
    not this public baseline.
    """
    pairs = []
    for name in _SIMILARITY_COMPONENTS[:-1]:
        score = scores[name]
        _validate_unit_value(score, f"score.{name}")
        weight = getattr(weights, name)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError(f"Weight {name} must be finite and nonnegative")
        try:
            weight = float(weight)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"Weight {name} must be finite and nonnegative") from exc
        if not isfinite(weight) or weight < 0:
            raise ValueError(f"Weight {name} must be finite and nonnegative")
        pairs.append((weight, score))
    scale = max(weight for weight, _ in pairs)
    if scale == 0:
        raise ValueError("At least one signal weight must be positive")
    try:
        denominator = fsum(weight for weight, _ in pairs)
    except OverflowError:
        denominator = None
    if denominator == 1.0:
        return fsum(weight * score for weight, score in pairs)
    scaled = [(weight / scale, score) for weight, score in pairs]
    return fsum(weight * score for weight, score in scaled) / fsum(weight for weight, _ in scaled)


def _similarity_with_config(a: DedupFeatures, b: DedupFeatures, config: DedupConfig) -> _ScoredPair:
    """[pure] Internal baseline scoring with explicit config and availability.

    No missing-semantic policy is decided here. Invalid supplied vectors are
    checked even when the other vector is absent, so fallback cannot hide them.
    """
    if not isinstance(a, DedupFeatures) or not isinstance(b, DedupFeatures):
        raise TypeError("similarity requires two DedupFeatures DTOs")
    if not isinstance(config, DedupConfig):
        raise TypeError("config must be a DedupConfig")
    for features in (a, b):
        _validate_feature_dates(features)
        if features.embedding is not None:
            try:
                valid = all(isfinite(value) for value in features.embedding)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Dedup vectors must contain finite numbers") from exc
            if not valid:
                raise ValueError("Dedup vectors must contain finite numbers")
    cosine = _cosine_similarity(a.embedding, b.embedding)
    scores = {
        "semantic": max(0.0, cosine) if cosine is not None else 0.0,
        "fuzzy_title": _text_score(a.title, b.title),
        "date": _date_score(a, b),
        "organizer": _text_score(a.organizer, b.organizer),
        "location": _location_score(a, b),
        "url": float(bool(a.canonical_url and a.canonical_url == b.canonical_url)),
    }
    breakdown = SimilarityBreakdown(**scores, total=_weighted_score(scores, config.weights))
    _validate_similarity_breakdown(breakdown)
    return _ScoredPair(breakdown, semantic_available=cosine is not None)


def similarity(a: DedupFeatures, b: DedupFeatures) -> SimilarityBreakdown:
    """[pure] Score two DTOs using the repository's six baseline signals.

    Configuration and Vietnam timezone data are loaded once at import. No
    embeddings are generated, URLs canonicalized, clock read or data mutated.
    Missing semantic evidence contributes zero while retaining its weight;
    a zero score alone does not establish whether a vector was available.
    This function does not implement B02 fallback or choose a merge decision.

    Example:
        >>> a = DedupFeatures(activity_id=None, title="A", summary=None, organizer=None,
        ...     start_at=None, end_at=None, session_starts=[], location_text=None,
        ...     campus_code=None, online_platform=None, canonical_url=None, embedding=None)
        >>> similarity(a, a).semantic
        0.0
        >>> similarity(a, a).date
        0.5
    """
    return _similarity_with_config(a, b, _CONFIG).breakdown


@dataclass(frozen=True)
class _DedupPolicyContext:
    """Caller-provided batch and date context for B01/B02 dedup policy evaluation.

    Attributes:
        batch_activity_count: Total activities in current extraction batch, or None if unknown.
        url_candidate_count: Visible matching-URL candidates before cap, or None if unknown.
        dates_compatible: Whether dates are compatible for shortcut eligibility.
        dates_disjoint: Whether dates are known to be disjoint (> 1 day apart).
    """

    batch_activity_count: int | None
    url_candidate_count: int | None
    dates_compatible: bool
    dates_disjoint: bool

    def __post_init__(self) -> None:
        if self.batch_activity_count is not None:
            if isinstance(self.batch_activity_count, bool) or not isinstance(
                self.batch_activity_count, int
            ):
                raise TypeError(
                    f"batch_activity_count must be an int or None, got {type(self.batch_activity_count).__name__}"
                )
            if self.batch_activity_count <= 0:
                raise ValueError(
                    f"batch_activity_count must be positive, got {self.batch_activity_count}"
                )

        if self.url_candidate_count is not None:
            if isinstance(self.url_candidate_count, bool) or not isinstance(
                self.url_candidate_count, int
            ):
                raise TypeError(
                    f"url_candidate_count must be an int or None, got {type(self.url_candidate_count).__name__}"
                )
            if self.url_candidate_count < 0:
                raise ValueError(
                    f"url_candidate_count must be nonnegative, got {self.url_candidate_count}"
                )

        if not isinstance(self.dates_compatible, bool):
            raise TypeError(
                f"dates_compatible must be a bool, got {type(self.dates_compatible).__name__}"
            )
        if not isinstance(self.dates_disjoint, bool):
            raise TypeError(
                f"dates_disjoint must be a bool, got {type(self.dates_disjoint).__name__}"
            )


@dataclass(frozen=True)
class _DedupPolicyResult:
    """Private typed result of sandbox B01/B02 dedup policy evaluation.

    Attributes:
        decision: Final duplicate decision (SAME, POSSIBLE, or DIFFERENT).
        similarity: Evaluated SimilarityBreakdown (recalculated total when semantic unavailable).
        semantic_available: Whether semantic vector cosine was measured and available.
        url_shortcut_used: Whether decision was produced via the eligible URL shortcut.
    """

    decision: DuplicateDecision
    similarity: SimilarityBreakdown
    semantic_available: bool
    url_shortcut_used: bool


def _decide_with_policy(
    a: DedupFeatures,
    b: DedupFeatures,
    *,
    context: _DedupPolicyContext,
    config: DedupConfig,
) -> _DedupPolicyResult:
    """[pure] Private sandbox B01/B02 dedup decision with batch context and fallback policy.

    Implements:
    - B01: Batch URL shortcut eligibility: only eligible when actual same nonempty canonical URL,
      batch_activity_count == 1, url_candidate_count == 1, dates_compatible, and not dates_disjoint.
      Otherwise URL remains a normal scored signal.
    - B02: When semantic evidence is unavailable, recalculates breakdown.total using only
      non-semantic weights (semantic=0.0). A score-only SAME is downgraded to POSSIBLE (no auto-SAME
      by score without semantic). The eligible single-item/unique-URL shortcut may still return SAME.
    """
    if not isinstance(a, DedupFeatures) or not isinstance(b, DedupFeatures):
        raise TypeError("a and b must be DedupFeatures instances")
    if not isinstance(context, _DedupPolicyContext):
        raise TypeError(
            f"context must be a _DedupPolicyContext instance, got {type(context).__name__}"
        )
    if not isinstance(config, DedupConfig):
        raise TypeError(f"config must be a DedupConfig instance, got {type(config).__name__}")

    scored = _similarity_with_config(a, b, config)
    breakdown = scored.breakdown
    semantic_available = scored.semantic_available

    raw_same_url = bool(a.canonical_url and b.canonical_url and a.canonical_url == b.canonical_url)

    url_shortcut_eligible = (
        raw_same_url
        and context.batch_activity_count == 1
        and context.url_candidate_count == 1
        and context.dates_compatible
        and not context.dates_disjoint
    )

    if semantic_available:
        decision = _decide_with_thresholds(
            breakdown,
            same_url=url_shortcut_eligible,
            dates_disjoint=context.dates_disjoint,
            thresholds=config.thresholds,
        )
        url_shortcut_used = url_shortcut_eligible and (decision is DuplicateDecision.SAME)
        return _DedupPolicyResult(
            decision=decision,
            similarity=breakdown,
            semantic_available=True,
            url_shortcut_used=url_shortcut_used,
        )

    # Semantic is unavailable (B02 fallback):
    # Recalculate total using non-semantic weights (semantic=0.0)
    scores = {comp: getattr(breakdown, comp) for comp in _SIMILARITY_COMPONENTS[:-1]}
    nonsemantic_weights = replace(config.weights, semantic=0.0)
    recalculated_total = _weighted_score(scores, nonsemantic_weights)
    breakdown = breakdown.model_copy(update={"total": recalculated_total})

    # The URL exception still passes through the shared validator: a shortcut
    # must not turn an invalid injected configuration into an accepted match.
    decision = _decide_with_thresholds(
        breakdown,
        same_url=url_shortcut_eligible,
        dates_disjoint=context.dates_disjoint,
        thresholds=config.thresholds,
    )
    if decision is DuplicateDecision.SAME and not url_shortcut_eligible:
        decision = DuplicateDecision.POSSIBLE
    url_shortcut_used = url_shortcut_eligible and decision is DuplicateDecision.SAME

    return _DedupPolicyResult(
        decision=decision,
        similarity=breakdown,
        semantic_available=False,
        url_shortcut_used=url_shortcut_used,
    )


__all__ = [
    "_DedupPolicyContext",
    "_DedupPolicyResult",
    "_cosine_similarity",
    "_decide_with_policy",
    "_decide_with_thresholds",
    "decide",
    "dedup_features",
    "similarity",
]
