"""ĐRL evaluation helpers (pure): labelled cases, category scoring, thresholds, report.

Owner: M3 | Layer: L1 | Status: partial (ĐRL suite T3.6: scoring ready; running it needs the M5
tagger, see scripts/run_eval.py)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §2, §7; docs/modules/M05 §9 (≥ 70% of
20 golden items contain the expected category).

This module never calls the ĐRL module (L4): the script runs M5 and passes the resulting
`AwardOptionDTO` lists in (docs/handoff/Module_IO_Rules.md §10.3).
"""

from datetime import date

import yaml

from app.contracts.common import FrozenModel
from app.contracts.drl import AwardOptionDTO
from app.modules.quality.golden import EVAL_CONFIG_PATH, GoldenItem
from app.modules.quality.metrics import Rate, Threshold, ThresholdResult

DRL_THRESHOLDS: dict[str, Threshold] = {
    name: Threshold.model_validate(value)
    for name, value in yaml.safe_load(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))[
        "drl_thresholds"
    ].items()
}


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


class DrlMetrics(FrozenModel):
    cases: int
    category_present: Rate
    no_category: Rate  # options without any category code (unknown or explicit without category)
    with_extra: Rate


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


def score_drl(case: DrlCase, options: list[AwardOptionDTO]) -> DrlScore:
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
    )


def _rate(flags: list[bool]) -> Rate:
    return Rate(numerator=sum(flags), denominator=len(flags))


def aggregate_drl(scores: list[DrlScore]) -> DrlMetrics:
    """[pure] Suite metrics; rates have no value when there are no cases."""
    return DrlMetrics(
        cases=len(scores),
        category_present=_rate([s.contains_expected for s in scores]),
        no_category=_rate([not s.predicted_codes for s in scores]),
        with_extra=_rate([bool(s.extra_codes) for s in scores]),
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
        f"{len(cases)}.",
        "Labels: `expected_category_codes` in `data/golden/items/` (drafts until M5 review).",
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
        "",
        "## Activities",
        "",
        "| Item | Activity | Expected | Predicted | Contains expected |",
        "|---|---|---|---|---|",
    ]
    for case, score in zip(cases, scores, strict=True):
        lines.append(
            f"| {case.item_id} | {case.title} | {', '.join(score.expected_codes)} "
            f"| {', '.join(score.predicted_codes) or '—'} "
            f"| {'yes' if score.contains_expected else 'no'} |"
        )
    return "\n".join(lines) + "\n"
