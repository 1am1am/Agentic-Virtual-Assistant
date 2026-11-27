"""Prompt registry check on the repository (QA-03, T3.9): CI fails on an unevaluated prompt change.

Owner: M3 | Layer: test
Rules: app/modules/quality/prompt_registry.py; registry: reports/eval/prompt_registry.yaml;
AGENTS.md §4.9 (a prompt change needs a new version file and an evaluation report).
docs/modules/M03 §10 names this file tests/test_prompt_registry.py; it lives in tests/contract/
because M03 §12 lets M3 edit tests/contract/** and not the tests/ root.
"""

from app.modules.quality.prompt_registry import check_repository, load_registry, prompt_files


def test_every_prompt_is_registered_unchanged_and_evaluated() -> None:
    problems = check_repository()
    assert problems == [], "QA-03 prompt registry:\n- " + "\n- ".join(problems)


def test_registry_covers_the_prompt_files() -> None:
    """A sanity check that the scan finds the prompts (an empty scan would pass silently)."""
    files = prompt_files()
    assert "extraction/v1" in files and "drl_tagger/v1" in files
    assert set(load_registry()) == set(files)
