"""Tests of scripts/run_eval.py (dedup, extraction and ĐRL suites end to end on the golden data).

Owner: M3 | Layer: test
CLI: docs/modules/M03_AI_Quality_and_Safety.md §5. No real LLM, database or network: the
extraction suite runs M2's extract() with the fake LLM and a stub session.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, create_autospec
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.contracts.drl import CategoryDTO, RegulationDTO, RuleConditions, RuleDTO, TaggerOutputLLM
from app.contracts.enums import (
    ExtractionStatus,
    LLMCallStatus,
    LLMPurpose,
    OrganizerLevel,
    TermScope,
)
from app.contracts.extraction import ExtractionOutputLLM, ExtractionResult
from app.llm.fake import FakeLLM
from app.llm.logging import make_log_entry
from app.modules.drl import regulation
from app.modules.extraction.service import current_prompt_version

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


def test_dedup_suite_with_fake_embeddings_reports_the_semantic_signal(
    tmp_path: Path, fake_llm
) -> None:
    """Fake mode: deterministic vectors, no database; the semantic column is filled."""
    run_eval = load_script()
    run_eval.open_session = Mock(side_effect=AssertionError("fake mode needs no database"))
    args = ["--suite", "dedup", "--embeddings", "--llm-mode", "fake"]
    code = run_eval.main([*args, "--out", str(tmp_path), "--date", "2026-11-24"])
    assert code in (0, 1)
    data = json.loads((tmp_path / "2026-11-24_dedup.json").read_text(encoding="utf-8"))
    assert data["embedding"].startswith("`fake` (fake), text title only")
    assert all(pair["semantic"] is not None for pair in data["pairs"])
    report = (tmp_path / "2026-11-24_dedup.md").read_text(encoding="utf-8")
    assert "Embeddings: `fake`" in report and "| Semantic |" in report


def test_production_dedup_policy_measures_missing_embedding_fallback(tmp_path: Path) -> None:
    run_eval = load_script()
    code = run_eval.main(
        [
            "--suite",
            "dedup",
            "--production-dedup-policy",
            "--out",
            str(tmp_path),
            "--date",
            "2026-12-08",
        ]
    )
    data = json.loads((tmp_path / "2026-12-08_dedup.json").read_text(encoding="utf-8"))
    assert code == 0
    assert data["policy"] == "production"
    assert data["metrics"]["true_pair_recall"]["value"] >= 0.8
    assert data["metrics"]["false_same"] == 0


def test_dedup_embeddings_without_database_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_eval = load_script()
    run_eval.open_session = lambda: None
    args = ["--suite", "dedup", "--embeddings", "--llm-mode", "replay", "--out", str(tmp_path)]
    assert run_eval.main(args) == 2
    assert "database" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_exit_code_reflects_thresholds(tmp_path: Path) -> None:
    run_eval = load_script()
    code = run_eval.main(["--suite", "dedup", "--out", str(tmp_path), "--date", "2026-11-19"])
    data = json.loads((tmp_path / "2026-11-19_dedup.json").read_text(encoding="utf-8"))
    failed = any(c["passed"] is False for c in data["thresholds"])
    assert code == (1 if failed else 0)


def test_blocked_suite_explains_why(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_eval = load_script()
    run_eval.BLOCKED["dedup"] = "waiting for a test reason"
    assert run_eval.main(["--suite", "dedup", "--out", str(tmp_path)]) == 2
    assert "not available yet: waiting for a test reason" in capsys.readouterr().err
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


def report_stem(day: str, prompt_version: str) -> str:
    """File stem the extraction suite writes: <date>_extraction_<vN of the prompt version>."""
    return f"{day}_extraction_{prompt_version.split('/')[-1]}"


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
    version = current_prompt_version()  # the app's default prompt names the report files
    stem = report_stem("2026-11-23", version)
    report = (tmp_path / f"{stem}.md").read_text(encoding="utf-8")
    data = json.loads((tmp_path / f"{stem}.json").read_text(encoding="utf-8"))
    assert [run["item_id"] for run in data["runs"]] == ["G001", "G002", "G003"]
    assert data["prompt_version"] == version and data["llm_mode"] == "fake"
    assert data["run_stats"]["status_counts"] == {"not_activity": 3}
    assert data["run_stats"]["missed_activities"] == 3
    assert data["run_stats"]["timed_items"] == 3
    assert data["gateway_usage"]["fake"] == {
        "calls": 3,
        "cache_hits": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "status_counts": {"ok": 3},
        "error_types": {},
        "error_codes": {},
    }
    assert f"`{version}`" in report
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
    source = tmp_path / f"{report_stem('2026-11-23', current_prompt_version())}.json"
    first = json.loads(source.read_text(encoding="utf-8"))
    run_eval.open_session = Mock(side_effect=AssertionError("no database for re-scoring"))
    rescored_dir = tmp_path / "rescored"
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
    stem = report_stem("2026-11-24", first["prompt_version"])  # the source report's version
    again = json.loads((rescored_dir / f"{stem}.json").read_text(encoding="utf-8"))
    assert again["table"] == first["table"]
    assert again["gateway_usage"] == first["gateway_usage"]
    assert again["prompt_version"] == first["prompt_version"]
    assert again["llm_mode"].startswith("rescored")


def test_rescoring_keeps_the_version_of_the_source_report(
    tmp_path: Path, fake_llm, stub_session: Mock
) -> None:
    """Re-scoring an older report keeps its prompt version, whatever the app's default is."""
    FakeLLM.register(LLMPurpose.EXTRACTION, None, NOT_ACTIVITY)
    run_eval = load_script()
    run_extraction(tmp_path, run_eval, stub_session, "--limit", "1")
    produced = tmp_path / f"{report_stem('2026-11-23', current_prompt_version())}.json"
    older = json.loads(produced.read_text(encoding="utf-8"))
    older["prompt_version"] = "extraction/v99"  # not the default, so the name must come from it
    source = tmp_path / "older_report.json"
    source.write_text(json.dumps(older, ensure_ascii=False), encoding="utf-8")
    run_eval.open_session = Mock(side_effect=AssertionError("no database for re-scoring"))
    args = ["--suite", "extraction", "--from-json", str(source), "--date", "2026-11-24"]
    run_eval.main([*args, "--out", str(tmp_path / "rescored")])
    again = json.loads(
        (tmp_path / "rescored" / "2026-11-24_extraction_v99.json").read_text(encoding="utf-8")
    )
    assert again["prompt_version"] == "extraction/v99"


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


def test_gateway_usage_reports_only_content_free_statuses_and_errors() -> None:
    class ProviderError(Exception):
        code = 429

    success = make_log_entry(
        purpose=LLMPurpose.EXTRACTION,
        model_id="jev-1.14.0",
        prompt_version="extraction/v11",
        input_hash="example",
        cache_hit=False,
        latency_ms=1000,
        status=LLMCallStatus.OK,
        input_tokens=11,
        output_tokens=3,
    )
    cache_hit = success.model_copy(update={"cache_hit": True})
    failure = make_log_entry(
        purpose=LLMPurpose.EXTRACTION,
        model_id="gemini",
        prompt_version="extraction/v11",
        input_hash="example",
        cache_hit=False,
        latency_ms=1000,
        status=LLMCallStatus.RATE_LIMITED,
        error=ProviderError("private provider body"),
    )
    unclassified = failure.model_copy(update={"error": "private provider body with |"})
    usage = load_script()._gateway_usage([success, cache_hit, failure, unclassified])

    assert usage["jev-1.14.0"] == {
        "calls": 2,
        "cache_hits": 1,
        "input_tokens": 11,
        "output_tokens": 3,
        "status_counts": {"ok": 2},
        "error_types": {},
        "error_codes": {},
    }
    assert usage["gemini"]["status_counts"] == {"rate_limited": 2}
    assert usage["gemini"]["error_types"] == {"ProviderError": 1, "unclassified": 1}
    assert usage["gemini"]["error_codes"] == {"429": 1}
    assert "private provider body" not in json.dumps(usage)


def test_jev_engine_uses_reviewed_text_and_restores_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_eval = load_script()
    monkeypatch.setenv("EXTRACTION_PROVIDER", "gemini")
    monkeypatch.setenv("JEV_GEMINI_ASSIST", "false")
    monkeypatch.setenv("TYPESAFE_MODEL", "jev-1.14.0")
    run_eval.get_settings.cache_clear()
    previous_gateway = run_eval.gateway.get_gateway()
    run_eval.open_session = Mock(side_effect=AssertionError("no database was requested"))
    run_eval.current_prompt_version = lambda: "extraction/v11"
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(json.dumps({"G024": "Reviewed public text"}), encoding="utf-8")

    def extract(_session: Session, raw):
        """Isolate the runner from HTTP while checking the actual text and engine routing."""
        assert raw.raw_text == "Reviewed public text"
        assert run_eval.gateway.get_gateway() is not previous_gateway
        settings = run_eval.get_settings()
        assert settings.extraction_provider == "jev" and settings.jev_gemini_assist
        return ExtractionResult.model_validate(run_of("G024")["result"]).model_copy(
            update={
                "prompt_version": run_eval.current_prompt_version(),
                "status": ExtractionStatus.INVALID,
                "is_activity": True,
            }
        )

    run_eval.extract = Mock(side_effect=extract)
    args = [
        "--suite",
        "extraction",
        "--item",
        "G024",
        "--extraction-engine",
        "jev-assist",
        "--llm-mode",
        "real",
        "--no-database",
        "--public-inputs",
        str(reviewed),
        "--out",
        str(tmp_path),
        "--date",
        "2026-12-07",
    ]
    run_eval.main(args)  # The spec's detection recall counts a positive flag even on INVALID.
    assert run_eval.gateway.get_gateway() is previous_gateway
    run_eval.extract.assert_called_once()
    settings = run_eval.get_settings()
    assert settings.extraction_provider == "gemini" and not settings.jev_gemini_assist
    run_eval.get_settings.cache_clear()
    result = json.loads((tmp_path / "2026-12-07_extraction_v11.json").read_text(encoding="utf-8"))
    assert result["engine"] == "jev-assist"
    assert result["model"] == "jev-1.14.0" and result["regulation"] is None
    assert result["gateway_usage"] == {}
    assert result["run_stats"]["missed_activities"] == 3
    assert result["run_stats"]["materialized_true_positives"] == 0
    assert result["run_stats"]["materialized_expected"] == 1
    assert result["table"]["detection_recall"]["value"] == 1.0


@pytest.mark.parametrize(
    ("public_data", "expected_message"),
    [
        (None, "require reviewed text"),
        ({"G024": {"text": "a", "expected": {}}}, "map known golden item IDs"),
        ({"G001": "a"}, "no reviewed text for: G024"),
    ],
)
def test_real_jev_refuses_unreviewed_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], public_data, expected_message: str
) -> None:
    run_eval = load_script()
    run_eval.extract = Mock(side_effect=AssertionError("unreviewed text must not reach extraction"))
    run_eval.open_session = Mock(side_effect=AssertionError("ineligible runs need no database"))
    args = [
        "--suite",
        "extraction",
        "--item",
        "G024",
        "--extraction-engine",
        "jev",
        "--llm-mode",
        "real",
    ]
    if public_data is not None:
        path = tmp_path / "review.json"
        path.write_text(json.dumps(public_data), encoding="utf-8")
        args += ["--public-inputs", str(path)]
    assert run_eval.main(args) == 2
    assert expected_message in capsys.readouterr().err


def test_no_database_rejects_replay_without_persisted_cache() -> None:
    run_eval = load_script()
    with pytest.raises(SystemExit) as error:
        run_eval.main(["--suite", "extraction", "--no-database", "--llm-mode", "replay"])
    assert error.value.code == 2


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


# --- ĐRL suite ------------------------------------------------------------------------------

CAREER_RULE_REGULATION = RegulationDTO(
    id=UUID(int=7),
    code="TEST-DRL",
    name="Quy định mẫu",
    is_test_fixture=True,
    term_scope=TermScope.SEMESTER,
    categories=[CategoryDTO(code="C3", name="CT-XH", max_points=20.0, position=3)],
    rules=[
        RuleDTO(
            id=UUID(int=8),
            code="C3.CAREER",
            category_code="C3",
            description="Ngày hội việc làm",
            conditions=RuleConditions(
                features_any=["career_and_admission_consulting"], roles_any=["participant"]
            ),
            points_min=5.0,
            points_max=5.0,
            per_term_cap=None,
            citation="Mục III",
            source_text="...",
            specificity=1,
        )
    ],
    features=["career_and_admission_consulting"],
)

# G022 is labelled C3 ("Ngày hội việc làm My Jobs – Lần 7, năm 2025", 05/07/2025).
G022_ACTIVITY: dict[str, object] = {
    "title": "Ngày hội việc làm My Jobs – Lần 7, năm 2025",
    "summary": "Ngày hội việc làm của Khoa Sinh học – Công nghệ Sinh học.",
    "organizer": "Khoa Sinh học – Công nghệ Sinh học",
    "format": "offline",
    "location_text": None,
    "campus_code": None,
    "online_platform": None,
    "start_at": "2025-07-05T00:30:00Z",
    "start_has_time": True,
    "end_at": None,
    "sessions": [],
    "attendance_requirement": "unknown",
    "registration_url": None,
    "registration_deadline": None,
    "eligibility": {},
    "roles_offered": ["participant"],
    "required_evidence": None,
    "tags": ["career"],
    "explicit_drl": [],
    "is_past_event": True,
    "is_cancellation_notice": False,
    "year_inferred": False,
    "confidence_level": "high",
    "missing_fields": [],
    "warnings": [],
    "uncertain_fields": [],
    "needs_user_confirmation": False,
    "field_evidence": {},
}


def run_of(item_id: str, *activities: dict[str, object]) -> dict[str, object]:
    return {
        "item_id": item_id,
        "result": {
            "raw_announcement_id": str(UUID(int=1)),
            "extraction_run_id": None,
            "prompt_version": "extraction/v1",
            "status": "ok" if activities else "not_activity",
            "is_activity": bool(activities),
            "detection_reason": None,
            "activities": list(activities),
        },
    }


@pytest.fixture
def extraction_json(tmp_path: Path) -> Path:
    """An extraction report with G019 read as a non-activity and G022 extracted."""
    path = tmp_path / "2026-11-23_extraction_v1.json"
    runs = [run_of("G019"), run_of("G022", G022_ACTIVITY)]
    path.write_text(json.dumps({"runs": runs}, ensure_ascii=False), encoding="utf-8")
    return path


def run_drl(tmp_path: Path, run_eval: ModuleType, source: Path, session: Mock) -> int:
    run_eval.open_session = lambda: session
    out = tmp_path / "out"
    args = ["--suite", "drl", "--from-json", str(source), "--llm-mode", "fake"]
    return run_eval.main([*args, "--out", str(out), "--date", "2026-11-24"])


@pytest.fixture
def regulation_session(monkeypatch: pytest.MonkeyPatch) -> Mock:
    session = create_autospec(Session, instance=True)
    monkeypatch.setattr(
        regulation, "get_active_regulation", Mock(return_value=CAREER_RULE_REGULATION)
    )
    return session


def test_drl_suite_scores_the_tagged_categories(
    tmp_path: Path, fake_llm, extraction_json: Path, regulation_session: Mock
) -> None:
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        None,
        TaggerOutputLLM(
            features=["career_and_admission_consulting"],
            organizer_level=OrganizerLevel.FACULTY,
            evidence=["Ngày hội việc làm"],
        ),
    )
    run_eval = load_script()
    assert run_drl(tmp_path, run_eval, extraction_json, regulation_session) == 0
    data = json.loads((tmp_path / "out" / "2026-11-24_drl.json").read_text(encoding="utf-8"))
    by_item = {(s["item_id"], s["activity"]): s for s in data["scores"]}
    assert by_item[("G022", 0)]["predicted_codes"] == ["C3"]
    assert by_item[("G022", 0)]["contains_expected"] is True
    assert by_item[("G019", 0)]["extracted"] is False  # read as a non-activity: not scored
    assert data["metrics"]["category_present"]["numerator"] == 1
    assert data["metrics"]["category_present"]["denominator"] == 1
    from app.modules.drl import tagger as drl_tagger

    assert data["tagger_prompt"] == drl_tagger.PROMPT_VERSION and data["regulation"] == "TEST-DRL"
    report = (tmp_path / "out" / "2026-11-24_drl.md").read_text(encoding="utf-8")
    assert "TEST fixture" in report
    regulation_session.commit.assert_not_called()


def test_drl_suite_warns_when_the_tagger_falls_back(
    tmp_path: Path, fake_llm, extraction_json: Path, regulation_session: Mock
) -> None:
    run_eval = load_script()  # no fake answer registered: the tagger falls back
    assert run_drl(tmp_path, run_eval, extraction_json, regulation_session) == 0
    report = (tmp_path / "out" / "2026-11-24_drl.md").read_text(encoding="utf-8")
    assert "**Warning:**" in report and "(fallback)" in report


def test_drl_suite_needs_an_extraction_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_eval = load_script()
    run_eval.open_session = Mock(side_effect=AssertionError("not reached"))
    assert run_eval.main(["--suite", "drl", "--out", str(tmp_path)]) == 2
    assert "--from-json" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_drl_suite_without_database_or_regulation_exits_2(
    tmp_path: Path,
    fake_llm,
    extraction_json: Path,
    stub_session: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_eval = load_script()
    assert run_drl(tmp_path, run_eval, extraction_json, None) == 2  # type: ignore[arg-type]
    assert "database" in capsys.readouterr().err
    assert run_drl(tmp_path, run_eval, extraction_json, stub_session) == 2  # no regulation
    assert "regulation" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
