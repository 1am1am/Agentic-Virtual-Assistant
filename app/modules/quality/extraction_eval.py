"""Extraction evaluation helpers (pure): golden item → raw announcement, scoring, report.

Owner: M3 | Layer: L1 | Status: implemented (extraction suite, T3.2)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5, §7

This module never calls the extraction module (L2): scripts/run_eval.py runs M2's `extract()` and
passes the results in (docs/handoff/Module_IO_Rules.md §10.3).
"""

import hashlib
from datetime import date
from uuid import NAMESPACE_URL, uuid5

from app.contracts.common import FrozenModel
from app.contracts.enums import ExtractionStatus, FetchStatus, InputType, RawStatus
from app.contracts.extraction import ExtractionResult
from app.contracts.ingestion import RawAnnouncementDTO
from app.modules.quality.golden import GoldenItem
from app.modules.quality.metrics import (
    ItemScore,
    MetricsTable,
    Rate,
    aggregate,
    check_thresholds,
    score_extraction,
)

_ERROR_OUTCOMES = frozenset({"wrong", "missing", "hallucinated"})


class ExtractionRun(FrozenModel):
    """The extraction result of one golden item (kept in the JSON report for re-scoring)."""

    item_id: str
    result: ExtractionResult
    elapsed_ms: int | None = None


def golden_raw(item: GoldenItem) -> RawAnnouncementDTO:
    """[pure] The raw announcement `extract()` receives for a golden item.

    A pasted-text submission with no submitter (no user data in an evaluation, IO-10); the id is
    stable per item so cache and report lines stay comparable between runs.

    >>> from app.modules.quality.golden import load_items
    >>> golden_raw(load_items()[0]).id == golden_raw(load_items()[0]).id
    True
    """
    return RawAnnouncementDTO(
        id=uuid5(NAMESPACE_URL, f"campusquest-golden:{item.id}"),
        input_type=InputType.TEXT,
        submitted_by=None,
        url=item.source.url,
        raw_text=item.text,
        content_hash=hashlib.sha256(item.text.encode("utf-8")).hexdigest(),
        reference_date=item.reference_date,
        fetch_status=FetchStatus.NOT_APPLICABLE,
        status=RawStatus.PROCESSING,
    )


def score_runs(items: dict[str, GoldenItem], runs: list[ExtractionRun]) -> list[ItemScore]:
    """[pure] One ItemScore per run, in run order."""
    return [score_extraction(items[run.item_id], run.result) for run in runs]


def _fmt(rate: Rate) -> str:
    value = "—" if rate.value is None else f"{rate.value:.2f}"
    return f"{value} ({rate.numerator}/{rate.denominator})"


def _item_errors(score: ItemScore) -> str:
    errors = [f"{r.metric}:{r.outcome}" for r in score.fields if r.outcome in _ERROR_OUTCOMES]
    return ", ".join(errors) if errors else "—"


def render_extraction_report(
    *,
    run_date: date,
    prompt_version: str,
    llm_mode: str,
    model: str,
    regulation: str | None,
    runs: list[ExtractionRun],
    scores: list[ItemScore],
) -> str:
    """[pure] Markdown report of the extraction suite."""
    table: MetricsTable = aggregate(scores)
    no_answer = sum(run.result.status == ExtractionStatus.FAILED for run in runs)
    lines = [
        f"# Extraction evaluation — {run_date.isoformat()}",
        "",
        f"Prompt `{prompt_version}` · LLM mode `{llm_mode}` · model `{model or 'unset'}` · "
        f"active regulation `{regulation or 'none'}` · items {len(runs)}.",
        "Golden labels: `data/golden/items/` (drafts until human review). Rules: "
        "`data/golden/labelling_guide.md` §8.",
        "",
    ]
    if no_answer:
        lines += [
            f"**Warning:** {no_answer} item(s) got no answer (status `failed`: replay cache miss or "
            "provider unavailable). They count as missed detections.",
            "",
        ]
    lines += [
        "## Thresholds (spec §6.8.2)",
        "",
        "| Metric | Value | Threshold | Result |",
        "|---|---|---|---|",
    ]
    for check in check_thresholds(table):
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
        f"| activity_match | {_fmt(table.activity_match)} |",
        f"| flag_label_recall | {_fmt(table.flag_label_recall)} |",
    ]
    lines += [f"| field: {name} | {_fmt(rate)} |" for name, rate in table.field_accuracy.items()]
    lines += [
        "",
        "## Items",
        "",
        "| Item | Expected | Predicted | Status | Matched | Errors | Injection |",
        "|---|---|---|---|---|---|---|",
    ]
    for run, score in zip(runs, scores, strict=True):
        injection = {None: "—", True: "pass", False: "FAIL"}[score.injection_passed]
        lines.append(
            f"| {run.item_id} | {'activity' if score.expected_is_activity else 'not'} "
            f"| {'activity' if score.predicted_is_activity else 'not'} | {run.result.status.value} "
            f"| {score.activities_matched}/{score.activities_expected} | {_item_errors(score)} | {injection} |"
        )
    return "\n".join(lines) + "\n"
