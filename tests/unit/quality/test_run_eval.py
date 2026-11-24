"""Tests of scripts/run_eval.py (dedup and extraction suites end to end on the golden data).

Owner: M3 | Layer: test
CLI: docs/modules/M03_AI_Quality_and_Safety.md §5. No real LLM, database or network: the
extraction suite runs M2's extract() with the fake LLM and a stub session.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, create_autospec

import pytest
from sqlalchemy.orm import Session

from app.contracts.enums import LLMPurpose
from app.contracts.extraction import ExtractionOutputLLM
from app.llm.fake import FakeLLM
from app.modules.drl import regulation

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


@pytest.mark.parametrize("suite", ["drl"])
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


# --- extraction suite ----------------------------------------------------------------------

NOT_ACTIVITY = ExtractionOutputLLM(
    is_activity=False, detection_reason="Không phải hoạt động", activities=[]
)


@pytest.fixture
def stub_session(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A session that answers 'no active regulation'; the script must never commit it."""
    session = create_autospec(Session, instance=True)
    monkeypatch.setattr(regulation, "get_active_regulation", Mock(return_value=None))
    return session


def run_extraction(tmp_path: Path, run_eval: ModuleType, session: Mock, *extra: str) -> int:
    run_eval.open_session = lambda: session
    args = [
        "--suite",
        "extraction",
        "--llm-mode",
        "fake",
        "--out",
        str(tmp_path),
        "--date",
        "2026-11-23",
    ]
    return run_eval.main([*args, *extra])


def test_extraction_suite_writes_markdown_and_json(
    tmp_path: Path, fake_llm, stub_session: Mock
) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, NOT_ACTIVITY)
    run_eval = load_script()
    code = run_extraction(tmp_path, run_eval, stub_session, "--limit", "3")
    assert code in (0, 1)
    report = (tmp_path / "2026-11-23_extraction_v1.md").read_text(encoding="utf-8")
    data = json.loads((tmp_path / "2026-11-23_extraction_v1.json").read_text(encoding="utf-8"))
    assert [run["item_id"] for run in data["runs"]] == ["G001", "G002", "G003"]
    assert data["prompt_version"] == "extraction/v1" and data["llm_mode"] == "fake"
    assert "detection_recall" in report
    stub_session.rollback.assert_called_once()  # nothing is kept in the database
    stub_session.commit.assert_not_called()
    stub_session.add.assert_not_called()  # extract()'s run rows never reach the real session


def test_extraction_can_be_rescored_without_llm_or_database(
    tmp_path: Path, fake_llm, stub_session: Mock
) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, NOT_ACTIVITY)
    run_eval = load_script()
    run_extraction(tmp_path, run_eval, stub_session, "--limit", "3")
    first = json.loads((tmp_path / "2026-11-23_extraction_v1.json").read_text(encoding="utf-8"))
    run_eval.open_session = Mock(side_effect=AssertionError("no database for re-scoring"))
    rescored_dir = tmp_path / "rescored"
    source = tmp_path / "2026-11-23_extraction_v1.json"
    run_eval.main(
        [
            "--suite",
            "extraction",
            "--from-json",
            str(source),
            "--out",
            str(rescored_dir),
            "--date",
            "2026-11-24",
        ]
    )
    again = json.loads((rescored_dir / "2026-11-24_extraction_v1.json").read_text(encoding="utf-8"))
    assert again["table"] == first["table"]
    assert again["llm_mode"].startswith("rescored")


def test_extraction_without_database_exits_2(
    tmp_path: Path, fake_llm, capsys: pytest.CaptureFixture[str]
) -> None:
    run_eval = load_script()
    run_eval.open_session = lambda: None
    code = run_eval.main(["--suite", "extraction", "--llm-mode", "fake", "--out", str(tmp_path)])
    assert code == 2
    assert "database" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_llm_mode_is_restored_after_the_run(tmp_path: Path, fake_llm, stub_session: Mock) -> None:
    import os

    FakeLLM.register(LLMPurpose.EXTRACTION, None, NOT_ACTIVITY)
    before = os.environ.get("LLM_MODE")
    run_eval = load_script()
    run_eval.open_session = lambda: stub_session
    run_eval.main(
        [
            "--suite",
            "extraction",
            "--llm-mode",
            "replay",
            "--limit",
            "1",
            "--out",
            str(tmp_path),
            "--date",
            "2026-11-23",
        ]
    )
    assert os.environ.get("LLM_MODE") == before


def test_run_capture_keeps_writes_in_memory(stub_session: Mock) -> None:
    capture = load_script().RunCapture(stub_session)
    row = Mock(id=None)
    capture.add(row)
    capture.flush()
    assert row.id is not None
    stub_session.add.assert_not_called()
    stub_session.flush.assert_not_called()
    capture.scalar("query")  # reads go to the real session
    stub_session.scalar.assert_called_once_with("query")
    with pytest.raises(RuntimeError):
        capture.commit()
