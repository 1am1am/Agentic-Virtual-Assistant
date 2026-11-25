"""Tests of scripts/record_llm_fixture.py (the recorder and the command line).

Owner: M3 | Layer: test
No real LLM, database or network: the source gateway is a stub.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from app.contracts.drl import TaggerOutputLLM
from app.contracts.enums import LLMPurpose, OrganizerLevel
from app.core.errors import LLMUnavailableError
from app.llm.fake import FakeLLM, FakeRequest, load_fixture_response

REPO_ROOT = Path(__file__).resolve().parents[3]
DIGEST = "a" * 64
ANSWER = TaggerOutputLLM(
    features=["career_and_admission_consulting"],
    organizer_level=OrganizerLevel.FACULTY,
    evidence=["Ngày hội việc làm"],
)


def load_script() -> ModuleType:
    path = REPO_ROOT / "scripts" / "record_llm_fixture.py"
    spec = importlib.util.spec_from_file_location("record_llm_fixture", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StubSource:
    """Stands in for the replay/real gateway: answers or raises, and records the request."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []

    def generate_structured(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(value=ANSWER)


def request() -> FakeRequest:
    return FakeRequest(
        purpose=LLMPurpose.DRL_TAGGER,
        prompt_version="drl_tagger/v1",
        system_instruction="system",
        user_content="Title: Ngày hội việc làm",
        schema_name="TaggerOutputLLM",
        input_digest=DIGEST,
    )


def test_recorder_saves_the_source_answer_under_the_fake_digest(tmp_path: Path) -> None:
    script = load_script()
    source = StubSource()
    recorder = script.Recorder("replay", tmp_path, source=source)
    assert recorder.answer(request()) == ANSWER
    saved = load_fixture_response(LLMPurpose.DRL_TAGGER, DIGEST, fixtures_dir=tmp_path)
    assert saved is not None and saved.value == ANSWER.model_dump(mode="json")
    assert recorder.saved == [tmp_path / "drl_tagger" / f"{DIGEST}.json"]
    [call] = source.calls
    assert call["schema"] is TaggerOutputLLM and call["prompt_version"] == "drl_tagger/v1"
    assert call["user_content"] == "Title: Ngày hội việc làm"


def test_recorder_keeps_nothing_when_the_source_has_no_answer(tmp_path: Path) -> None:
    script = load_script()
    recorder = script.Recorder("replay", tmp_path, source=StubSource(LLMUnavailableError()))
    with pytest.raises(LLMUnavailableError):
        recorder.answer(request())
    assert recorder.saved == [] and recorder.failed == [f"drl_tagger:{DIGEST[:12]}"]
    assert not (tmp_path / "drl_tagger").exists()


def test_recorder_registers_every_recorded_purpose(tmp_path: Path) -> None:
    script = load_script()
    FakeLLM.clear()
    try:
        script.Recorder("replay", tmp_path, source=StubSource()).register()
        answer = FakeLLM.resolve(request(), fixtures_dir=tmp_path)
        assert answer is not None and answer.source == "registered"
        assert json.loads(json.dumps(answer.value)) == ANSWER.model_dump(mode="json")
    finally:
        FakeLLM.clear()


def test_text_files_become_stable_pasted_text_announcements(tmp_path: Path) -> None:
    script = load_script()
    path = tmp_path / "a.txt"
    path.write_text("Ngày hội việc làm 21/11/2026", encoding="utf-8")
    first = script.text_raw(path, script.date(2026, 11, 20))
    again = script.text_raw(path, script.date(2026, 11, 20))
    assert first.id == again.id and first.submitted_by is None
    assert first.raw_text == "Ngày hội việc làm 21/11/2026"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ([], "give --golden, --text or --tagger-from-json"),
        (["--text", "a.txt"], "--text needs --reference-date"),
        (["--golden", "G999"], "unknown golden ids: G999"),
    ],
)
def test_command_line_is_checked(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        load_script().main(argv)
    assert message in capsys.readouterr().err
