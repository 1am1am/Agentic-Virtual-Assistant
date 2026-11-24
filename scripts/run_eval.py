"""python scripts/run_eval.py --suite extraction|dedup|drl [--out reports/eval] [--date YYYY-MM-DD]

Owner: M3 | Layer: edge | Status: partial (dedup and extraction suites; drl waits for the M5 tagger in drl.service)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5, §7; how to run: reports/eval/README.md

Writes reports/eval/<date>_<suite>.md and .json (extraction: <date>_extraction_<prompt>.*).
Exit code: 0 = every spec §6.8.2 threshold passed, 1 = a threshold failed (the report is still
written), 2 = the suite cannot run (the message says why).

Extraction suite: runs M2's extract() on every golden item with LLM_MODE=real|replay|fake.
It needs the database (active regulation, gateway cache and call logs) but never keeps a row of
its own: extract()'s ExtractionRun rows stay in memory (RunCapture) and the session is rolled back.
`--from-json` re-scores a previous JSON report without the LLM or the database.
"""

import argparse
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # run from the repo root as `uv run python scripts/run_eval.py`
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy.orm import Session  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.timeutil import now, to_local  # noqa: E402
from app.db import get_session_factory, ping_db  # noqa: E402

# docs/handoff/Module_IO_Rules.md §10.3: evaluation scripts may call the catalog's pure dedup
# functions (similarity, decide), which live in catalog/dedup.py (§10.6).
from app.modules.catalog.dedup import decide, similarity  # noqa: E402
from app.modules.drl.regulation import get_active_regulation  # noqa: E402
from app.modules.extraction.service import current_prompt_version, extract  # noqa: E402
from app.modules.quality.dedup_eval import (  # noqa: E402
    DedupMetrics,
    PairResult,
    check_dedup_thresholds,
    dates_disjoint,
    pair_features,
    score_dedup,
)
from app.modules.quality.extraction_eval import (  # noqa: E402
    ExtractionRun,
    golden_raw,
    render_extraction_report,
    score_runs,
)
from app.modules.quality.golden import GoldenItem, load_dup_pairs, load_items  # noqa: E402
from app.modules.quality.metrics import ThresholdResult, aggregate, check_thresholds  # noqa: E402

BLOCKED = {
    "drl": (
        "the ĐRL suite needs the M5 tagger: labels (expected_category_codes) and scoring\n"
        "(app/modules/quality/drl_eval.py) are ready, but drl.service exposes only\n"
        "evaluate_with_rules to evaluation scripts (Module_IO_Rules §10.3); tag_activity must\n"
        "be added to drl.service first (change request to M5/M1)"
    ),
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


class RunCapture:
    """Session wrapper for extract(): reads go to the real session, writes stay in memory.

    extract() adds one ExtractionRun (which needs a raw_announcements row) and flushes it; the
    evaluation keeps those rows out of the database and never commits.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        for row in self.added:
            if getattr(row, "id", None) is None:
                row.id = uuid4()

    def commit(self) -> None:
        raise RuntimeError("the evaluation never commits")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def open_session() -> Session | None:
    """A session on DATABASE_URL, or None when the database cannot be reached."""
    return get_session_factory()() if ping_db() else None


@contextmanager
def llm_mode(mode: str) -> Iterator[None]:
    """Run with LLM_MODE=mode; the previous value and settings come back afterwards."""
    previous = os.environ.get("LLM_MODE")
    os.environ["LLM_MODE"] = mode
    get_settings.cache_clear()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("LLM_MODE", None)
        else:
            os.environ["LLM_MODE"] = previous
        get_settings.cache_clear()


def run_extraction(items: list[GoldenItem], session: Session) -> list[ExtractionRun]:
    """Run M2's extract() on every item; one ExtractionRun per item, in order."""
    capture = RunCapture(session)
    return [
        ExtractionRun(item_id=item.id, result=extract(capture, golden_raw(item))) for item in items
    ]  # type: ignore[arg-type]


def _write(stem: Path, report: str, payload: dict[str, Any]) -> None:
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.with_suffix(".md").write_text(report, encoding="utf-8")
    stem.with_suffix(".json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def extraction_suite(args: argparse.Namespace, run_date: date) -> int:
    """Run (or re-score) the extraction suite and write its report."""
    items = load_items()
    if args.from_json:
        data = json.loads(args.from_json.read_text(encoding="utf-8"))
        runs = [ExtractionRun.model_validate(run) for run in data["runs"]]
        prompt, model, regulation = data["prompt_version"], data["model"], data["regulation"]
        mode = f"rescored from {args.from_json.name}"
    else:
        selected = items[: args.limit] if args.limit else items
        with llm_mode(args.llm_mode):
            session = open_session()
            if session is None:
                print(
                    "The extraction suite needs the database (active regulation, LLM cache and "
                    "call logs): start it with `docker compose up -d --wait db`, then "
                    "`uv run alembic upgrade head`.",
                    file=sys.stderr,
                )
                return 2
            try:
                active = get_active_regulation(session)
                runs = run_extraction(selected, session)
            finally:
                session.rollback()
                session.close()
            settings = get_settings()
            model = "fake" if settings.llm_mode == "fake" else settings.gemini_model
        prompt, regulation, mode = (
            current_prompt_version(),
            active.code if active else None,
            args.llm_mode,
        )

    scores = score_runs({item.id: item for item in items}, runs)
    table = aggregate(scores)
    checks = check_thresholds(table)
    report = render_extraction_report(
        run_date=run_date,
        prompt_version=prompt,
        llm_mode=mode,
        model=model,
        regulation=regulation,
        runs=runs,
        scores=scores,
    )
    payload = {
        "suite": "extraction",
        "date": run_date.isoformat(),
        "prompt_version": prompt,
        "llm_mode": mode,
        "model": model,
        "regulation": regulation,
        "table": table.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "runs": [run.model_dump(mode="json") for run in runs],
        "scores": [score.model_dump(mode="json") for score in scores],
    }
    _write(args.out / f"{run_date.isoformat()}_extraction_{prompt.split('/')[-1]}", report, payload)
    print(report)
    return 1 if any(check.passed is False for check in checks) else 0


def dedup_suite(args: argparse.Namespace, run_date: date) -> int:
    """Run the dedup suite and write its report."""
    results = run_dedup()
    metrics = score_dedup(results)
    checks = check_dedup_thresholds(metrics)
    report = render_dedup_report(run_date, metrics, checks, results)
    payload = {
        "suite": "dedup",
        "date": run_date.isoformat(),
        "embedding": None,
        "metrics": metrics.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "pairs": [r.model_dump(mode="json") for r in results],
    }
    _write(args.out / f"{run_date.isoformat()}_dedup", report, payload)
    print(report)
    return 1 if any(check.passed is False for check in checks) else 0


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
    parser.add_argument("--date", type=_parse_date, default=None, help="report date, YYYY-MM-DD")
    parser.add_argument(
        "--llm-mode",
        choices=["real", "replay", "fake"],
        default="replay",
        help="extraction: real calls Gemini (once per prompt version), replay uses the LLM cache",
    )
    parser.add_argument("--limit", type=int, default=None, help="extraction: first N golden items")
    parser.add_argument(
        "--from-json", type=Path, default=None, help="extraction: re-score a previous JSON report"
    )
    args = parser.parse_args(argv)

    if args.suite in BLOCKED:
        print(f"Suite '{args.suite}' is not available yet: {BLOCKED[args.suite]}.", file=sys.stderr)
        return 2
    run_date = args.date or to_local(now()).date()
    if args.suite == "extraction":
        return extraction_suite(args, run_date)
    return dedup_suite(args, run_date)


if __name__ == "__main__":
    sys.exit(main())
