"""ĐRL evaluation helpers (pure): labelled cases, tagger input, category scoring, report.

Owner: M3 | Layer: L1 | Status: implemented (ĐRL suite T3.6)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §2, §7; docs/modules/M05 §9 (≥ 70% of
20 golden items contain the expected category).

This module never calls the ĐRL module (L4): scripts/run_eval.py runs M5's tagger and
`evaluate_with_rules` and passes the resulting features and `AwardOptionDTO` lists in.

The tagger reads an `ActivityDTO`. The suite builds it from the activity that M2's extraction
produced for the item (matched to the label like the extraction metrics do), because the golden
labels do not hold the summary, tags or roles that the tagger and the rules need.
"""

from datetime import UTC, date, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

import yaml

from app.contracts.activity import ActivityDTO, SessionDTO
from app.contracts.common import FrozenModel
from app.contracts.drl import AwardOptionDTO
from app.contracts.enums import ActivityStatus
from app.contracts.extraction import ExtractionResult, NormalizedActivity
from app.modules.quality.golden import EVAL_CONFIG_PATH, GoldenItem
from app.modules.quality.metrics import Rate, Threshold, ThresholdResult, match_activities

DRL_THRESHOLDS: dict[str, Threshold] = {
    name: Threshold.model_validate(value)
    for name, value in yaml.safe_load(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))[
        "drl_thresholds"
    ].items()
}

# Fixed timestamps of the evaluation DTOs (the rules never read them).
_EVAL_TIME = datetime(2026, 1, 1, tzinfo=UTC)


class DrlCase(FrozenModel):
    """One labelled activity of the ĐRL suite."""

    item_id: str
    activity: int  # index of the labelled activity in the item
    title: str
    expected_codes: list[str]


class DrlScore(FrozenModel):
    item_id: str
    activity: int
    expected_codes: list[str]
    predicted_codes: list[str]  # category codes of all options, sorted, without duplicates
    contains_expected: bool  # every expected code is among the predicted ones
    extra_codes: list[str]  # predicted but not expected (shown, not a threshold)
    extracted: bool = True  # False: extraction produced no matching activity (not scored)
    features: list[str] = []  # tagger output
    used_fallback: bool = False  # the tagger did not answer; drl.tagger used its fallback


class DrlMetrics(FrozenModel):
    cases: int
    not_extracted: int  # labelled activities without a matching extracted activity
    category_present: Rate
    no_category: Rate  # options without any category code (unknown or explicit without category)
    with_extra: Rate
    fallback: Rate  # cases where the tagger did not answer


def drl_cases(items: list[GoldenItem]) -> list[DrlCase]:
    """[pure] Every labelled activity that has `expected_category_codes`, in item order.

    An empty list means "not labelled for the ĐRL suite" and is skipped.

    >>> drl_cases([])
    []
    """
    return [
        DrlCase(
            item_id=item.id,
            activity=index,
            title=activity.title,
            expected_codes=list(activity.expected_category_codes),
        )
        for item in items
        for index, activity in enumerate(item.expected.activities)
        if activity.expected_category_codes
    ]


def predicted_activity(
    item: GoldenItem, result: ExtractionResult, activity_index: int
) -> NormalizedActivity | None:
    """[pure] The extracted activity matched to labelled activity `activity_index`, or None.

    None when extraction found no activity or none matches the label (same matching as the
    extraction metrics: title similarity, then the same start date).
    """
    if not result.is_activity:
        return None
    for expected_index, predicted_index in match_activities(
        item.expected.activities, result.activities
    ):
        if expected_index == activity_index:
            return result.activities[predicted_index]
    return None


def _eval_id(*parts: object) -> UUID:
    return uuid5(NAMESPACE_URL, "campusquest-eval:" + ":".join(str(p) for p in parts))


def activity_dto(item_id: str, activity_index: int, activity: NormalizedActivity) -> ActivityDTO:
    """[pure] A published `ActivityDTO` for the tagger and the rules, from an extracted activity.

    Only public announcement fields are copied; ids are stable per item and activity; there is no
    creator, confirmer or user source (the eval never involves a user).
    """
    activity_id = _eval_id(item_id, activity_index)
    return ActivityDTO(
        id=activity_id,
        title=activity.title,
        summary=activity.summary,
        organizer=activity.organizer,
        format=activity.format,
        campus_code=activity.campus_code,
        start_at=activity.start_at,
        start_has_time=activity.start_has_time,
        end_at=activity.end_at,
        registration_deadline=activity.registration_deadline,
        tags=list(activity.tags),
        status=ActivityStatus.PUBLISHED,
        overall_basis=None,
        location_text=activity.location_text,
        online_platform=activity.online_platform,
        sessions=[
            SessionDTO(id=_eval_id(item_id, activity_index, n), **session.model_dump())
            for n, session in enumerate(activity.sessions)
        ],
        attendance_requirement=activity.attendance_requirement,
        registration_url=activity.registration_url,
        eligibility=activity.eligibility,
        roles_offered=list(activity.roles_offered),
        required_evidence=activity.required_evidence,
        explicit_drl=list(activity.explicit_drl),
        confidence_level=activity.confidence_level,
        missing_fields=list(activity.missing_fields),
        warnings=list(activity.warnings),
        uncertain_fields=list(activity.uncertain_fields),
        year_inferred=activity.year_inferred,
        field_evidence=dict(activity.field_evidence),
        field_sources={},
        created_by=None,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        source_urls=[],
        created_at=_EVAL_TIME,
        updated_at=_EVAL_TIME,
    )


def score_drl(
    case: DrlCase,
    options: list[AwardOptionDTO],
    *,
    features: list[str] | None = None,
    used_fallback: bool = False,
) -> DrlScore:
    """[pure] Compare the categories of M5's options with the labelled ones.

    Options without a category code (unknown, or explicit "được cộng ĐRL" with no category)
    count as no category.
    """
    predicted = sorted({o.category_code for o in options if o.category_code is not None})
    expected = set(case.expected_codes)
    return DrlScore(
        item_id=case.item_id,
        activity=case.activity,
        expected_codes=case.expected_codes,
        predicted_codes=predicted,
        contains_expected=expected <= set(predicted),
        extra_codes=[code for code in predicted if code not in expected],
        features=list(features or []),
        used_fallback=used_fallback,
    )


def not_extracted(case: DrlCase) -> DrlScore:
    """[pure] The score of a case whose activity extraction did not produce (not scored)."""
    return DrlScore(
        item_id=case.item_id,
        activity=case.activity,
        expected_codes=case.expected_codes,
        predicted_codes=[],
        contains_expected=False,
        extra_codes=[],
        extracted=False,
    )


def _rate(flags: list[bool]) -> Rate:
    return Rate(numerator=sum(flags), denominator=len(flags))


def aggregate_drl(scores: list[DrlScore]) -> DrlMetrics:
    """[pure] Suite metrics over the extracted cases; rates have no value when there are none."""
    scored = [s for s in scores if s.extracted]
    return DrlMetrics(
        cases=len(scores),
        not_extracted=len(scores) - len(scored),
        category_present=_rate([s.contains_expected for s in scored]),
        no_category=_rate([not s.predicted_codes for s in scored]),
        with_extra=_rate([bool(s.extra_codes) for s in scored]),
        fallback=_rate([s.used_fallback for s in scored]),
    )


def check_drl_thresholds(
    metrics: DrlMetrics, *, thresholds: dict[str, Threshold] = DRL_THRESHOLDS
) -> list[ThresholdResult]:
    """[pure] Compare with the ĐRL threshold (M05 §9); `passed` None = no data."""
    checks = []
    for name, threshold in thresholds.items():
        value = getattr(metrics, name).value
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


def _fmt(rate: Rate) -> str:
    value = "—" if rate.value is None else f"{rate.value:.2f}"
    return f"{value} ({rate.numerator}/{rate.denominator})"


def _predicted_cell(score: DrlScore) -> str:
    if not score.extracted:
        return "not extracted"
    return ", ".join(score.predicted_codes) or "—"


def _contains_cell(score: DrlScore) -> str:
    if not score.extracted:
        return "not scored"
    return "yes" if score.contains_expected else "no"


def render_drl_report(
    *,
    run_date: date,
    features_source: str,
    regulation: str,
    cases: list[DrlCase],
    scores: list[DrlScore],
) -> str:
    """[pure] Markdown report of the ĐRL suite."""
    metrics = aggregate_drl(scores)
    lines = [
        f"# ĐRL evaluation — {run_date.isoformat()}",
        "",
        f"Features `{features_source}` · regulation `{regulation}` · labelled activities "
        f"{len(cases)} (scored {len(cases) - metrics.not_extracted}).",
        "Labels: `expected_category_codes` in `data/golden/items/` (drafts until M5 review).",
        "Input: the activity M2's extraction produced for each item. Options: M5's tagger, then",
        "`evaluate_with_rules` (estimated options only; explicit claims are not included).",
    ]
    if metrics.fallback.numerator:
        lines += [
            "",
            f"**Warning:** the tagger did not answer for {_fmt(metrics.fallback)} cases (LLM "
            "unavailable or invalid output; in `replay` mode, no cached answer). Those cases use "
            "`drl.tagger`'s fallback, which currently returns no features, so they measure the "
            "fallback, not the tagger.",
        ]
    lines += [
        "",
        "## Threshold (docs/modules/M05 §9)",
        "",
        "| Metric | Value | Threshold | Result |",
        "|---|---|---|---|",
    ]
    for check in check_drl_thresholds(metrics):
        sign = "≥" if check.kind == "min" else "≤"
        value = "—" if check.value is None else f"{check.value:.2f}"
        result = {True: "PASS", False: "FAIL", None: "NO DATA"}[check.passed]
        lines.append(f"| {check.metric} | {value} | {sign} {check.threshold:g} | {result} |")
    lines += [
        "",
        "## Other metrics",
        "",
        "| Metric | Value (n/total) |",
        "|---|---|",
        f"| no_category | {_fmt(metrics.no_category)} |",
        f"| with_extra | {_fmt(metrics.with_extra)} |",
        f"| fallback | {_fmt(metrics.fallback)} |",
        f"| not_extracted | {metrics.not_extracted} |",
        "",
        "## Activities",
        "",
        "| Item | Activity | Expected | Predicted | Contains expected | Features |",
        "|---|---|---|---|---|---|",
    ]
    for case, score in zip(cases, scores, strict=True):
        features = ", ".join(score.features) or "—"
        if score.used_fallback:
            features += " (fallback)"
        lines.append(
            f"| {case.item_id} | {case.title} | {', '.join(score.expected_codes)} "
            f"| {_predicted_cell(score)} | {_contains_cell(score)} | {features} |"
        )
    return "\n".join(lines) + "\n"
