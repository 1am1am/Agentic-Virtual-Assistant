"""Unit tests for the prompt registry rules (QA-03, T3.9).

Owner: M3 | Layer: test
Rules: app/modules/quality/prompt_registry.py. No LLM, database or network.
"""

import doctest
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.modules.quality import prompt_registry
from app.modules.quality.prompt_registry import (
    RegistryEntry,
    check_repository,
    prompt_files,
    prompt_sections_hash,
    registry_problems,
    versions_used,
)

V1 = "---\npurpose: extraction\nversion: extraction/v1\n---\n## system\nS\n## user\n{content}\n"
REPORT = "reports/eval/2026-11-23_extraction_v1.md"
REPORTS = {REPORT: "Prompt `extraction/v1` · items 44"}


def entry(
    text: str = V1, evaluation: str | None = REPORT, waiver: str | None = None
) -> RegistryEntry:
    return RegistryEntry(sha256=prompt_sections_hash(text), evaluation=evaluation, waiver=waiver)


def problems(
    registry: dict[str, RegistryEntry],
    files: dict[str, str] | None = None,
    used: dict[str, list[str]] | None = None,
) -> list[str]:
    return registry_problems(
        registry,
        {"extraction/v1": V1} if files is None else files,
        used or {},
        REPORTS.get,
    )


def test_doctests_pass() -> None:
    failures, _ = doctest.testmod(prompt_registry)
    assert failures == 0


def test_registered_unchanged_evaluated_prompt_passes() -> None:
    assert problems({"extraction/v1": entry()}, used={"extraction/v1": ["a.py:1"]}) == []


def test_edited_prompt_fails_and_asks_for_a_new_version() -> None:
    edited = V1.replace("## system\nS", "## system\nS, now stricter")
    [message] = problems({"extraction/v1": entry()}, files={"extraction/v1": edited})
    assert "changed after registration" in message
    assert "prompts/extraction/v2.md" in message
    assert prompt_sections_hash(edited) in message  # the new hash is printed


def test_front_matter_edit_is_not_a_prompt_change() -> None:
    notes = V1.replace("version: extraction/v1\n", "version: extraction/v1\nmodel_notes: x\n")
    assert problems({"extraction/v1": entry()}, files={"extraction/v1": notes}) == []


def test_unregistered_prompt_file_fails() -> None:
    v2 = V1.replace("extraction/v1", "extraction/v2")
    [message] = problems(
        {"extraction/v1": entry()}, files={"extraction/v1": V1, "extraction/v2": v2}
    )
    assert message.startswith("extraction/v2: prompts/extraction/v2.md is not in")
    assert prompt_sections_hash(v2) in message


def test_code_using_an_unregistered_version_fails() -> None:
    found = problems({"extraction/v1": entry()}, used={"extraction/v2": ["prompt.py:16"]})
    assert found == [
        "extraction/v2: used in prompt.py:16 but not registered: a prompt version needs an "
        "evaluation report before the code uses it (QA-03)."
    ]


def test_registered_file_that_is_gone_fails() -> None:
    assert problems({"extraction/v1": entry()}, files={}) == [
        "extraction/v1: registered, but the prompt file does not exist."
    ]


def test_missing_report_or_report_of_another_version_fails() -> None:
    missing = problems({"extraction/v1": entry(evaluation="reports/eval/nothing.md")})
    assert missing == ["extraction/v1: evaluation report reports/eval/nothing.md does not exist."]
    other = registry_problems(
        {"extraction/v1": entry()},
        {"extraction/v1": V1},
        {},
        {REPORT: "Prompt `extraction/v2`"}.get,
    )
    assert "does not name extraction/v1" in other[0]


def test_waiver_replaces_the_report_for_a_draft() -> None:
    assert problems({"extraction/v1": entry(evaluation=None, waiver="P1 draft, not used")}) == []


@pytest.mark.parametrize(
    ("evaluation", "waiver"), [(None, None), (REPORT, "both given")], ids=["neither", "both"]
)
def test_entry_needs_exactly_one_of_evaluation_or_waiver(
    evaluation: str | None, waiver: str | None
) -> None:
    with pytest.raises(ValidationError):
        RegistryEntry(sha256="0" * 64, evaluation=evaluation, waiver=waiver)


def test_entry_hash_must_be_sha256_hex() -> None:
    with pytest.raises(ValidationError):
        RegistryEntry(sha256="abc", evaluation=REPORT)


def test_versions_used_ignores_comments_and_doctests() -> None:
    code = (
        'PROMPT_VERSION: str = "extraction/v1"\n'
        '    generate_text(prompt_version="change_summary/v1",\n'
        '    # prompt_version="timetable/v1"\n'
        '    >>> f(prompt_version="extraction/v9")\n'
    )
    assert versions_used([("m.py", code)]) == {
        "extraction/v1": ["m.py:1"],
        "change_summary/v1": ["m.py:2"],
    }


def test_prompt_files_ignores_results_files(tmp_path: Path) -> None:
    (tmp_path / "extraction").mkdir()
    (tmp_path / "extraction" / "v1.md").write_text(V1, encoding="utf-8")
    (tmp_path / "extraction" / "RESULTS.md").write_text("| v1 |", encoding="utf-8")
    assert list(prompt_files(tmp_path)) == ["extraction/v1"]


def test_check_repository_on_a_small_repo(tmp_path: Path) -> None:
    """End to end on a temporary repository: an edit of the registered prompt is reported."""
    (tmp_path / "prompts" / "extraction").mkdir(parents=True)
    (tmp_path / "reports" / "eval").mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (tmp_path / "scripts").mkdir()
    prompt = tmp_path / "prompts" / "extraction" / "v1.md"
    prompt.write_text(V1, encoding="utf-8")
    (tmp_path / REPORT).write_text(REPORTS[REPORT], encoding="utf-8")
    code = 'PROMPT_VERSION = "extraction/v1"\n'
    (tmp_path / "app" / "prompt.py").write_text(code, encoding="utf-8")
    (tmp_path / "reports" / "eval" / "prompt_registry.yaml").write_text(
        f"prompts:\n  extraction/v1:\n    sha256: {prompt_sections_hash(V1)}\n"
        f"    evaluation: {REPORT}\n",
        encoding="utf-8",
    )
    assert check_repository(tmp_path) == []
    prompt.write_text(V1.replace("S\n", "S2\n"), encoding="utf-8")
    assert "changed after registration" in check_repository(tmp_path)[0]
