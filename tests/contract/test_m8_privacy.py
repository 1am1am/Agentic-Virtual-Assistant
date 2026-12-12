"""Profile, busy-slot and calendar data never reach an LLM (M08 §11, spec "personal data").

Owner: M8 | Layer: test
An AST scan of the code that handles personal data. Only ``profile/timetable.py`` may import
``app.llm`` (P1: the text the student pastes, with a warning, not stored); the other files of
profile, tracker and calendar must not import the LLM package at all.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP_MODULES = Path(__file__).resolve().parents[2] / "app" / "modules"
PERSONAL_PACKAGES = ("profile", "tracker", "calendar")
ALLOWED = {Path("profile") / "timetable.py"}


def _files() -> list[Path]:
    found: list[Path] = []
    for package in PERSONAL_PACKAGES:
        found.extend(sorted((APP_MODULES / package).rglob("*.py")))
    return found


def _imports_llm(path: Path) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            hits += [a.name for a in node.names if a.name.split(".")[:2] == ["app", "llm"]]
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.split(".")[:2] == ["app", "llm"]
        ):
            hits.append(node.module)
    return hits


def test_the_scan_finds_the_personal_data_files() -> None:
    names = {f.relative_to(APP_MODULES).as_posix() for f in _files()}
    assert "profile/service.py" in names
    assert "tracker/service.py" in names
    assert "calendar/service.py" in names


@pytest.mark.parametrize("path", _files(), ids=lambda p: p.relative_to(APP_MODULES).as_posix())
def test_personal_data_code_does_not_import_the_llm(path: Path) -> None:
    if path.relative_to(APP_MODULES) in ALLOWED:
        pytest.skip("P1 timetable parsing: only the pasted text may go to the LLM")
    assert _imports_llm(path) == []
