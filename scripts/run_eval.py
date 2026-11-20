"""python scripts/run_eval.py --suite extraction|dedup|drl [--out reports/eval] [--date YYYY-MM-DD]

Owner: M3 | Layer: edge | Status: partial (dedup suite implemented; extraction and drl wait for
the LLM gateway, T1.6, and the regulation loader)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5, §7

Writes reports/eval/<date>_<suite>.md and .json. Exit code: 0 = every spec §6.8.2 threshold
passed, 1 = a threshold failed (the report is still written), 2 = the suite cannot run yet.
"""

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # run from the repo root as `uv run python scripts/run_eval.py`
    sys.path.insert(0, str(REPO_ROOT))

# docs/handoff/Module_IO_Rules.md §10.3: evaluation scripts may call the catalog's pure dedup
# functions (similarity, decide), which live in catalog/dedup.py (§10.6).
from app.modules.catalog.dedup import decide, similarity  # noqa: E402
from app.modules.quality.dedup_eval import (  # noqa: E402
    DedupMetrics,
    PairResult,
    check_dedup_thresholds,
    dates_disjoint,
    pair_features,
    score_dedup,
)
from app.modules.quality.golden import LOCAL_TZ, load_dup_pairs, load_items  # noqa: E402
from app.modules.quality.metrics import ThresholdResult  # noqa: E402

BLOCKED = {
    "extraction": "extract() needs the LLM gateway (app/llm/gateway.py, M1 T1.6), which is a skeleton",
    "drl": "evaluate_with_rules needs the regulation loader (app/modules/drl/regulation_loader.py, M4)",
}


def run_dedup() -> list[PairResult]:
    """Score every golden pair with M6's similarity and decide (no embeddings yet)."""
    items = {item.id: item for item in load_items()}
    results = []
    for pair in load_dup_pairs():
        a, b = pair_features(pair, items)
        sim = similarity(a, b)
        same_url = a.canonical_url is not None and a.canonical_url == b.canonical_url
        disjoint = dates_disjoint(a, b)
        results.append(
            PairResult(
                a=pair.a,
                b=pair.b,
                same=pair.same,
                decision=decide(sim, same_url, disjoint),
                total=round(sim.total, 4),
                same_url=same_url,
                dates_disjoint=disjoint,
            )
        )
    return results


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _status(passed: bool | None) -> str:
    return {True: "PASS", False: "FAIL", None: "NO DATA"}[passed]


def render_dedup_report(
    run_date: date, metrics: DedupMetrics, checks: list[ThresholdResult], results: list[PairResult]
) -> str:
    """Markdown report of the dedup suite."""
    lines = [
        f"# Dedup evaluation — {run_date.isoformat()}",
        "",
        "Suite: dedup (M6 `similarity` + `decide` on the golden pairs in `data/golden/dup_pairs.json`).",
        "Features come from the human labels (correct extraction), so this measures the dedup policy.",
        "",
        "**Limitation:** no embedding is available yet (the LLM gateway, M1 T1.6, is a skeleton), so the",
        "semantic signal (35% of the weight in `data/config/dedup.yaml`) is 0 for every pair. Without it",
        "the total cannot reach the SAME threshold except through the same-URL rule, so recall here is a",
        "lower bound. Re-run when embeddings exist.",
        "",
        "## Thresholds (spec §6.8.2)",
        "",
        "| Metric | Value | Threshold | Result |",
        "|---|---|---|---|",
    ]
    for check in checks:
        sign = "≥" if check.kind == "min" else "≤"
        lines.append(
            f"| {check.metric} | {_fmt(check.value)} | {sign} {check.threshold:g} | {_status(check.passed)} |"
        )
    recall = metrics.true_pair_recall
    lines += [
        "",
        f"Pairs: {metrics.pairs} · true pairs detected: {recall.numerator}/{recall.denominator}"
        f" (SAME {metrics.true_same}) · false SAME: {metrics.false_same}"
        f" · different pairs sent to the user as POSSIBLE: {metrics.false_possible}",
        "",
        "## Pairs",
        "",
        "| Pair | Label | Decision | Total | Same URL | Dates disjoint |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        label = "same" if r.same else "different"
        lines.append(
            f"| {r.a}-{r.b} | {label} | {r.decision.value} | {r.total:.2f} | {r.same_url} | {r.dates_disjoint} |"
        )
    return "\n".join(lines) + "\n"


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run an AI evaluation suite (docs/modules/M03 §5)."
    )
    parser.add_argument("--suite", choices=["extraction", "dedup", "drl"], required=True)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "reports" / "eval")
    # TODO(M3): default to app.core.timeutil.now() once M1 implements it (AGENTS.md §5).
    parser.add_argument("--date", type=_parse_date, default=None, help="report date, YYYY-MM-DD")
    args = parser.parse_args(argv)

    if args.suite in BLOCKED:
        print(f"Suite '{args.suite}' is not available yet: {BLOCKED[args.suite]}.", file=sys.stderr)
        return 2

    run_date = args.date or datetime.now(LOCAL_TZ).date()
    results = run_dedup()
    metrics = score_dedup(results)
    checks = check_dedup_thresholds(metrics)

    args.out.mkdir(parents=True, exist_ok=True)
    stem = args.out / f"{run_date.isoformat()}_dedup"
    report = render_dedup_report(run_date, metrics, checks, results)
    stem.with_suffix(".md").write_text(report, encoding="utf-8")
    payload = {
        "suite": "dedup",
        "date": run_date.isoformat(),
        "embedding": None,
        "metrics": metrics.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "pairs": [r.model_dump(mode="json") for r in results],
    }
    stem.with_suffix(".json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(report)
    return 1 if any(check.passed is False for check in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
