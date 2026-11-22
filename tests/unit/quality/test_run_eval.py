"""Tests of scripts/run_eval.py (dedup suite end to end on the committed golden pairs).

Owner: M3 | Layer: test
CLI: docs/modules/M03_AI_Quality_and_Safety.md §5. No LLM, database or network.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_eval", REPO_ROOT / "scripts" / "run_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dedup_suite_writes_markdown_and_json(tmp_path: Path) -> None:
    run_eval = load_script()
    code = run_eval.main(["--suite", "dedup", "--out", str(tmp_path), "--date", "2026-11-19"])
    assert code in (0, 1)  # 1 = a spec threshold failed; the report is still written
    report = tmp_path / "2026-11-19_dedup.md"
    data = json.loads((tmp_path / "2026-11-19_dedup.json").read_text(encoding="utf-8"))
    assert report.exists()
    assert data["metrics"]["pairs"] == len(
        json.loads((REPO_ROOT / "data/golden/dup_pairs.json").read_text(encoding="utf-8"))
    )
    assert {c["metric"] for c in data["thresholds"]} == {"false_same", "true_pair_recall"}
    assert "embedding" in report.read_text(encoding="utf-8").lower()  # the limitation is stated


def test_exit_code_reflects_thresholds(tmp_path: Path) -> None:
    run_eval = load_script()
    code = run_eval.main(["--suite", "dedup", "--out", str(tmp_path), "--date", "2026-11-19"])
    data = json.loads((tmp_path / "2026-11-19_dedup.json").read_text(encoding="utf-8"))
    failed = any(c["passed"] is False for c in data["thresholds"])
    assert code == (1 if failed else 0)


@pytest.mark.parametrize("suite", ["extraction", "drl"])
def test_blocked_suites_explain_why(
    suite: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_eval = load_script()
    assert run_eval.main(["--suite", suite, "--out", str(tmp_path)]) == 2
    assert "not available yet" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_bad_date_is_rejected(tmp_path: Path) -> None:
    run_eval = load_script()
    with pytest.raises(SystemExit):
        run_eval.main(["--suite", "dedup", "--out", str(tmp_path), "--date", "19/11/2026"])
