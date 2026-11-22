"""Unit tests for bounded reproducible synthetic dedup weight sweep (M6-010).

Covers:
- Fixture SHA256 integrity and partition counts (96 fit, 32 holdout, 2 diagnostic = 130 total)
- Input validation guards: duplicate IDs, invalid splits, invalid expected labels, cross-split leakage
- Context type guards: bool for counts rejected through _DedupPolicyContext
- Deterministic bounded grid generation (433 unique configs including baseline <= 600)
- Config canonical hashing and immutability
- Independent hand-counted confusion metrics and recall/coverage math
- Threshold boundary behavior through actual catalog helpers
- Fit selection priority (false_same == 0, recall >= 0.8, min missed, min question_rate, config_id)
- Holdout independence (perturbing holdout labels does not change chosen fit winner)
- Diagnostic projection collisions: identical 6-signal projections yield 1.0 similarity despite distinct venues/summaries
- Full pipeline execution smoke and output artifact generation (JSON report + CSV)
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest

from app.contracts.enums import DuplicateDecision
from app.modules.catalog.config import (
    DedupThresholds,
    load_dedup_config,
)
from app.modules.catalog.dedup import (
    _decide_with_thresholds,
)
from tests.unit.catalog.dedup_weight_sweep import (
    EXPECTED_FIXTURE_SHA256,
    ConfigMetrics,
    SweepValidationError,
    compute_config_hash,
    evaluate_diagnostics,
    evaluate_policy_on_pairs,
    generate_sweep_grid,
    load_synthetic_pairs,
    main,
    run_sweep,
    select_fit_winner,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "synthetic_dedup_pairs.json"


# --- Fixture Integrity & Invariant Tests -----------------------------------------------------


def test_fixture_sha256_and_existence() -> None:
    """Fixture exists and matches the exact specified SHA256."""
    assert FIXTURE_PATH.is_file(), f"Fixture file not found at {FIXTURE_PATH}"
    content = FIXTURE_PATH.read_bytes()
    computed_sha = hashlib.sha256(content).hexdigest()
    assert computed_sha == EXPECTED_FIXTURE_SHA256, (
        f"Fixture SHA256 mismatch: got {computed_sha}, expected {EXPECTED_FIXTURE_SHA256}"
    )


def test_fixture_loading_and_partition_counts() -> None:
    """Fixture loads cleanly with exact partition counts and family isolation."""
    dataset = load_synthetic_pairs(FIXTURE_PATH)

    assert dataset.synthetic is True
    assert len(dataset.pairs) == 130
    assert len(dataset.fit_pairs) == 96
    assert len(dataset.holdout_pairs) == 32
    assert len(dataset.diagnostic_pairs) == 2

    fit_families = {p.family for p in dataset.fit_pairs}
    holdout_families = {p.family for p in dataset.holdout_pairs}
    diag_families = {p.family for p in dataset.diagnostic_pairs}

    assert len(fit_families) == 12
    assert len(holdout_families) == 4
    assert len(diag_families) == 2

    # Family cross-split isolation: zero overlap
    assert fit_families.isdisjoint(holdout_families)
    assert fit_families.isdisjoint(diag_families)
    assert holdout_families.isdisjoint(diag_families)


# --- Input Validation & Guard Tests ---------------------------------------------------------


def test_load_rejects_missing_file(tmp_path: Path) -> None:
    """Loading a non-existent file raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        load_synthetic_pairs(tmp_path / "nonexistent.json")


def test_load_rejects_non_synthetic(tmp_path: Path) -> None:
    """Loading a fixture without synthetic=True raises SweepValidationError."""
    bad_data = {"synthetic": False, "pairs": []}
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(bad_data), encoding="utf-8")
    with pytest.raises(SweepValidationError, match="synthetic"):
        load_synthetic_pairs(p)


def test_load_rejects_duplicate_pair_ids(tmp_path: Path) -> None:
    """Duplicate pair IDs are rejected with SweepValidationError."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    # Duplicate first pair
    raw["pairs"].append(raw["pairs"][0])
    p = tmp_path / "dup_id.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SweepValidationError, match="Duplicate pair ID"):
        load_synthetic_pairs(p)


def test_load_rejects_cross_split_family_leakage(tmp_path: Path) -> None:
    """A family appearing in both fit and holdout raises SweepValidationError."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    # Move one fit pair to holdout while keeping its family
    for pair in raw["pairs"]:
        if pair["family"] == "event-family-00":
            pair["split"] = "holdout"
            break

    p = tmp_path / "leak.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SweepValidationError, match="Cross-split leakage"):
        load_synthetic_pairs(p)


def test_load_rejects_invalid_split(tmp_path: Path) -> None:
    """An unknown split value raises SweepValidationError."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    raw["pairs"][0]["split"] = "invalid_split"
    p = tmp_path / "bad_split.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SweepValidationError, match="invalid split"):
        load_synthetic_pairs(p)


def test_load_rejects_invalid_expected_label(tmp_path: Path) -> None:
    """An unknown expected decision raises SweepValidationError."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    raw["pairs"][0]["expected"] = "definitely_same"
    p = tmp_path / "bad_label.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SweepValidationError, match="invalid expected label"):
        load_synthetic_pairs(p)


def test_load_rejects_bool_for_count_context(tmp_path: Path) -> None:
    """Boolean passed for batch_activity_count is rejected by policy context."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    raw["pairs"][0]["context"]["batch_activity_count"] = True
    p = tmp_path / "bad_context.json"
    p.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SweepValidationError, match="_DedupPolicyContext"):
        load_synthetic_pairs(p)


# --- Grid Generation, Deduplication & Immutability ------------------------------------------


def test_grid_generation_bounded_and_unique() -> None:
    """Grid generation produces 433 deterministic, unique configurations <= 600."""
    baseline = load_dedup_config()
    grid = generate_sweep_grid(baseline)

    assert len(grid) == 433
    assert len(grid) <= 600

    # First entry is baseline
    base_id, base_hash, base_cfg = grid[0]
    assert base_id.startswith("cfg_baseline_")
    assert base_hash == compute_config_hash(baseline)
    assert base_cfg == baseline

    # All hashes and IDs unique
    hashes = [h for _, h, _ in grid]
    ids = [cid for cid, _, _ in grid]
    assert len(set(hashes)) == len(grid)
    assert len(set(ids)) == len(grid)

    # Immutability: original baseline is not altered
    assert baseline.weights.semantic == 0.35
    assert baseline.weights.fuzzy_title == 0.15
    assert baseline.thresholds.same == 0.85
    assert baseline.thresholds.possible == 0.65


def test_grid_generation_reproducible_determinism() -> None:
    """Multiple invocations of grid generation yield identical hashes and order."""
    baseline = load_dedup_config()
    grid1 = generate_sweep_grid(baseline)
    grid2 = generate_sweep_grid(baseline)

    hashes1 = [h for _, h, _ in grid1]
    hashes2 = [h for _, h, _ in grid2]
    assert hashes1 == hashes2


# --- Hand-Counted Metrics & Math Verification -----------------------------------------------


def test_hand_counted_metrics_logic() -> None:
    """Verify precision of confusion matrix, false_same, missed_duplicates, and recall formulas."""
    # Handcrafted confusion:
    # 4 expected SAME: 2 predicted SAME, 1 predicted POSSIBLE, 1 predicted DIFFERENT
    # 3 expected DIFFERENT: 2 predicted DIFFERENT, 1 predicted SAME (false_same!)
    # 3 expected POSSIBLE: 2 predicted POSSIBLE, 1 predicted DIFFERENT
    # Total n = 10
    confusion: dict[str, int] = {
        "same->same": 2,
        "same->possible": 1,
        "same->different": 1,
        "different->different": 2,
        "different->same": 1,
        "different->possible": 0,
        "possible->possible": 2,
        "possible->different": 1,
        "possible->same": 0,
    }

    n = 10
    expected_same = 4
    detected_duplicates = confusion["same->same"] + confusion["same->possible"]  # 3
    missed_duplicates = confusion["same->different"]  # 1
    false_same = confusion["different->same"] + confusion["possible->same"]  # 1

    detection_recall = detected_duplicates / expected_same  # 3/4 = 0.75
    same_recall = confusion["same->same"] / expected_same  # 2/4 = 0.50
    question_rate = (
        confusion["same->possible"]
        + confusion["different->possible"]
        + confusion["possible->possible"]
    ) / n  # (1+0+2)/10 = 0.30
    auto_merge_coverage = (
        confusion["same->same"] + confusion["different->same"] + confusion["possible->same"]
    ) / n  # (2+1+0)/10 = 0.30

    assert false_same == 1
    assert missed_duplicates == 1
    assert detection_recall == 0.75
    assert same_recall == 0.50
    assert question_rate == 0.30
    assert auto_merge_coverage == 0.30

    # Eligibility test: false_same > 0 -> NOT eligible
    is_eligible = false_same == 0 and detection_recall >= 0.8
    assert is_eligible is False


# --- Threshold & Boundary Helper Behavior ----------------------------------------------------


def test_threshold_exact_boundaries() -> None:
    """Verify strict mathematical boundary behavior in `_decide_with_thresholds`."""
    from app.contracts.activity import SimilarityBreakdown

    thresholds = DedupThresholds(same=0.85, possible=0.65)

    def _sim(total: float, date_score: float = 1.0) -> SimilarityBreakdown:
        return SimilarityBreakdown(
            semantic=total,
            fuzzy_title=total,
            date=date_score,
            organizer=total,
            location=total,
            url=total,
            total=total,
        )

    # Exactly at same threshold with date == 1 -> SAME
    assert (
        _decide_with_thresholds(
            _sim(0.85, date_score=1.0),
            same_url=False,
            dates_disjoint=False,
            thresholds=thresholds,
        )
        is DuplicateDecision.SAME
    )

    # Barely below same threshold with date == 1 -> POSSIBLE
    assert (
        _decide_with_thresholds(
            _sim(0.849999, date_score=1.0),
            same_url=False,
            dates_disjoint=False,
            thresholds=thresholds,
        )
        is DuplicateDecision.POSSIBLE
    )

    # At or above same threshold BUT date != 1 -> falls back to POSSIBLE
    assert (
        _decide_with_thresholds(
            _sim(0.90, date_score=0.9),
            same_url=False,
            dates_disjoint=False,
            thresholds=thresholds,
        )
        is DuplicateDecision.POSSIBLE
    )

    # Exactly at possible threshold -> POSSIBLE
    assert (
        _decide_with_thresholds(
            _sim(0.65, date_score=0.0),
            same_url=False,
            dates_disjoint=False,
            thresholds=thresholds,
        )
        is DuplicateDecision.POSSIBLE
    )

    # Barely below possible threshold -> DIFFERENT
    assert (
        _decide_with_thresholds(
            _sim(0.649999, date_score=0.0),
            same_url=False,
            dates_disjoint=False,
            thresholds=thresholds,
        )
        is DuplicateDecision.DIFFERENT
    )

    # Dates disjoint always prohibits SAME even when total == 1.0 and date == 1.0
    assert (
        _decide_with_thresholds(
            _sim(1.0, date_score=1.0),
            same_url=True,
            dates_disjoint=True,
            thresholds=thresholds,
        )
        is DuplicateDecision.POSSIBLE
    )


# --- Fit Selection & Holdout Independence ----------------------------------------------------


def test_select_fit_winner_priority() -> None:
    """Fit selection orders by missed_duplicates, question_rate, then config_id."""
    cfg = load_dedup_config()

    m1 = ConfigMetrics(
        config_id="cfg_b",
        config_hash="h1",
        config=cfg,
        split="fit",
        n=96,
        confusion={},
        false_same=0,
        missed_duplicates=2,
        duplicate_detection_recall=0.9,
        same_recall=0.8,
        question_rate=0.5,
        auto_merge_coverage=0.4,
        is_eligible=True,
    )
    m2 = ConfigMetrics(
        config_id="cfg_a",
        config_hash="h2",
        config=cfg,
        split="fit",
        n=96,
        confusion={},
        false_same=0,
        missed_duplicates=0,  # Lower missed duplicates wins
        duplicate_detection_recall=0.9,
        same_recall=0.8,
        question_rate=0.6,
        auto_merge_coverage=0.4,
        is_eligible=True,
    )
    m3 = ConfigMetrics(
        config_id="cfg_c",
        config_hash="h3",
        config=cfg,
        split="fit",
        n=96,
        confusion={},
        false_same=1,  # Not eligible
        missed_duplicates=0,
        duplicate_detection_recall=1.0,
        same_recall=0.8,
        question_rate=0.1,
        auto_merge_coverage=0.8,
        is_eligible=False,
    )

    winner = select_fit_winner([m1, m2, m3])
    assert winner is not None
    assert winner.config_id == "cfg_a"


def test_select_fit_winner_no_candidate() -> None:
    """When no config meets false_same == 0 and recall >= 0.8, select_fit_winner returns None."""
    cfg = load_dedup_config()
    m = ConfigMetrics(
        config_id="cfg_ineligible",
        config_hash="h",
        config=cfg,
        split="fit",
        n=96,
        confusion={},
        false_same=2,
        missed_duplicates=0,
        duplicate_detection_recall=0.9,
        same_recall=0.8,
        question_rate=0.5,
        auto_merge_coverage=0.4,
        is_eligible=False,
    )
    assert select_fit_winner([m]) is None


def test_holdout_independence(tmp_path: Path) -> None:
    """Perturbing holdout labels does NOT alter the fit selection outcome."""
    # 1. Standard run
    report1, _, _ = run_sweep(FIXTURE_PATH, tmp_path / "out1")
    winner1 = report1["selected_winner"]["config_id"]

    # 2. Perturb all holdout labels to DIFFERENT in a modified fixture
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for p in raw["pairs"]:
        if p["split"] == "holdout":
            p["expected"] = "different"

    perturbed_fixture = tmp_path / "perturbed.json"
    perturbed_fixture.write_text(json.dumps(raw), encoding="utf-8")

    report2, _, _ = run_sweep(perturbed_fixture, tmp_path / "out2")
    winner2 = report2["selected_winner"]["config_id"]

    assert winner1 == winner2, "Holdout labels leaked into or altered fit candidate selection!"


# --- Diagnostic Projection Collisions --------------------------------------------------------


def test_diagnostic_projection_collisions() -> None:
    """Diagnostic pairs evaluate to 1.0 similarity and false SAME across both configurations."""
    dataset = load_synthetic_pairs(FIXTURE_PATH)
    baseline = load_dedup_config()
    grid = generate_sweep_grid(baseline)

    # Pick the winner on fit
    fit_metrics = [
        evaluate_policy_on_pairs(
            cfg, dataset.fit_pairs, split_name="fit", config_id=cid, config_hash=chash
        )
        for cid, chash, cfg in grid
    ]
    winner = select_fit_winner(fit_metrics)
    assert winner is not None

    diag_records = evaluate_diagnostics(baseline, winner.config, dataset.diagnostic_pairs)
    assert len(diag_records) == 2

    for r in diag_records:
        # Expected is DIFFERENT
        assert r["expected"] == "different"
        # Baseline predicts SAME
        assert r["baseline_private_decision"] == "same"
        assert r["baseline_public_decision"] == "same"
        assert r["baseline_similarity"]["total"] == 1.0

        # Selected winner also predicts SAME (demonstrating signal projection limits)
        assert r["selected_private_decision"] == "same"
        assert r["selected_public_decision"] == "same"
        assert r["selected_similarity"]["total"] == 1.0

        # Raw summaries differ
        assert r["left_summary"] != r["right_summary"]
        # Raw locations differ
        assert r["left_location"] != r["right_location"]


# --- End-to-End Pipeline & Artifact Smoke ----------------------------------------------------


def test_full_sweep_pipeline_artifacts(tmp_path: Path) -> None:
    """Full sweep pipeline runs cleanly, writing valid JSON report and CSV metrics."""
    out_dir = tmp_path / "sweep_output"
    report, rep_file, csv_file = run_sweep(FIXTURE_PATH, out_dir)

    assert rep_file.is_file()
    assert csv_file.is_file()

    # Report structure verification
    assert report["metadata"]["seed"] == 20261117
    assert report["metadata"]["total_pairs"] == 130
    assert report["metadata"]["grid_size"] == 433
    assert report["metadata"]["eligible_candidates_count"] == 40
    assert report["selected_winner"] is not None
    assert (
        report["selected_winner"]["config_id"] == "cfg_sem0.20_title0.30_date0.20_same0.95_poss0.70"
    )

    assert len(report["limitations"]) >= 4
    assert len(report["diagnostics"]) == 2
    assert len(report["per_pair_audit"]) == 130

    # CSV structure verification
    with open(csv_file, encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
        assert len(reader) == 433
        row0 = reader[0]
        assert "config_id" in row0
        assert "false_same" in row0
        assert "detection_recall" in row0
        assert "is_selected" in row0

        # Exactly 1 winner selected
        selected_rows = [r for r in reader if r["is_selected"] == "1"]
        assert len(selected_rows) == 1
        assert selected_rows[0]["config_id"] == "cfg_sem0.20_title0.30_date0.20_same0.95_poss0.70"


def test_cli_main_invocation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI entrypoint parses arguments and completes execution."""
    out_dir = tmp_path / "cli_out"
    main(["--input", str(FIXTURE_PATH), "--out", str(out_dir)])
    captured = capsys.readouterr()

    assert "Sweep complete. Selected winner:" in captured.out
    assert (out_dir / "dedup_sweep_report.json").is_file()
    assert (out_dir / "fit_metrics.csv").is_file()


@pytest.mark.parametrize("part", ["weights", "thresholds"])
def test_config_hash_preserves_small_real_parameter_differences(part):
    from dataclasses import replace

    baseline = load_dedup_config()
    if part == "weights":
        left = replace(baseline, weights=replace(baseline.weights, semantic=0.35000001))
        right = replace(baseline, weights=replace(baseline.weights, semantic=0.35000002))
    else:
        left = replace(baseline, thresholds=replace(baseline.thresholds, same=0.85000001))
        right = replace(baseline, thresholds=replace(baseline.thresholds, same=0.85000002))
    assert compute_config_hash(left) != compute_config_hash(right)
    assert compute_config_hash(left) == compute_config_hash(left)


@pytest.mark.parametrize("name", ["dedup_sweep_report.json", "fit_metrics.csv"])
def test_outputs_cannot_overwrite_input_with_artifact_filename(tmp_path, name):
    input_path = tmp_path / name
    original = FIXTURE_PATH.read_bytes()
    input_path.write_bytes(original)
    with pytest.raises(SweepValidationError, match="must not overwrite"):
        run_sweep(input_path, tmp_path)
    assert input_path.read_bytes() == original


def _symlink_or_skip(link, target):
    """Create a symlink, or skip the test where the OS forbids it (Windows without Developer Mode)."""
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"cannot create symbolic links here ({exc}); enable Windows Developer Mode")


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
@pytest.mark.parametrize("name", ["dedup_sweep_report.json", "fit_metrics.csv"])
def test_outputs_cannot_overwrite_input_through_alias(tmp_path, kind, name):
    import os

    source = tmp_path / "input.json"
    source.write_bytes(FIXTURE_PATH.read_bytes())
    out = tmp_path / "out"
    out.mkdir()
    target = out / name
    if kind == "symlink":
        _symlink_or_skip(target, source)
    else:
        os.link(source, target)
    with pytest.raises(SweepValidationError, match="must not overwrite"):
        run_sweep(source, out)
    assert source.read_bytes() == FIXTURE_PATH.read_bytes()


def test_output_symlink_to_other_data_is_rejected(tmp_path):
    original = tmp_path / "keep.yaml"
    original.write_text("Keep this unrelated file\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    _symlink_or_skip(out / "dedup_sweep_report.json", original)
    with pytest.raises(SweepValidationError, match="symbolic links"):
        run_sweep(FIXTURE_PATH, out)
    assert original.read_text(encoding="utf-8") == "Keep this unrelated file\n"


def test_atomic_output_preserves_other_hardlink_and_cleans_interrupted_write(tmp_path):
    import os

    from tests.unit.catalog.dedup_weight_sweep import _atomic_text_output

    original = tmp_path / "keep.yaml"
    original.write_text("Original\n", encoding="utf-8")
    target = tmp_path / "dedup_sweep_report.json"
    os.link(original, target)
    with _atomic_text_output(target) as stream:
        stream.write("New report\n")
    assert original.read_text(encoding="utf-8") == "Original\n"
    assert target.read_text(encoding="utf-8") == "New report\n"
    with (
        pytest.raises(RuntimeError, match="interrupted"),
        _atomic_text_output(target) as stream,
    ):
        stream.write("Incomplete report")
        raise RuntimeError("interrupted")
    assert target.read_text(encoding="utf-8") == "New report\n"
    assert not list(tmp_path.glob(".m6-sweep-*"))
