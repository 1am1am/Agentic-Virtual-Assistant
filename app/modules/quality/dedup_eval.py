"""Dedup evaluation helpers (pure): golden labels → DedupFeatures, pair results → metrics.

Owner: M3 | Layer: L1 | Status: implemented (dedup suite, T3.6 building block)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §7 (dedup false-SAME count and recall)

This module never imports the catalog (L3): scripts/run_eval.py calls M6's pure `similarity` and
`decide` and passes the decisions in (docs/handoff/Module_IO_Rules.md §10.3). Features are built
from the human labels, so the suite measures the dedup policy on correct extractions.
"""

from datetime import date

import yaml

from app.contracts.activity import DedupFeatures
from app.contracts.common import FrozenModel
from app.contracts.enums import DuplicateDecision
from app.modules.quality.golden import EVAL_CONFIG_PATH, LOCAL_TZ, DupPair, GoldenItem
from app.modules.quality.metrics import Rate, Threshold, ThresholdResult

DEDUP_THRESHOLDS: dict[str, Threshold] = {
    name: Threshold.model_validate(value)
    for name, value in yaml.safe_load(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))[
        "dedup_thresholds"
    ].items()
}


class PairResult(FrozenModel):
    a: str
    b: str
    same: bool  # golden label
    decision: DuplicateDecision  # M6 decision
    total: float  # M6 similarity total
    same_url: bool
    dates_disjoint: bool


class DedupMetrics(FrozenModel):
    pairs: int
    false_same: int  # golden "different" pairs that M6 would merge automatically
    false_same_pairs: list[str]
    false_possible: int  # golden "different" pairs that would ask the user
    true_pair_recall: Rate  # golden "same" pairs decided same or possible
    true_same: int
    missed_pairs: list[str]


def activity_features(item: GoldenItem) -> DedupFeatures:
    """[pure] DedupFeatures of the single labelled activity of an item (no embedding, no summary).

    Raises ValueError when the item does not have exactly one labelled activity.
    """
    activities = item.expected.activities
    if len(activities) != 1:
        raise ValueError(f"{item.id}: dedup pairs need exactly one labelled activity")
    label = activities[0]
    return DedupFeatures(
        activity_id=None,
        title=label.title,
        summary=None,
        organizer=label.organizer,
        start_at=label.start_at,
        end_at=label.end_at,
        session_starts=[],
        location_text=label.location_text,
        campus_code=label.campus_code,
        online_platform=label.online_platform,
        canonical_url=item.source.url,
        embedding=None,
    )


def pair_features(
    pair: DupPair, items: dict[str, GoldenItem]
) -> tuple[DedupFeatures, DedupFeatures]:
    """[pure] Features of both items of a golden pair."""
    return activity_features(items[pair.a]), activity_features(items[pair.b])


def _local_range(features: DedupFeatures) -> tuple[date, date] | None:
    if features.start_at is None:
        return None
    start = features.start_at.astimezone(LOCAL_TZ).date()
    end = features.end_at.astimezone(LOCAL_TZ).date() if features.end_at else start
    return start, max(start, end)


def dates_disjoint(a: DedupFeatures, b: DedupFeatures) -> bool:
    """[pure] True when both start dates are known and the local date ranges do not overlap.

    >>> from datetime import UTC, datetime
    >>> f = lambda day: DedupFeatures(activity_id=None, title="A", summary=None, organizer=None,
    ...     start_at=datetime(2026, 11, day, 2, tzinfo=UTC), end_at=None, session_starts=[],
    ...     location_text=None, campus_code=None, online_platform=None, canonical_url=None,
    ...     embedding=None)
    >>> dates_disjoint(f(12), f(26)), dates_disjoint(f(26), f(26))
    (True, False)
    """
    left, right = _local_range(a), _local_range(b)
    if left is None or right is None:
        return False
    return left[1] < right[0] or right[1] < left[0]


def score_dedup(results: list[PairResult]) -> DedupMetrics:
    """[pure] Spec §6.8.2 dedup metrics: false SAME count and recall of true pairs."""
    different = [r for r in results if not r.same]
    true_pairs = [r for r in results if r.same]
    false_same = [r for r in different if r.decision == DuplicateDecision.SAME]
    detected = [r.decision != DuplicateDecision.DIFFERENT for r in true_pairs]
    return DedupMetrics(
        pairs=len(results),
        false_same=len(false_same),
        false_same_pairs=[f"{r.a}-{r.b}" for r in false_same],
        false_possible=sum(r.decision == DuplicateDecision.POSSIBLE for r in different),
        true_pair_recall=Rate(numerator=sum(detected), denominator=len(detected)),
        true_same=sum(r.decision == DuplicateDecision.SAME for r in true_pairs),
        missed_pairs=[
            f"{r.a}-{r.b}" for r in true_pairs if r.decision == DuplicateDecision.DIFFERENT
        ],
    )


def check_dedup_thresholds(
    metrics: DedupMetrics, *, thresholds: dict[str, Threshold] = DEDUP_THRESHOLDS
) -> list[ThresholdResult]:
    """[pure] Compare dedup metrics with spec §6.8.2; `passed` None = no data."""
    values = {
        "false_same": float(metrics.false_same),
        "true_pair_recall": metrics.true_pair_recall.value,
    }
    checks = []
    for name, threshold in thresholds.items():
        value = values[name]
        if value is None:
            passed = None
        elif threshold.kind == "min":
            passed = value >= threshold.value
        else:
            passed = value <= threshold.value
        checks.append(
            ThresholdResult(
                metric=name,
                kind=threshold.kind,
                threshold=threshold.value,
                value=value,
                passed=passed,
            )
        )
    return checks
