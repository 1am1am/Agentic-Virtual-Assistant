"""Bounded reproducible synthetic dedup weight sweep harness (M6-010).

Offline test harness for fit/holdout parameter evaluation and 6-signal projection
limitation demonstration on synthetic activity pair fixtures.

Architecture & Scope Rules:
- Offline test harness only; does NOT modify app/config/public policy/M3/eval scripts/YAML.
- Operates on synthetic 2D toy vector fixtures; data/golden/dup_pairs.json remains empty.
- No production quality calibration or weight promotion claimed.
- No live database, PostgreSQL, pgvector p95, or network calls.
- Pure and deterministic execution using seed=20261117.
- CLI main guarded by `if __name__ == '__main__':`; imports have zero write/run side effects.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

from app.contracts.activity import DedupFeatures
from app.contracts.enums import DuplicateDecision
from app.modules.catalog.config import (
    DedupConfig,
    DedupThresholds,
    DedupWeights,
    load_dedup_config,
)
from app.modules.catalog.dedup import (
    _decide_with_policy,
    _decide_with_thresholds,
    _DedupPolicyContext,
    _similarity_with_config,
)

SWEEP_FIXED_SEED = 20261117
EXPECTED_FIXTURE_SHA256 = "264e3072c3cbeadae9531178ff886159b90d0cc00f98ac9cd3fc933995b25d30"

SEMANTIC_GRID_VALUES = (0.2, 0.35, 0.5)
FUZZY_TITLE_GRID_VALUES = (0.1, 0.2, 0.3)
DATE_GRID_VALUES = (0.1, 0.2, 0.3)
SAME_THRESHOLD_VALUES = (0.8, 0.85, 0.9, 0.95)
POSSIBLE_THRESHOLD_VALUES = (0.5, 0.6, 0.65, 0.7)


class SweepValidationError(ValueError):
    """Raised when synthetic pair inputs or contexts violate sweep schema constraints."""


@dataclass(frozen=True)
class SweepPair:
    """Validated pair of activity candidates with context and expected decision."""

    id: str
    family: str
    split: str
    case: str
    left: DedupFeatures
    right: DedupFeatures
    expected: DuplicateDecision
    context: _DedupPolicyContext
    left_raw: dict[str, Any]
    right_raw: dict[str, Any]


@dataclass(frozen=True)
class SweepDataset:
    """Full loaded synthetic sweep dataset partitioned by split."""

    schema: str
    synthetic: bool
    embedding_source: str
    purpose: str
    split_policy: str
    diagnostic_note: str
    pairs: list[SweepPair]
    fit_pairs: list[SweepPair]
    holdout_pairs: list[SweepPair]
    diagnostic_pairs: list[SweepPair]
    input_sha256: str


@dataclass(frozen=True)
class ConfigMetrics:
    """Comprehensive performance metrics for a DedupConfig on a specific split."""

    config_id: str
    config_hash: str
    config: DedupConfig
    split: str
    n: int
    confusion: dict[str, int]
    false_same: int
    missed_duplicates: int
    duplicate_detection_recall: float | None
    same_recall: float | None
    question_rate: float
    auto_merge_coverage: float
    is_eligible: bool


def compute_config_hash(cfg: DedupConfig) -> str:
    """Hash exact serialized values; never round distinct experiment parameters together."""
    raw = json.dumps(asdict(cfg), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _validate_output_targets(input_path: Path, targets: tuple[Path, ...]) -> None:
    """Reject input aliases and output symlinks before running or writing artifacts."""
    for target in targets:
        if target.resolve() == input_path.resolve() or (
            target.exists() and target.samefile(input_path)
        ):
            raise SweepValidationError("Output must not overwrite the input dataset")
        if target.is_symlink():
            raise SweepValidationError("Output artifacts must not be symbolic links")
        if target.exists() and not target.is_file():
            raise SweepValidationError("Output artifacts must be regular files")


@contextmanager
def _atomic_text_output(path: Path) -> Iterator[TextIO]:
    """Replace an artifact after a complete write without truncating other hardlinks."""
    name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=".m6-sweep-",
            delete=False,
        ) as stream:
            name = stream.name
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def load_synthetic_pairs(input_path: Path | str) -> SweepDataset:
    """Load and strictly validate the synthetic dedup pairs fixture file.

    Guards and Invariants Enforced:
    - Input file exists and valid JSON.
    - Matches expected synthetic marker.
    - Unique pair IDs across the dataset.
    - Valid split values ('fit', 'holdout', 'diagnostic').
    - Family cross-split leakage prohibited (each family belongs to exactly one split).
    - Expected decision must match DuplicateDecision members.
    - `left` and `right` validate as actual DedupFeatures.
    - `context` validates as actual _DedupPolicyContext (rejecting bool counts etc.).
    - Exact pair and family counts:
      - fit: 96 pairs across 12 families
      - holdout: 32 pairs across 4 families
      - diagnostic: 2 pairs across 2 families
      - total: 130 pairs
    """
    path = Path(input_path)
    if not path.is_file():
        raise FileNotFoundError(f"Synthetic pairs fixture not found: {path}")

    raw_bytes = path.read_bytes()
    input_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise SweepValidationError(f"Invalid JSON in fixture: {exc}") from exc

    if not isinstance(data, dict):
        raise SweepValidationError(f"Fixture root must be a dict, got {type(data).__name__}")
    if not data.get("synthetic"):
        raise SweepValidationError("Fixture must have 'synthetic': true")

    raw_pairs = data.get("pairs")
    if not isinstance(raw_pairs, list):
        raise SweepValidationError(
            f"Fixture 'pairs' must be a list, got {type(raw_pairs).__name__}"
        )

    seen_ids: set[str] = set()
    family_to_split: dict[str, str] = {}
    parsed_pairs: list[SweepPair] = []

    for idx, p in enumerate(raw_pairs):
        if not isinstance(p, dict):
            raise SweepValidationError(f"Pair at index {idx} is not a dict")

        pair_id = p.get("id")
        if not isinstance(pair_id, str) or not pair_id.strip():
            raise SweepValidationError(f"Pair at index {idx} has missing or blank 'id'")
        if pair_id in seen_ids:
            raise SweepValidationError(f"Duplicate pair ID detected: {pair_id}")
        seen_ids.add(pair_id)

        family = p.get("family")
        if not isinstance(family, str) or not family.strip():
            raise SweepValidationError(f"Pair '{pair_id}' has missing or blank 'family'")

        split = p.get("split")
        if split not in ("fit", "holdout", "diagnostic"):
            raise SweepValidationError(f"Pair '{pair_id}' has invalid split: {split}")

        # Enforce cross-split isolation: family cannot appear in multiple splits
        if family in family_to_split and family_to_split[family] != split:
            raise SweepValidationError(
                f"Cross-split leakage detected: family '{family}' in split '{split}' "
                f"was already declared in split '{family_to_split[family]}'"
            )
        family_to_split[family] = split

        case = str(p.get("case", ""))

        raw_expected = p.get("expected")
        try:
            expected = DuplicateDecision(str(raw_expected))
        except ValueError as exc:
            raise SweepValidationError(
                f"Pair '{pair_id}' has invalid expected label '{raw_expected}'"
            ) from exc

        # Feature validation through actual contract DTO
        left_raw = p.get("left")
        right_raw = p.get("right")
        if not isinstance(left_raw, dict) or not isinstance(right_raw, dict):
            raise SweepValidationError(f"Pair '{pair_id}' left and right must be dictionaries")

        try:
            left = DedupFeatures.model_validate(left_raw)
            right = DedupFeatures.model_validate(right_raw)
        except Exception as exc:
            raise SweepValidationError(
                f"Pair '{pair_id}' failed DedupFeatures validation: {exc}"
            ) from exc

        # Context validation through actual policy context
        context_raw = p.get("context")
        if not isinstance(context_raw, dict):
            raise SweepValidationError(f"Pair '{pair_id}' context must be a dictionary")

        try:
            context = _DedupPolicyContext(
                batch_activity_count=context_raw.get("batch_activity_count"),
                url_candidate_count=context_raw.get("url_candidate_count"),
                dates_compatible=context_raw.get("dates_compatible"),
                dates_disjoint=context_raw.get("dates_disjoint"),
            )
        except Exception as exc:
            raise SweepValidationError(
                f"Pair '{pair_id}' failed _DedupPolicyContext validation: {exc}"
            ) from exc

        parsed_pairs.append(
            SweepPair(
                id=pair_id,
                family=family,
                split=split,
                case=case,
                left=left,
                right=right,
                expected=expected,
                context=context,
                left_raw=left_raw,
                right_raw=right_raw,
            )
        )

    fit_pairs = [p for p in parsed_pairs if p.split == "fit"]
    holdout_pairs = [p for p in parsed_pairs if p.split == "holdout"]
    diagnostic_pairs = [p for p in parsed_pairs if p.split == "diagnostic"]

    # Invariant assertions on partitioning
    if len(parsed_pairs) != 130:
        raise SweepValidationError(f"Expected 130 pairs, found {len(parsed_pairs)}")
    if len(fit_pairs) != 96:
        raise SweepValidationError(f"Expected 96 fit pairs, found {len(fit_pairs)}")
    if len(holdout_pairs) != 32:
        raise SweepValidationError(f"Expected 32 holdout pairs, found {len(holdout_pairs)}")
    if len(diagnostic_pairs) != 2:
        raise SweepValidationError(f"Expected 2 diagnostic pairs, found {len(diagnostic_pairs)}")

    fit_families = {p.family for p in fit_pairs}
    holdout_families = {p.family for p in holdout_pairs}
    diag_families = {p.family for p in diagnostic_pairs}

    if len(fit_families) != 12:
        raise SweepValidationError(f"Expected 12 fit families, found {len(fit_families)}")
    if len(holdout_families) != 4:
        raise SweepValidationError(f"Expected 4 holdout families, found {len(holdout_families)}")
    if len(diag_families) != 2:
        raise SweepValidationError(f"Expected 2 diagnostic families, found {len(diag_families)}")

    return SweepDataset(
        schema=str(data.get("schema", "m6-synthetic-pairs")),
        synthetic=bool(data.get("synthetic", True)),
        embedding_source=str(data.get("embedding_source", "")),
        purpose=str(data.get("purpose", "")),
        split_policy=str(data.get("split_policy", "")),
        diagnostic_note=str(data.get("diagnostic_note", "")),
        pairs=parsed_pairs,
        fit_pairs=fit_pairs,
        holdout_pairs=holdout_pairs,
        diagnostic_pairs=diagnostic_pairs,
        input_sha256=input_sha256,
    )


def generate_sweep_grid(
    baseline_cfg: DedupConfig,
) -> list[tuple[str, str, DedupConfig]]:
    """Generate the bounded, deterministic configuration grid including baseline.

    Grid Bounds:
    - semantic in [0.2, 0.35, 0.5] (3)
    - fuzzy_title in [0.1, 0.2, 0.3] (3)
    - date in [0.1, 0.2, 0.3] (3)
    - organizer, location, url held constant from baseline config
    - same threshold in [0.8, 0.85, 0.9, 0.95] (4)
    - possible threshold in [0.5, 0.6, 0.65, 0.7] (4)
    - Constraint: same > possible (16 valid threshold pairs)
    - Total: 27 weight * 16 threshold = 432 grid configs.
    - Baseline config is included and deduplicated.
    - Total unique configs <= 600.
    """
    grid: list[tuple[str, str, DedupConfig]] = []
    seen_hashes: set[str] = set()

    # 1. Baseline configuration always first
    base_hash = compute_config_hash(baseline_cfg)
    seen_hashes.add(base_hash)
    base_id = (
        f"cfg_baseline_sem{baseline_cfg.weights.semantic:.2f}_"
        f"title{baseline_cfg.weights.fuzzy_title:.2f}_"
        f"date{baseline_cfg.weights.date:.2f}_"
        f"same{baseline_cfg.thresholds.same:.2f}_"
        f"poss{baseline_cfg.thresholds.possible:.2f}"
    )
    grid.append((base_id, base_hash, baseline_cfg))

    # 2. Grid combinations
    for sem in SEMANTIC_GRID_VALUES:
        for title in FUZZY_TITLE_GRID_VALUES:
            for dt in DATE_GRID_VALUES:
                weights = DedupWeights(
                    semantic=sem,
                    fuzzy_title=title,
                    date=dt,
                    organizer=baseline_cfg.weights.organizer,
                    location=baseline_cfg.weights.location,
                    url=baseline_cfg.weights.url,
                )
                for s in SAME_THRESHOLD_VALUES:
                    for p in POSSIBLE_THRESHOLD_VALUES:
                        if s <= p:
                            continue
                        thresholds = DedupThresholds(same=s, possible=p)
                        cfg = DedupConfig(
                            weights=weights,
                            thresholds=thresholds,
                            blocking=baseline_cfg.blocking,
                        )
                        h = compute_config_hash(cfg)
                        if h not in seen_hashes:
                            seen_hashes.add(h)
                            cid = (
                                f"cfg_sem{sem:.2f}_title{title:.2f}_date{dt:.2f}_"
                                f"same{s:.2f}_poss{p:.2f}"
                            )
                            grid.append((cid, h, cfg))

    if len(grid) > 600:
        raise ValueError(f"Grid size {len(grid)} exceeds maximum allowable limit of 600")

    return grid


def evaluate_policy_on_pairs(
    cfg: DedupConfig,
    pairs: list[SweepPair],
    split_name: str,
    *,
    config_id: str = "",
    config_hash: str = "",
) -> ConfigMetrics:
    """Evaluate private B01/B02 dedup policy for a given DedupConfig across pairs.

    Metrics Computation:
    - confusion matrix across actual DuplicateDecision values
    - false_same = count expected != SAME and predicted == SAME
    - missed_duplicates = count expected == SAME and predicted == DIFFERENT
    - duplicate_detection_recall = count expected == SAME and predicted in (SAME, POSSIBLE) / (all expected SAME)
    - same_recall = count expected == SAME and predicted == SAME / (all expected SAME)
    - question_rate = count predicted == POSSIBLE / n
    - auto_merge_coverage = count predicted == SAME / n
    - is_eligible = false_same == 0 and duplicate_detection_recall >= 0.8
    """
    n = len(pairs)
    if n == 0:
        raise ValueError("Cannot evaluate empty pair list")

    confusion: dict[str, int] = {}
    for d1 in DuplicateDecision:
        for d2 in DuplicateDecision:
            confusion[f"{d1.value}->{d2.value}"] = 0

    false_same = 0
    missed_duplicates = 0
    expected_same_count = 0
    detected_duplicates = 0
    same_count = 0
    possible_count = 0

    for pair in pairs:
        res = _decide_with_policy(
            pair.left,
            pair.right,
            context=pair.context,
            config=cfg,
        )
        dec = res.decision
        exp = pair.expected
        key = f"{exp.value}->{dec.value}"
        confusion[key] = confusion.get(key, 0) + 1

        if exp is DuplicateDecision.SAME:
            expected_same_count += 1
            if dec in (DuplicateDecision.SAME, DuplicateDecision.POSSIBLE):
                detected_duplicates += 1
            if dec is DuplicateDecision.DIFFERENT:
                missed_duplicates += 1
            if dec is DuplicateDecision.SAME:
                same_count += 1
        else:
            if dec is DuplicateDecision.SAME:
                false_same += 1

        if dec is DuplicateDecision.POSSIBLE:
            possible_count += 1

    detection_recall = (
        (detected_duplicates / expected_same_count) if expected_same_count > 0 else None
    )
    same_recall = (same_count / expected_same_count) if expected_same_count > 0 else None
    question_rate = possible_count / n
    auto_merge_coverage = (
        confusion.get("same->same", 0)
        + confusion.get("different->same", 0)
        + confusion.get("possible->same", 0)
    ) / n

    is_eligible = bool(false_same == 0 and detection_recall is not None and detection_recall >= 0.8)

    c_hash = config_hash or compute_config_hash(cfg)
    return ConfigMetrics(
        config_id=config_id,
        config_hash=c_hash,
        config=cfg,
        split=split_name,
        n=n,
        confusion=confusion,
        false_same=false_same,
        missed_duplicates=missed_duplicates,
        duplicate_detection_recall=detection_recall,
        same_recall=same_recall,
        question_rate=question_rate,
        auto_merge_coverage=auto_merge_coverage,
        is_eligible=is_eligible,
    )


def evaluate_public_baseline_on_pairs(
    cfg: DedupConfig,
    pairs: list[SweepPair],
) -> dict[str, Any]:
    """Evaluate public catalog similarity and decide baseline on a set of pairs.

    Uses `_similarity_with_config` and `_decide_with_thresholds` with raw same URL
    and provided `dates_disjoint` context.
    """
    n = len(pairs)
    confusion: dict[str, int] = {}
    for d1 in DuplicateDecision:
        for d2 in DuplicateDecision:
            confusion[f"{d1.value}->{d2.value}"] = 0

    false_same = 0
    missed_duplicates = 0
    expected_same_count = 0
    detected_duplicates = 0
    same_count = 0
    possible_count = 0

    for pair in pairs:
        scored = _similarity_with_config(pair.left, pair.right, cfg)
        raw_same_url = bool(
            pair.left.canonical_url
            and pair.right.canonical_url
            and pair.left.canonical_url == pair.right.canonical_url
        )
        dec = _decide_with_thresholds(
            scored.breakdown,
            same_url=raw_same_url,
            dates_disjoint=pair.context.dates_disjoint,
            thresholds=cfg.thresholds,
        )
        exp = pair.expected
        key = f"{exp.value}->{dec.value}"
        confusion[key] = confusion.get(key, 0) + 1

        if exp is DuplicateDecision.SAME:
            expected_same_count += 1
            if dec in (DuplicateDecision.SAME, DuplicateDecision.POSSIBLE):
                detected_duplicates += 1
            if dec is DuplicateDecision.DIFFERENT:
                missed_duplicates += 1
            if dec is DuplicateDecision.SAME:
                same_count += 1
        else:
            if dec is DuplicateDecision.SAME:
                false_same += 1

        if dec is DuplicateDecision.POSSIBLE:
            possible_count += 1

    detection_recall = (
        (detected_duplicates / expected_same_count) if expected_same_count > 0 else None
    )
    same_recall = (same_count / expected_same_count) if expected_same_count > 0 else None

    return {
        "n": n,
        "confusion": confusion,
        "false_same": false_same,
        "missed_duplicates": missed_duplicates,
        "duplicate_detection_recall": detection_recall,
        "same_recall": same_recall,
        "question_rate": possible_count / n,
        "auto_merge_coverage": (
            confusion.get("same->same", 0)
            + confusion.get("different->same", 0)
            + confusion.get("possible->same", 0)
        )
        / n,
    }


def select_fit_winner(fit_metrics: list[ConfigMetrics]) -> ConfigMetrics | None:
    """Deterministically select the best candidate from fit evaluation.

    Selection Priority:
    1. Filter: `is_eligible` (false_same == 0 and detection_recall >= 0.8)
    2. Min missed_duplicates
    3. Min question_rate
    4. Ascending config_id (deterministic tie-breaker)
    Returns None if no candidate is eligible (no fabricated winner).
    """
    eligible = [m for m in fit_metrics if m.is_eligible]
    if not eligible:
        return None

    eligible.sort(key=lambda m: (m.missed_duplicates, m.question_rate, m.config_id))
    return eligible[0]


def evaluate_diagnostics(
    baseline_cfg: DedupConfig,
    selected_cfg: DedupConfig | None,
    diagnostic_pairs: list[SweepPair],
) -> list[dict[str, Any]]:
    """Evaluate diagnostic pairs on both baseline and selected configurations.

    Explicitly demonstrates that the 2 diagnostic pairs differ in raw summary/venue
    yet current 6-signal projections are identical (same campus_code, date, title,
    URL, organizer, embedding), causing false SAME on both policies.
    """
    records: list[dict[str, Any]] = []

    for pair in diagnostic_pairs:
        # 1. Baseline Private Policy
        b_priv = _decide_with_policy(
            pair.left, pair.right, context=pair.context, config=baseline_cfg
        )
        # 2. Baseline Public
        b_scored = _similarity_with_config(pair.left, pair.right, baseline_cfg)
        raw_same_url = bool(
            pair.left.canonical_url
            and pair.right.canonical_url
            and pair.left.canonical_url == pair.right.canonical_url
        )
        b_pub_dec = _decide_with_thresholds(
            b_scored.breakdown,
            same_url=raw_same_url,
            dates_disjoint=pair.context.dates_disjoint,
            thresholds=baseline_cfg.thresholds,
        )

        record: dict[str, Any] = {
            "id": pair.id,
            "case": pair.case,
            "expected": pair.expected.value,
            "left_summary": pair.left_raw.get("summary"),
            "right_summary": pair.right_raw.get("summary"),
            "left_location": pair.left_raw.get("location_text"),
            "right_location": pair.right_raw.get("location_text"),
            "campus_code": pair.left_raw.get("campus_code"),
            "baseline_private_decision": b_priv.decision.value,
            "baseline_public_decision": b_pub_dec.value,
            "baseline_similarity": {
                "semantic": b_priv.similarity.semantic,
                "fuzzy_title": b_priv.similarity.fuzzy_title,
                "date": b_priv.similarity.date,
                "organizer": b_priv.similarity.organizer,
                "location": b_priv.similarity.location,
                "url": b_priv.similarity.url,
                "total": b_priv.similarity.total,
            },
            "semantic_available": b_priv.semantic_available,
            "url_shortcut_used": b_priv.url_shortcut_used,
            "projection_collision_note": (
                "Raw summaries and venues differ, but projection onto 6 signals produces "
                "1.0 similarity across all components. Weights alone cannot separate "
                "identical signal vectors."
            ),
        }

        if selected_cfg is not None:
            s_priv = _decide_with_policy(
                pair.left, pair.right, context=pair.context, config=selected_cfg
            )
            s_scored = _similarity_with_config(pair.left, pair.right, selected_cfg)
            s_pub_dec = _decide_with_thresholds(
                s_scored.breakdown,
                same_url=raw_same_url,
                dates_disjoint=pair.context.dates_disjoint,
                thresholds=selected_cfg.thresholds,
            )
            record["selected_private_decision"] = s_priv.decision.value
            record["selected_public_decision"] = s_pub_dec.value
            record["selected_similarity"] = {
                "semantic": s_priv.similarity.semantic,
                "fuzzy_title": s_priv.similarity.fuzzy_title,
                "date": s_priv.similarity.date,
                "organizer": s_priv.similarity.organizer,
                "location": s_priv.similarity.location,
                "url": s_priv.similarity.url,
                "total": s_priv.similarity.total,
            }

        records.append(record)

    return records


def build_per_pair_audit(
    baseline_cfg: DedupConfig,
    selected_cfg: DedupConfig | None,
    pairs: list[SweepPair],
) -> list[dict[str, Any]]:
    """Build detailed per-pair audit table for all pairs."""
    audit_rows: list[dict[str, Any]] = []

    for pair in pairs:
        b_priv = _decide_with_policy(
            pair.left, pair.right, context=pair.context, config=baseline_cfg
        )
        b_scored = _similarity_with_config(pair.left, pair.right, baseline_cfg)
        raw_same_url = bool(
            pair.left.canonical_url
            and pair.right.canonical_url
            and pair.left.canonical_url == pair.right.canonical_url
        )
        b_pub_dec = _decide_with_thresholds(
            b_scored.breakdown,
            same_url=raw_same_url,
            dates_disjoint=pair.context.dates_disjoint,
            thresholds=baseline_cfg.thresholds,
        )

        row: dict[str, Any] = {
            "id": pair.id,
            "family": pair.family,
            "split": pair.split,
            "case": pair.case,
            "expected": pair.expected.value,
            "baseline_private_decision": b_priv.decision.value,
            "baseline_public_decision": b_pub_dec.value,
            "baseline_similarity_total": round(b_priv.similarity.total, 6),
            "baseline_semantic_available": b_priv.semantic_available,
            "baseline_url_shortcut_used": b_priv.url_shortcut_used,
            "context": {
                "batch_activity_count": pair.context.batch_activity_count,
                "url_candidate_count": pair.context.url_candidate_count,
                "dates_compatible": pair.context.dates_compatible,
                "dates_disjoint": pair.context.dates_disjoint,
            },
        }

        if selected_cfg is not None:
            s_priv = _decide_with_policy(
                pair.left, pair.right, context=pair.context, config=selected_cfg
            )
            s_scored = _similarity_with_config(pair.left, pair.right, selected_cfg)
            s_pub_dec = _decide_with_thresholds(
                s_scored.breakdown,
                same_url=raw_same_url,
                dates_disjoint=pair.context.dates_disjoint,
                thresholds=selected_cfg.thresholds,
            )
            row["selected_private_decision"] = s_priv.decision.value
            row["selected_public_decision"] = s_pub_dec.value
            row["selected_similarity_total"] = round(s_priv.similarity.total, 6)

        audit_rows.append(row)

    return audit_rows


def run_sweep(
    input_path: Path | str,
    out_dir: Path | str,
    *,
    baseline_cfg: DedupConfig | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Execute the full reproducible dedup weight sweep pipeline and write outputs.

    Stages:
    1. Load and strictly validate dataset.
    2. Generate bounded deterministic grid (432 grid configs + baseline <= 600).
    3. Evaluate fit split (96 pairs) across all configs.
    4. Deterministically select best fit candidate (fit selection completes strictly
       BEFORE evaluating holdout).
    5. Evaluate holdout split (32 pairs) on baseline and selected config only.
    6. Evaluate diagnostic pairs (2 pairs) separately with helper outputs and collisions.
    7. Generate per-pair audit table for all 130 pairs.
    8. Write JSON report and CSV to out_dir.
    """
    t0 = time.process_time()

    if baseline_cfg is None:
        baseline_cfg = load_dedup_config()

    dataset = load_synthetic_pairs(input_path)
    out_path = Path(out_dir)
    report_file = out_path / "dedup_sweep_report.json"
    csv_file = out_path / "fit_metrics.csv"
    targets = (report_file, csv_file)
    _validate_output_targets(Path(input_path), targets)
    grid = generate_sweep_grid(baseline_cfg)

    # Stage 1: Fit evaluation across entire grid
    fit_metrics: list[ConfigMetrics] = []
    for cid, chash, cfg in grid:
        metrics = evaluate_policy_on_pairs(
            cfg,
            dataset.fit_pairs,
            split_name="fit",
            config_id=cid,
            config_hash=chash,
        )
        fit_metrics.append(metrics)

    # Stage 2: Fit selection (MUST complete before holdout evaluation)
    selected_winner = select_fit_winner(fit_metrics)

    # Stage 3: Holdout evaluation (only for baseline and selected)
    holdout_eval: dict[str, Any] = {
        "baseline_private": asdict(
            evaluate_policy_on_pairs(
                baseline_cfg,
                dataset.holdout_pairs,
                split_name="holdout",
                config_id="baseline",
            )
        ),
        "baseline_public": evaluate_public_baseline_on_pairs(baseline_cfg, dataset.holdout_pairs),
    }

    if selected_winner is not None:
        holdout_eval["selected_private"] = asdict(
            evaluate_policy_on_pairs(
                selected_winner.config,
                dataset.holdout_pairs,
                split_name="holdout",
                config_id=selected_winner.config_id,
                config_hash=selected_winner.config_hash,
            )
        )
        holdout_eval["selected_public"] = evaluate_public_baseline_on_pairs(
            selected_winner.config, dataset.holdout_pairs
        )

    # Stage 4: Diagnostics
    diagnostic_records = evaluate_diagnostics(
        baseline_cfg,
        selected_winner.config if selected_winner else None,
        dataset.diagnostic_pairs,
    )

    # Stage 5: Per-pair audit table
    per_pair_audit = build_per_pair_audit(
        baseline_cfg,
        selected_winner.config if selected_winner else None,
        dataset.pairs,
    )

    elapsed_cpu_seconds = time.process_time() - t0

    # Assemble report dict
    report: dict[str, Any] = {
        "metadata": {
            "seed": SWEEP_FIXED_SEED,
            "runtime_python": sys.version.split()[0],
            "synthetic": dataset.synthetic,
            "dataset_schema": dataset.schema,
            "embedding_source": dataset.embedding_source,
            "purpose": dataset.purpose,
            "split_policy": dataset.split_policy,
            "diagnostic_note": dataset.diagnostic_note,
            "input_sha256": dataset.input_sha256,
            "total_pairs": len(dataset.pairs),
            "split_counts": {
                "fit": len(dataset.fit_pairs),
                "holdout": len(dataset.holdout_pairs),
                "diagnostic": len(dataset.diagnostic_pairs),
            },
            "grid_size": len(grid),
            "eligible_candidates_count": sum(1 for m in fit_metrics if m.is_eligible),
            "runtime_elapsed_cpu_seconds": round(elapsed_cpu_seconds, 4),
        },
        "limitations": [
            "Synthetic toy vectors only; hand-specified 2D embeddings, not gateway/model embeddings.",
            "data/golden/dup_pairs.json remains empty; no real-world accuracy calibration claimed.",
            "Demonstration harness only; no production weights, YAML defaults, or public APIs modified.",
            "No PostgreSQL live connection, pgvector query p95, or transaction integration tested.",
            "B01/B02 policy results are sandbox experiments and not approved for production promotion.",
        ],
        "baseline_config": {
            "id": "baseline",
            "hash": compute_config_hash(baseline_cfg),
            "weights": asdict(baseline_cfg.weights),
            "thresholds": asdict(baseline_cfg.thresholds),
            "blocking": asdict(baseline_cfg.blocking),
        },
        "selected_winner": (
            {
                "config_id": selected_winner.config_id,
                "config_hash": selected_winner.config_hash,
                "weights": asdict(selected_winner.config.weights),
                "thresholds": asdict(selected_winner.config.thresholds),
                "fit_metrics": {
                    "false_same": selected_winner.false_same,
                    "missed_duplicates": selected_winner.missed_duplicates,
                    "duplicate_detection_recall": selected_winner.duplicate_detection_recall,
                    "same_recall": selected_winner.same_recall,
                    "question_rate": selected_winner.question_rate,
                    "auto_merge_coverage": selected_winner.auto_merge_coverage,
                    "confusion": selected_winner.confusion,
                },
            }
            if selected_winner is not None
            else None
        ),
        "selection_status": "selected" if selected_winner else "no_candidate",
        "fit_baseline": {
            "private": asdict(fit_metrics[0]),
            "public": evaluate_public_baseline_on_pairs(baseline_cfg, dataset.fit_pairs),
        },
        "holdout_evaluation": holdout_eval,
        "diagnostics": diagnostic_records,
        "per_pair_audit": per_pair_audit,
    }

    # Write output artifacts
    out_path.mkdir(parents=True, exist_ok=True)
    _validate_output_targets(Path(input_path), targets)
    with _atomic_text_output(report_file) as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)

    with _atomic_text_output(csv_file) as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "config_id",
                "config_hash",
                "semantic_weight",
                "fuzzy_title_weight",
                "date_weight",
                "organizer_weight",
                "location_weight",
                "url_weight",
                "threshold_same",
                "threshold_possible",
                "n",
                "false_same",
                "missed_duplicates",
                "detection_recall",
                "same_recall",
                "question_rate",
                "auto_merge_coverage",
                "is_eligible",
                "is_selected",
            ]
        )
        for m in fit_metrics:
            is_sel = bool(selected_winner and m.config_id == selected_winner.config_id)
            writer.writerow(
                [
                    m.config_id,
                    m.config_hash,
                    f"{m.config.weights.semantic:.4f}",
                    f"{m.config.weights.fuzzy_title:.4f}",
                    f"{m.config.weights.date:.4f}",
                    f"{m.config.weights.organizer:.4f}",
                    f"{m.config.weights.location:.4f}",
                    f"{m.config.weights.url:.4f}",
                    f"{m.config.thresholds.same:.4f}",
                    f"{m.config.thresholds.possible:.4f}",
                    m.n,
                    m.false_same,
                    m.missed_duplicates,
                    f"{m.duplicate_detection_recall:.4f}"
                    if m.duplicate_detection_recall is not None
                    else "",
                    f"{m.same_recall:.4f}" if m.same_recall is not None else "",
                    f"{m.question_rate:.4f}",
                    f"{m.auto_merge_coverage:.4f}",
                    1 if m.is_eligible else 0,
                    1 if is_sel else 0,
                ]
            )

    return report, report_file, csv_file


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command line arguments for the offline dedup weight sweep."""
    parser = argparse.ArgumentParser(
        description="Offline reproducible synthetic dedup weight sweep (M6-010)"
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to synthetic_dedup_pairs.json fixture file",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for dedup_sweep_report.json and fit_metrics.csv",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for offline synthetic dedup weight sweep."""
    args = parse_args(argv)
    print(f"Loading synthetic fixture from: {args.input}")
    print(f"Output directory: {args.out}")
    report, rep_file, csv_file = run_sweep(args.input, args.out)
    winner = report.get("selected_winner")
    win_id = winner["config_id"] if winner else "no_candidate"
    print(f"Sweep complete. Selected winner: {win_id}")
    print(f"Wrote report: {rep_file}")
    print(f"Wrote metrics CSV: {csv_file}")


if __name__ == "__main__":
    main()
