"""python scripts/run_eval.py --suite extraction|dedup|drl [--out reports/eval] [--date YYYY-MM-DD]

Owner: M3 | Layer: edge | Status: implemented (dedup, extraction and drl suites)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §5, §7; how to run: reports/eval/README.md

Writes reports/eval/<date>_<suite>.md and .json (extraction: <date>_extraction_<prompt>.*).
Exit code: 0 = every spec §6.8.2 threshold passed, 1 = a threshold failed (the report is still
written), 2 = the suite cannot run (the message says why).

Extraction suite: runs M2's extract() on every golden item with LLM_MODE=real|replay|fake.
Select v7, Jev or Jev with assisted candidate proposal using --extraction-engine.
The database supplies the active regulation, cache and call logs. --no-database uses an in-memory
gateway without an active regulation. A real Jev evaluation requires --public-inputs (JSON mapping
golden IDs to reviewed, masked public announcement text). Use the same inputs for the v7 baseline.
`--from-json` re-scores a previous JSON report without the LLM or the database.

ĐRL suite: reads the activities of an extraction JSON report (`--from-json`), runs M5's tagger
(LLM_MODE as above) and `evaluate_with_rules` with the active regulation, and checks the labelled
categories (docs/modules/M05 §9). Writes <date>_drl.md and .json.
"""

import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any, TypedDict
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # run from the repo root as `uv run python scripts/run_eval.py`
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy.orm import Session  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.contracts.enums import ExtractionStatus  # noqa: E402
from app.core.errors import LLMUnavailableError  # noqa: E402
from app.core.timeutil import now, to_local  # noqa: E402
from app.db import get_session_factory, ping_db  # noqa: E402
from app.llm import gateway  # noqa: E402
from app.llm.gateway import embed_texts  # noqa: E402  (L0: any module may import it)
from app.llm.logging import CallLogEntry, capture_call_logs  # noqa: E402

# docs/handoff/Module_IO_Rules.md §10.3: evaluation scripts may call the catalog's pure dedup
# functions (similarity, decide), which live in catalog/dedup.py (§10.6).
from app.modules.catalog.dedup import (  # noqa: E402
    _CONFIG,
    _decide_scored_pair,
    _similarity_with_config,
    decide,
    similarity,
)
from app.modules.catalog.upsert import _baseline_dates_disjoint  # noqa: E402
from app.modules.drl.regulation import get_active_regulation  # noqa: E402
from app.modules.drl.service import evaluate_with_rules  # noqa: E402

# M5 approved on 24/11/2026 that this script calls the tagger directly (docs/modules/M05 §9:
# tagger accuracy on golden items with M3). drl/tagger.py is not in drl.service; scripts are edge
# code and are not scanned by tests/contract/test_layering.py.
from app.modules.drl.tagger import current_tagger_prompt_version, tag_activity  # noqa: E402
from app.modules.extraction.service import current_prompt_version, extract  # noqa: E402
from app.modules.quality.dedup_eval import (  # noqa: E402
    DedupMetrics,
    PairResult,
    check_dedup_thresholds,
    dates_disjoint,
    embedding_text,
    pair_features,
    score_dedup,
)
from app.modules.quality.drl_eval import (  # noqa: E402
    DrlScore,
    activity_dto,
    aggregate_drl,
    check_drl_thresholds,
    drl_cases,
    not_extracted,
    predicted_activity,
    render_drl_report,
    score_drl,
)
from app.modules.quality.extraction_eval import (  # noqa: E402
    ExtractionRun,
    golden_raw,
    render_extraction_report,
    score_runs,
)
from app.modules.quality.golden import GoldenItem, load_dup_pairs, load_items  # noqa: E402
from app.modules.quality.metrics import (  # noqa: E402
    ItemScore,
    ThresholdResult,
    aggregate,
    check_thresholds,
)

BLOCKED: dict[str, str] = {}  # suite -> why it cannot run yet


def run_dedup(
    summaries: dict[str, str | None] | None = None,
    embeddings: dict[str, list[float]] | None = None,
    *,
    production_policy: bool = False,
) -> list[PairResult]:
    """Score every golden pair with M6's similarity and decide.

    Without `embeddings` the semantic signal is missing (M6 then never auto-merges by score).
    """
    items = {item.id: item for item in load_items()}
    results = []
    for pair in load_dup_pairs():
        a, b = pair_features(pair, items, summaries=summaries, embeddings=embeddings)
        same_url = a.canonical_url is not None and a.canonical_url == b.canonical_url
        if production_policy:
            disjoint = _baseline_dates_disjoint(a, b)
            result = _decide_scored_pair(
                _similarity_with_config(a, b, _CONFIG),
                same_url=same_url and not disjoint,
                dates_disjoint=disjoint,
                config=_CONFIG,
            )
            sim, decision = result.similarity, result.decision
        else:
            sim = similarity(a, b)
            disjoint = dates_disjoint(a, b)
            decision = decide(sim, same_url, disjoint)
        results.append(
            PairResult(
                a=pair.a,
                b=pair.b,
                same=pair.same,
                decision=decision,
                total=round(sim.total, 4),
                same_url=same_url,
                dates_disjoint=disjoint,
                semantic=round(sim.semantic, 4) if embeddings else None,
            )
        )
    return results


def dedup_inputs(from_json: Path | None) -> dict[str, str | None]:
    """Summary of each paired item from an extraction report (M6 embeds "title — summary").

    The labels have no summary; without a report every item is embedded by its title only.
    """
    if from_json is None:
        return {}
    data = json.loads(from_json.read_text(encoding="utf-8"))
    results = {
        run.item_id: run.result
        for run in (ExtractionRun.model_validate(raw) for raw in data["runs"])
    }
    items = {item.id: item for item in load_items()}
    summaries: dict[str, str | None] = {}
    for pair in load_dup_pairs():
        for item_id in (pair.a, pair.b):
            result = results.get(item_id)
            matched = predicted_activity(items[item_id], result, 0) if result else None
            summaries[item_id] = matched.summary if matched else None
    return summaries


def embed_pair_items(summaries: dict[str, str | None]) -> dict[str, list[float]]:
    """One gateway call (task "similarity") for the text of every paired item."""
    items = {item.id: item for item in load_items()}
    ids = sorted({item_id for pair in load_dup_pairs() for item_id in (pair.a, pair.b)})
    texts = [embedding_text(items[i].expected.activities[0].title, summaries.get(i)) for i in ids]
    return dict(zip(ids, embed_texts(texts, task="similarity"), strict=True))


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _status(passed: bool | None) -> str:
    return {True: "PASS", False: "FAIL", None: "NO DATA"}[passed]


NO_EMBEDDING_NOTE = [
    "**Limitation:** run without embeddings (`--embeddings` not given), so the semantic signal (35%",
    "of the weight in `data/config/dedup.yaml`) is 0 for every pair and M6 never auto-merges by score",
    "alone. Recall here is a lower bound.",
]


def render_dedup_report(
    run_date: date,
    metrics: DedupMetrics,
    checks: list[ThresholdResult],
    results: list[PairResult],
    embedding_source: str | None = None,
) -> str:
    """Markdown report of the dedup suite."""
    lines = [
        f"# Dedup evaluation — {run_date.isoformat()}",
        "",
        "Suite: dedup (M6 `similarity` + `decide` on the golden pairs in `data/golden/dup_pairs.json`).",
        "Features come from the human labels (correct extraction), so this measures the dedup policy.",
        "",
        *([f"Embeddings: {embedding_source}."] if embedding_source else NO_EMBEDDING_NOTE),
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
        "| Pair | Label | Decision | Total | Semantic | Same URL | Dates disjoint |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        label = "same" if r.same else "different"
        lines.append(
            f"| {r.a}-{r.b} | {label} | {r.decision.value} | {r.total:.2f} | {_fmt(r.semantic)} "
            f"| {r.same_url} | {r.dates_disjoint} |"
        )
    return "\n".join(lines) + "\n"


class RunCapture:
    """Session wrapper for extract(): reads go to the real session, writes stay in memory.

    extract() adds one ExtractionRun (which needs a raw_announcements row) and flushes it; the
    evaluation keeps those rows out of the database and never commits.
    """

    def __init__(self, session: Session | None) -> None:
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

    def scalar(self, *args: Any, **kwargs: Any) -> Any:
        """Without a database, extraction has no active regulation."""
        return None if self._session is None else self._session.scalar(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def open_session() -> Session | None:
    """A session on DATABASE_URL, or None when the database cannot be reached."""
    return get_session_factory()() if ping_db() else None


@contextmanager
def llm_mode(mode: str, extraction_engine: str | None = None) -> Iterator[None]:
    """Scope the evaluation's LLM mode and optional extraction backend to this run."""
    overrides = {"LLM_MODE": mode}
    if extraction_engine is not None:
        overrides.update(
            EXTRACTION_PROVIDER="gemini" if extraction_engine == "v7" else "jev",
            JEV_GEMINI_ASSIST=str(extraction_engine == "jev-assist").lower(),
        )
    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    get_settings.cache_clear()
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()


@contextmanager
def extraction_session(
    no_database: bool,
) -> Iterator[tuple[Session | None, gateway.MemoryStores | None]]:
    """Opt-in isolated cache/logs, or the regular read-only evaluation session."""
    if no_database:
        previous = gateway.get_gateway()
        memory = gateway.install_memory_stores()
        try:
            yield None, memory
        finally:
            gateway.set_gateway(previous)
        return
    session = open_session()
    try:
        yield session, None
    finally:
        if session is not None:
            session.rollback()
            session.close()


def run_extraction(items: list[GoldenItem], session: Session | None) -> list[ExtractionRun]:
    """Run M2's extract() on every item; one ExtractionRun per item, in order."""
    capture = RunCapture(session)
    runs = []
    for item in items:
        raw = golden_raw(item)
        started = perf_counter()
        result = extract(capture, raw)  # type: ignore[arg-type]
        runs.append(
            ExtractionRun(
                item_id=item.id, result=result, elapsed_ms=round((perf_counter() - started) * 1000)
            )
        )
    return runs


def _public_items(
    items: list[GoldenItem], selected: list[GoldenItem], path: Path
) -> list[GoldenItem]:
    """Use reviewed public text for inference, keeping gold labels in the scorer."""
    inputs = json.loads(path.read_text(encoding="utf-8"))
    known = {item.id for item in items}
    if not isinstance(inputs, dict) or any(
        key not in known or not isinstance(text, str) or not text.strip()
        for key, text in inputs.items()
    ):
        raise ValueError("--public-inputs must map known golden item IDs to nonempty text")
    missing = [item.id for item in selected if item.id not in inputs]
    if missing:
        raise ValueError(f"--public-inputs has no reviewed text for: {', '.join(missing)}")
    return [item.model_copy(update={"text": inputs[item.id]}) for item in selected]


class GatewayUsage(TypedDict):
    calls: int
    cache_hits: int
    input_tokens: int
    output_tokens: int
    status_counts: dict[str, int]
    error_types: dict[str, int]
    error_codes: dict[str, int]


_ERROR_DESCRIPTION = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?: \((-?\d+)\))?")


def _gateway_usage(logs: list[CallLogEntry]) -> dict[str, GatewayUsage]:
    """Summarize gateway operations by model without logging payloads."""
    by_model: dict[str, GatewayUsage] = {}
    for entry in logs:
        model = by_model.setdefault(
            entry.model_id,
            {
                "calls": 0,
                "cache_hits": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "status_counts": {},
                "error_types": {},
                "error_codes": {},
            },
        )
        model["calls"] += 1
        model["cache_hits"] += int(entry.cache_hit)
        if not entry.cache_hit:
            model["input_tokens"] += entry.input_tokens or 0
            model["output_tokens"] += entry.output_tokens or 0

        statuses = model["status_counts"]
        status = entry.status.value
        statuses[status] = statuses.get(status, 0) + 1
        if entry.error:
            description = _ERROR_DESCRIPTION.fullmatch(entry.error)
            kind = description[1] if description else "unclassified"
            kinds = model["error_types"]
            kinds[kind] = kinds.get(kind, 0) + 1
            if description and (code := description[2]):
                codes = model["error_codes"]
                codes[code] = codes.get(code, 0) + 1
    return by_model


def _format_gateway_counts(counts: dict[str, int] | None) -> str:
    return ", ".join(f"{key}: {value}" for key, value in sorted((counts or {}).items())) or "—"


def _extraction_stats(runs: list[ExtractionRun], scores: list[ItemScore]) -> dict[str, Any]:
    timings = sorted(run.elapsed_ms for run in runs if run.elapsed_ms is not None)
    detections = {
        run.item_id
        for run in runs
        if run.result.status == ExtractionStatus.OK and run.result.activities
    }
    labelled = {score.item_id for score in scores if score.expected_is_activity}
    return {
        "materialized_true_positives": len(detections & labelled),
        "materialized_predicted": len(detections),
        "materialized_expected": len(labelled),
        "status_counts": dict(Counter(run.result.status.value for run in runs)),
        "missed_activities": sum(s.activities_expected - s.activities_matched for s in scores),
        "extra_activities": sum(s.activities_predicted - s.activities_matched for s in scores),
        "p90_ms": timings[math.ceil(0.9 * len(timings)) - 1] if timings else None,
        "timed_items": len(timings),
    }


def _write(stem: Path, report: str, payload: dict[str, Any]) -> None:
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.with_suffix(".md").write_text(report, encoding="utf-8")
    stem.with_suffix(".json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def extraction_suite(args: argparse.Namespace, run_date: date) -> int:
    """Run (or re-score) the extraction suite and write its report."""
    items = load_items()
    engine = None
    usage = None
    if args.from_json:
        data = json.loads(args.from_json.read_text(encoding="utf-8"))
        runs = [ExtractionRun.model_validate(run) for run in data["runs"]]
        prompt, model, regulation = data["prompt_version"], data["model"], data["regulation"]
        engine, usage = data.get("engine"), data.get("gateway_usage")
        mode = f"rescored from {args.from_json.name}"
    else:
        requested = set(args.item)
        unknown = requested - {item.id for item in items}
        if unknown:
            print(f"Unknown golden item IDs: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        selected = [item for item in items if not requested or item.id in requested]
        selected = selected[: args.limit] if args.limit else selected
        if args.public_inputs:
            try:
                selected = _public_items(items, selected, args.public_inputs)
            except (OSError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 2

        with llm_mode(args.llm_mode, args.extraction_engine):
            settings = get_settings()
            engine = "v7"
            model = settings.gemini_model
            if settings.extraction_provider == "jev":
                engine = "jev-assist" if settings.jev_gemini_assist else "jev"
                model = settings.typesafe_model
                if args.llm_mode == "real" and args.public_inputs is None:
                    print(
                        "Real Jev runs require reviewed text via --public-inputs.", file=sys.stderr
                    )
                    return 2
            if args.llm_mode == "fake":
                model = "fake"
            with extraction_session(args.no_database) as (session, memory):
                if session is None and memory is None:
                    print(
                        "The extraction suite needs the database for active regulation, LLM cache "
                        "and call logs. Start it with `docker compose up -d --wait db` and "
                        "`uv run alembic upgrade head`, or pass --no-database explicitly.",
                        file=sys.stderr,
                    )
                    return 2
                active = get_active_regulation(session) if session is not None else None
                with capture_call_logs() as calls:
                    runs = run_extraction(selected, session)
                usage = _gateway_usage(calls)
            prompt, regulation, mode = (
                current_prompt_version(),
                active.code if active else None,
                args.llm_mode,
            )

    scores = score_runs({item.id: item for item in items}, runs)
    table = aggregate(scores)
    checks = check_thresholds(table)
    stats = _extraction_stats(runs, scores)
    report = render_extraction_report(
        run_date=run_date,
        prompt_version=prompt,
        llm_mode=mode,
        model=model,
        regulation=regulation,
        runs=runs,
        scores=scores,
    )
    report += (
        "\n## Run coverage\n\n"
        f"- Engine: {engine or 'unspecified'}\n"
        f"- Status counts: {json.dumps(stats['status_counts'], sort_keys=True)}\n"
        f"- Missed activities: {stats['missed_activities']} · Extra activities: {stats['extra_activities']}\n"
    )
    report += (
        f"- Detections with records (precision): "
        f"{stats['materialized_true_positives']}/{stats['materialized_predicted']}\n"
        f"- Labelled activity announcements with records (recall): "
        f"{stats['materialized_true_positives']}/{stats['materialized_expected']}\n"
    )
    if stats["p90_ms"] is not None:
        report += f"- Extraction p90: {stats['p90_ms']} ms ({stats['timed_items']} timed items)\n"
    if usage is not None:
        report += (
            "\n| Model | Gateway calls | Cache hits | Input tokens | Output tokens "
            "| Statuses | Error types | Error codes |\n"
            "|---|---|---|---|---|---|---|---|\n"
        )
        for model_id, counters in sorted(usage.items()):
            report += (
                f"| {model_id} | {counters['calls']} | {counters['cache_hits']} "
                f"| {counters['input_tokens']} | {counters['output_tokens']} "
                f"| {_format_gateway_counts(counters.get('status_counts'))} "
                f"| {_format_gateway_counts(counters.get('error_types'))} "
                f"| {_format_gateway_counts(counters.get('error_codes'))} |\n"
            )
    payload = {
        "suite": "extraction",
        "date": run_date.isoformat(),
        "prompt_version": prompt,
        "llm_mode": mode,
        "model": model,
        "engine": engine,
        "regulation": regulation,
        "run_stats": stats,
        "gateway_usage": usage,
        "table": table.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "runs": [run.model_dump(mode="json") for run in runs],
        "scores": [score.model_dump(mode="json") for score in scores],
    }
    _write(args.out / f"{run_date.isoformat()}_extraction_{prompt.split('/')[-1]}", report, payload)
    print(report)
    return 1 if any(check.passed is False for check in checks) else 0


def dedup_suite(args: argparse.Namespace, run_date: date) -> int:
    """Run the dedup suite and write its report.

    `--embeddings` embeds every paired item through the gateway (`--llm-mode`; real and replay
    need the database for the cache and call logs); `--from-json` adds the extracted summaries.
    """
    embeddings: dict[str, list[float]] | None = None
    source = None
    if args.embeddings:
        summaries = dedup_inputs(args.from_json)
        with llm_mode(args.llm_mode):
            if args.llm_mode != "fake":
                session = open_session()
                if session is None:
                    print(
                        "Embeddings need the database (LLM cache and call logs): start it with "
                        "`docker compose up -d --wait db`, then `uv run alembic upgrade head`.",
                        file=sys.stderr,
                    )
                    return 2
                session.close()
            try:
                embeddings = embed_pair_items(summaries)
            except LLMUnavailableError:
                print(
                    "The embedding model did not answer (in replay mode: no cached vector). "
                    "Run once with --llm-mode real.",
                    file=sys.stderr,
                )
                return 2
            settings = get_settings()
            model = "fake" if settings.llm_mode == "fake" else settings.gemini_embed_model
        text = "title — summary" if args.from_json else "title only"
        source = f"`{model}` ({args.llm_mode}), text {text}" + (
            f" from `{args.from_json.name}`" if args.from_json else ""
        )
        results = run_dedup(summaries, embeddings, production_policy=args.production_dedup_policy)
    else:
        results = run_dedup(production_policy=args.production_dedup_policy)
    metrics = score_dedup(results)
    checks = check_dedup_thresholds(metrics)
    report = render_dedup_report(run_date, metrics, checks, results, source)
    if args.production_dedup_policy:
        report += (
            "\nUses the production scoring policy. Each pair represents a single incoming "
            "activity and one visible candidate for the source URL.\n"
        )
    payload = {
        "suite": "dedup",
        "date": run_date.isoformat(),
        "embedding": source,
        "policy": "production" if args.production_dedup_policy else "baseline",
        "metrics": metrics.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "pairs": [r.model_dump(mode="json") for r in results],
    }
    _write(args.out / f"{run_date.isoformat()}_dedup", report, payload)
    print(report)
    return 1 if any(check.passed is False for check in checks) else 0


def drl_suite(args: argparse.Namespace, run_date: date) -> int:
    """Run M5's tagger and rules on the labelled activities and write the ĐRL report.

    Input: a previous extraction JSON (`--from-json`), so the tagger reads the activity that M2
    produced. The tagger calls the LLM (`--llm-mode`); the rules read the active regulation.
    """
    if args.from_json is None:
        print(
            "The ĐRL suite reads M2's extracted activities: pass an extraction report with "
            "--from-json (for example reports/eval/2026-11-23_extraction_v1.json).",
            file=sys.stderr,
        )
        return 2
    data = json.loads(args.from_json.read_text(encoding="utf-8"))
    results = {
        run.item_id: run.result
        for run in (ExtractionRun.model_validate(raw) for raw in data["runs"])
    }
    items = {item.id: item for item in load_items()}
    cases = drl_cases(list(items.values()))
    if args.limit:
        cases = cases[: args.limit]

    with llm_mode(args.llm_mode):
        session = open_session()
        if session is None:
            print(
                "The ĐRL suite needs the database (active regulation, LLM cache and call logs): "
                "start it with `docker compose up -d --wait db`, then `uv run alembic upgrade head`.",
                file=sys.stderr,
            )
            return 2
        try:
            regulation = get_active_regulation(session)
        finally:
            session.rollback()
            session.close()
        if regulation is None:
            print(
                "No active regulation: load one with scripts/load_regulation.py --activate.",
                file=sys.stderr,
            )
            return 2
        scores: list[DrlScore] = []
        timings: list[int] = []
        with capture_call_logs() as logs:
            for case in cases:
                result = results.get(case.item_id)
                predicted = (
                    predicted_activity(items[case.item_id], result, case.activity)
                    if result
                    else None
                )
                if predicted is None:
                    scores.append(not_extracted(case))
                    continue
                activity = activity_dto(case.item_id, case.activity, predicted)
                started = perf_counter()
                features, organizer_level, used_fallback = tag_activity(activity, regulation)
                options = evaluate_with_rules(activity, features, organizer_level, regulation)
                timings.append(round((perf_counter() - started) * 1000))
                scores.append(
                    score_drl(case, options, features=features, used_fallback=used_fallback)
                )
        settings = get_settings()
        model = (
            settings.typesafe_model
            if settings.drl_tagger_provider == "jev"
            else settings.gemini_model
        )
        if settings.llm_mode == "fake":
            model = "fake"
        tagger_prompt = current_tagger_prompt_version()

    regulation_name = regulation.code + (" (TEST fixture)" if regulation.is_test_fixture else "")
    source = (
        f"{tagger_prompt} · LLM mode {args.llm_mode} · model {model} · "
        f"extraction {args.from_json.name}"
    )
    metrics = aggregate_drl(scores)
    checks = check_drl_thresholds(metrics)
    report = render_drl_report(
        run_date=run_date,
        features_source=source,
        regulation=regulation_name,
        cases=cases,
        scores=scores,
    )
    timings.sort()
    p90_ms = timings[math.ceil(0.9 * len(timings)) - 1] if timings else None
    if p90_ms is not None:
        report += f"\nĐRL evaluation p90: {p90_ms} ms across {len(timings)} activities.\n"
    payload = {
        "suite": "drl",
        "date": run_date.isoformat(),
        "tagger_prompt": tagger_prompt,
        "tagger_provider": settings.drl_tagger_provider,
        "llm_mode": args.llm_mode,
        "model": model,
        "regulation": regulation.code,
        "extraction": args.from_json.name,
        "p90_ms": p90_ms,
        "gateway_usage": _gateway_usage(logs),
        "metrics": metrics.model_dump(mode="json"),
        "thresholds": [c.model_dump(mode="json") for c in checks],
        "scores": [s.model_dump(mode="json") for s in scores],
    }
    _write(args.out / f"{run_date.isoformat()}_drl", report, payload)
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
        help="real sends requests through the gateway, replay reads persisted cache entries",
    )
    parser.add_argument(
        "--embeddings",
        action="store_true",
        help="dedup: embed the paired items through the LLM gateway (semantic signal)",
    )
    parser.add_argument(
        "--production-dedup-policy",
        action="store_true",
        help="dedup: use the live missing-embedding fallback and date guards",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="extraction: first N items; drl: first N cases"
    )
    parser.add_argument(
        "--from-json",
        type=Path,
        default=None,
        help="extraction: re-score a previous JSON report; drl, dedup: the extraction report to read",
    )
    parser.add_argument(
        "--extraction-engine",
        choices=["v7", "jev", "jev-assist"],
        help="override the configured extraction backend for one evaluation",
    )
    parser.add_argument("--item", action="append", default=[], help="golden ID to run (repeatable)")
    parser.add_argument(
        "--public-inputs", type=Path, help="JSON mapping of golden IDs to reviewed public text"
    )
    parser.add_argument(
        "--no-database",
        action="store_true",
        help="extraction only: isolate the gateway cache and logs in memory, without a regulation",
    )
    args = parser.parse_args(argv)
    if args.production_dedup_policy and args.suite != "dedup":
        parser.error("--production-dedup-policy requires --suite dedup")
    extraction_options = (
        args.extraction_engine or args.item or args.public_inputs or args.no_database
    )
    if extraction_options and (args.suite != "extraction" or args.from_json):
        parser.error(
            "--extraction-engine, --item, --public-inputs and --no-database require a new extraction run"
        )
    if args.no_database and args.llm_mode == "replay":
        parser.error(
            "--no-database requires real or fake mode because replay needs a persisted cache"
        )

    if args.suite in BLOCKED:
        print(f"Suite '{args.suite}' is not available yet: {BLOCKED[args.suite]}.", file=sys.stderr)
        return 2
    run_date = args.date or to_local(now()).date()
    if args.suite == "extraction":
        return extraction_suite(args, run_date)
    if args.suite == "drl":
        return drl_suite(args, run_date)
    return dedup_suite(args, run_date)


if __name__ == "__main__":
    sys.exit(main())
