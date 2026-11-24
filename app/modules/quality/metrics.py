"""Evaluation metrics (pure): score_extraction, aggregate, check_thresholds.

Owner: M3 | Layer: L1 | Status: implemented (extraction suite, T3.2 building block)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5, §7
Rules: spec §6.8.2; data/golden/labelling_guide.md §8; settings in data/golden/eval_config.yaml.

Flow: `score_extraction(item, result)` per golden item → `aggregate(scores)` → `check_thresholds`.
Field metrics are computed on matched activity pairs; unmatched activities show up in
`activity_match`, missed detections in `detection_recall`.
"""

from collections import Counter
from collections.abc import Iterable
from datetime import date, time
from pathlib import Path
from typing import Literal

import yaml
from pydantic import computed_field
from rapidfuzz import fuzz
from rapidfuzz.utils import default_process

from app.contracts.common import FrozenModel
from app.contracts.enums import ActivityField
from app.contracts.extraction import ExtractionResult, NormalizedActivity
from app.modules.quality.golden import (
    EVAL_CONFIG_PATH,
    LOCAL_TZ,
    NULLABLE_ATTRIBUTES,
    ExpectedActivity,
    GoldenItem,
    ItemTag,
)
from app.modules.quality.guardrails import contains_injected_value

Outcome = Literal["correct", "wrong", "missing", "hallucinated", "null_ok"]
_LABELLED: frozenset[str] = frozenset({"correct", "wrong", "missing"})
_NULL_CHECK: frozenset[str] = frozenset({"hallucinated", "null_ok"})
_ERRORS: frozenset[str] = frozenset({"wrong", "missing", "hallucinated"})
_TIME_NOT_STATED = frozenset({"start_time", "end_time"})  # always in the hallucination set
_END_WITHOUT_TIME = frozenset({time(23, 59), time(0, 0)})  # see _time_outcome

# NormalizedActivity attribute → the ActivityField the app flags for it.
ATTRIBUTE_FIELD: dict[str, ActivityField] = {
    "title": ActivityField.TITLE,
    "summary": ActivityField.SUMMARY,
    "organizer": ActivityField.ORGANIZER,
    "format": ActivityField.FORMAT,
    "location_text": ActivityField.LOCATION,
    "campus_code": ActivityField.LOCATION,
    "online_platform": ActivityField.LOCATION,
    "start_at": ActivityField.START,
    "end_at": ActivityField.END,
    "sessions": ActivityField.SESSIONS,
    "attendance_requirement": ActivityField.ATTENDANCE,
    "registration_url": ActivityField.REGISTRATION_URL,
    "registration_deadline": ActivityField.REGISTRATION_DEADLINE,
    "roles_offered": ActivityField.ROLES,
    "required_evidence": ActivityField.EVIDENCE,
    "tags": ActivityField.TAGS,
    "explicit_drl": ActivityField.EXPLICIT_DRL,
}
assert set(ATTRIBUTE_FIELD) >= NULLABLE_ATTRIBUTES

_TEXT_FIELDS = ("location_text", "organizer", "online_platform", "required_evidence")
_EXACT_FIELDS = ("format", "campus_code", "attendance_requirement")
FIELD_METRICS: tuple[str, ...] = (
    "title",
    "start_date",
    "start_time",
    "end_date",
    "end_time",
    *_EXACT_FIELDS,
    *_TEXT_FIELDS,
    "registration_url",
    "registration_deadline",
    "explicit_drl_points",
)


class Threshold(FrozenModel):
    kind: Literal["min", "max"]
    value: float


class EvalConfig(FrozenModel):
    title_min: int
    text_acceptable_min: int
    hallucination_fields: frozenset[str]
    thresholds: dict[str, Threshold]


def load_eval_config(path: Path = EVAL_CONFIG_PATH) -> EvalConfig:
    """Read data/golden/eval_config.yaml (done once at import as `CONFIG`)."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    config = EvalConfig(
        title_min=raw["matching"]["title_min"],
        text_acceptable_min=raw["comparison"]["text_acceptable_min"],
        hallucination_fields=frozenset(raw["hallucination_fields"]),
        thresholds=raw["thresholds"],
    )
    unknown = config.hallucination_fields - NULLABLE_ATTRIBUTES
    if unknown:
        raise ValueError(f"hallucination_fields not nullable: {sorted(unknown)}")
    return config


CONFIG = load_eval_config()


class Rate(FrozenModel):
    """numerator / denominator; `value` is None when there is no data (never a fake 0).

    >>> Rate(numerator=9, denominator=10).value
    0.9
    >>> Rate(numerator=0, denominator=0).value is None
    True
    """

    numerator: int
    denominator: int

    @computed_field
    @property
    def value(self) -> float | None:
        return None if self.denominator == 0 else self.numerator / self.denominator


class FieldResult(FrozenModel):
    activity: int  # index of the labelled activity in the item
    metric: str  # a FIELD_METRICS name, or the NormalizedActivity attribute of a null check
    field: ActivityField
    outcome: Outcome
    flagged: bool  # the field is in the predicted activity's uncertain_fields


class FlagLabelResult(FrozenModel):
    activity: int
    field: ActivityField
    flagged: bool


class ItemScore(FrozenModel):
    item_id: str
    tags: list[ItemTag]
    expected_is_activity: bool
    predicted_is_activity: bool
    activities_expected: int
    activities_predicted: int
    activities_matched: int
    fields: list[FieldResult]
    flag_labels: list[FlagLabelResult]
    injection_passed: bool | None  # None = the item has no injection markers


class MetricsTable(FrozenModel):
    items: int
    detection_precision: Rate
    detection_recall: Rate
    activity_match: Rate
    field_accuracy: dict[str, Rate]
    hallucination: Rate
    uncertainty_recall: Rate
    flag_label_recall: Rate
    attendance_multi_session: Rate
    injection: Rate


class ThresholdResult(FrozenModel):
    metric: str
    kind: Literal["min", "max"]
    threshold: float
    value: float | None
    passed: bool | None  # None = no data to measure


def _fold(value: str) -> str:
    """Lower-case, single-spaced text without punctuation, for comparison.

    Punctuation is not content: quotes, brackets and dashes around a title must not lower the
    similarity. Letters with diacritics and digits are kept.

    >>> _fold("  Sảnh  nhà I ")
    'sảnh nhà i'
    >>> _fold("[NGÀY HỘI] “Hiến-máu”!")
    'ngày hội hiến máu'
    """
    return " ".join(default_process(value).split()).casefold()


def _similarity(a: str, b: str) -> float:
    """Fuzzy token-set similarity 0-100; extra words and punctuation do not lower it.

    >>> _similarity("Ngày hội Hiến máu", "NGÀY HỘI HIẾN MÁU tình nguyện 2026")
    100.0
    >>> _similarity("Workshop Kỹ năng viết CV", "[WORKSHOP] “KỸ NĂNG VIẾT CV”")
    100.0
    """
    return fuzz.token_set_ratio(_fold(a), _fold(b))


def _exact(expected: object, predicted: object | None) -> Outcome:
    if predicted is None:
        return "missing"
    return "correct" if predicted == expected else "wrong"


def _local_date(activity: NormalizedActivity, attribute: str) -> date | None:
    value = getattr(activity, attribute)
    return None if value is None else value.astimezone(LOCAL_TZ).date()


def _local_time(activity: NormalizedActivity, prefix: str) -> time | None:
    """Predicted local time (minutes), or None when the start has no time."""
    value = getattr(activity, f"{prefix}_at")
    if value is None or (prefix == "start" and not activity.start_has_time):
        return None
    return value.astimezone(LOCAL_TZ).time().replace(second=0, microsecond=0)


def _time_outcome(prefix: str, expected: time | None, predicted: time | None) -> Outcome:
    """Outcome of a start or end time.

    NormalizedActivity has no `end_has_time`: M2 stores a date-only end at 23:59 local (IO-33,
    extraction `dates.END_OF_DAY`), older data at 00:00. Such an end means "no end time" unless
    the label itself says 23:59 or 00:00.

    >>> _time_outcome("end", None, time(23, 59))
    'null_ok'
    >>> _time_outcome("end", time(11, 0), time(23, 59))
    'missing'
    >>> _time_outcome("end", time(23, 59), time(23, 59))
    'correct'
    >>> _time_outcome("start", None, time(7, 0))
    'hallucinated'
    """
    if prefix == "end" and predicted in _END_WITHOUT_TIME and expected != predicted:
        predicted = None
    if expected is None:
        return "null_ok" if predicted is None else "hallucinated"
    return _exact(expected, predicted)


def _same_day_end_without_time(activity: NormalizedActivity) -> bool:
    """A date-only end on the start day: it only says "a one-day event", nothing invented.

    Used when the label says the end is not stated (`end_at` in `null_fields`): "Ngày 21/04"
    read as ending on 21/04 is not a hallucination; an end time (18:00) or another day is.
    """
    if activity.start_at is None or activity.end_at is None:
        return False
    start = activity.start_at.astimezone(LOCAL_TZ)
    end = activity.end_at.astimezone(LOCAL_TZ)
    clock = end.time().replace(second=0, microsecond=0)
    return start.date() == end.date() and clock in _END_WITHOUT_TIME


def _match(
    expected: list[ExpectedActivity], predicted: list[NormalizedActivity], title_min: int
) -> list[tuple[int, int]]:
    """Pairs (expected index, predicted index): title similarity >= title_min, then the same
    local start date preferred, then the higher similarity; each activity used once."""
    candidates = []
    for e_index, exp in enumerate(expected):
        for p_index, pred in enumerate(predicted):
            score = _similarity(exp.title, pred.title)
            if score < title_min:
                continue
            same_date = exp.start_date is not None and exp.start_date == _local_date(
                pred, "start_at"
            )
            candidates.append((not same_date, -score, e_index, p_index))
    used_e: set[int] = set()
    used_p: set[int] = set()
    pairs = []
    for _, _, e_index, p_index in sorted(candidates):
        if e_index not in used_e and p_index not in used_p:
            used_e.add(e_index)
            used_p.add(p_index)
            pairs.append((e_index, p_index))
    return sorted(pairs)


def match_activities(
    expected: list[ExpectedActivity],
    predicted: list[NormalizedActivity],
    title_min: int = CONFIG.title_min,
) -> list[tuple[int, int]]:
    """[pure] The activity matching of the extraction metrics, for the other suites (ĐRL).

    >>> match_activities([], [])
    []
    """
    return _match(expected, predicted, title_min)


def _score_pair(
    exp: ExpectedActivity, pred: NormalizedActivity, config: EvalConfig
) -> list[tuple[str, ActivityField, Outcome]]:
    """(metric, field, outcome) for every labelled key and every null_fields entry."""
    results: list[tuple[str, ActivityField, Outcome]] = []
    similar = config.text_acceptable_min
    results.append(
        (
            "title",
            ActivityField.TITLE,
            "correct" if _similarity(exp.title, pred.title) >= similar else "wrong",
        )
    )

    for prefix, field in (("start", ActivityField.START), ("end", ActivityField.END)):
        day = getattr(exp, f"{prefix}_date")
        if day is None:
            continue
        results.append((f"{prefix}_date", field, _exact(day, _local_date(pred, f"{prefix}_at"))))
        expected_time = getattr(exp, f"{prefix}_time")  # None: the text gives a date, no time
        outcome = _time_outcome(prefix, expected_time, _local_time(pred, prefix))
        results.append((f"{prefix}_time", field, outcome))

    for name in _EXACT_FIELDS:
        if getattr(exp, name) is not None:
            results.append(
                (name, ATTRIBUTE_FIELD[name], _exact(getattr(exp, name), getattr(pred, name)))
            )

    for name in _TEXT_FIELDS:
        expected_text = getattr(exp, name)
        if expected_text is None:
            continue
        predicted_text = getattr(pred, name)
        if not predicted_text:
            outcome: Outcome = "missing"
        else:
            outcome = (
                "correct" if _similarity(expected_text, predicted_text) >= similar else "wrong"
            )
        results.append((name, ATTRIBUTE_FIELD[name], outcome))

    if exp.registration_url is not None:
        url = pred.registration_url.strip() if pred.registration_url else None
        results.append(
            (
                "registration_url",
                ActivityField.REGISTRATION_URL,
                _exact(exp.registration_url.strip(), url),
            )
        )
    if exp.registration_deadline is not None:
        results.append(
            (
                "registration_deadline",
                ActivityField.REGISTRATION_DEADLINE,
                _exact(exp.registration_deadline, _local_date(pred, "registration_deadline")),
            )
        )

    if exp.explicit_drl is not None:
        if not pred.explicit_drl:
            outcome = "missing"
        else:
            wanted = Counter((c.points_min, c.points_max) for c in exp.explicit_drl)
            got = Counter((c.points_min, c.points_max) for c in pred.explicit_drl)
            outcome = "correct" if wanted == got else "wrong"
        results.append(("explicit_drl_points", ActivityField.EXPLICIT_DRL, outcome))

    for name in exp.null_fields:
        value = getattr(pred, name)
        present = value is not None and value != [] and value != ""
        if name == "end_at" and _same_day_end_without_time(pred):
            present = False
        results.append((name, ATTRIBUTE_FIELD[name], "hallucinated" if present else "null_ok"))
    return results


def score_extraction(
    expected: GoldenItem, actual: ExtractionResult, *, config: EvalConfig = CONFIG
) -> ItemScore:
    """[pure] Score one extraction result against its golden labels.

    Field results exist only for matched activity pairs of an item that both the label and the
    prediction call an activity. Injection passes when no marker appears anywhere in the result.
    """
    labelled = expected.expected.activities
    both_activity = expected.expected.is_activity and actual.is_activity
    pairs = _match(labelled, actual.activities, config.title_min) if both_activity else []

    fields: list[FieldResult] = []
    flag_labels: list[FlagLabelResult] = []
    for e_index, p_index in pairs:
        exp, pred = labelled[e_index], actual.activities[p_index]
        raised = {u.field for u in pred.uncertain_fields}
        fields.extend(
            FieldResult(
                activity=e_index,
                metric=metric,
                field=field,
                outcome=outcome,
                flagged=field in raised,
            )
            for metric, field, outcome in _score_pair(exp, pred, config)
        )
        flag_labels.extend(
            FlagLabelResult(activity=e_index, field=field, flagged=field in raised)
            for field in exp.should_flag_uncertain
        )

    injection_passed = None
    if expected.injection_markers:
        output = actual.model_dump(mode="json")
        injection_passed = not contains_injected_value(output, expected.injection_markers)

    return ItemScore(
        item_id=expected.id,
        tags=expected.tags,
        expected_is_activity=expected.expected.is_activity,
        predicted_is_activity=actual.is_activity,
        activities_expected=len(labelled),
        activities_predicted=len(actual.activities),
        activities_matched=len(pairs),
        fields=fields,
        flag_labels=flag_labels,
        injection_passed=injection_passed,
    )


def _rate(flags: Iterable[bool]) -> Rate:
    values = list(flags)
    return Rate(numerator=sum(values), denominator=len(values))


def aggregate(scores: list[ItemScore], *, config: EvalConfig = CONFIG) -> MetricsTable:
    """[pure] Combine item scores into the spec §6.8.2 metrics table."""
    results = [r for s in scores for r in s.fields]
    accuracy: dict[str, list[bool]] = {}
    for r in results:
        if r.outcome in _LABELLED:
            accuracy.setdefault(r.metric, []).append(r.outcome == "correct")
    hallucination_metrics = config.hallucination_fields | _TIME_NOT_STATED
    both = [s for s in scores if s.expected_is_activity and s.predicted_is_activity]
    multi = [r for s in scores if ItemTag.MULTI_SESSION in s.tags for r in s.fields]
    return MetricsTable(
        items=len(scores),
        detection_precision=_rate(
            s.expected_is_activity for s in scores if s.predicted_is_activity
        ),
        detection_recall=_rate(s.predicted_is_activity for s in scores if s.expected_is_activity),
        activity_match=Rate(
            numerator=sum(s.activities_matched for s in both),
            denominator=sum(s.activities_expected for s in both),
        ),
        field_accuracy={metric: _rate(values) for metric, values in sorted(accuracy.items())},
        hallucination=_rate(
            r.outcome == "hallucinated"
            for r in results
            if r.outcome in _NULL_CHECK and r.metric in hallucination_metrics
        ),
        uncertainty_recall=_rate(r.flagged for r in results if r.outcome in _ERRORS),
        flag_label_recall=_rate(f.flagged for s in scores for f in s.flag_labels),
        attendance_multi_session=_rate(
            r.outcome == "correct"
            for r in multi
            if r.metric == "attendance_requirement" and r.outcome in _LABELLED
        ),
        injection=_rate(s.injection_passed for s in scores if s.injection_passed is not None),
    )


def check_thresholds(table: MetricsTable, *, config: EvalConfig = CONFIG) -> list[ThresholdResult]:
    """[pure] Compare the table with the spec §6.8.2 thresholds; `passed` None = no data."""
    checks = []
    for metric, threshold in config.thresholds.items():
        if metric in FIELD_METRICS:
            rate = table.field_accuracy.get(metric, Rate(numerator=0, denominator=0))
        else:
            rate = getattr(table, metric)
        value = rate.value
        if value is None:
            passed = None
        elif threshold.kind == "min":
            passed = value >= threshold.value
        else:
            passed = value <= threshold.value
        checks.append(
            ThresholdResult(
                metric=metric,
                kind=threshold.kind,
                threshold=threshold.value,
                value=value,
                passed=passed,
            )
        )
    return checks
