"""Public signatures of the entry files match the snapshot (IO-01, IO-12; Module_IO_Rules.md §17).

Owner: M3 | Layer: test
Entry files scanned: every module's `service.py` and `jobs.py`, `drl/regulation.py`,
`quality/guardrails.py` and `app/llm/gateway.py`. A public function is one defined in that file
whose name does not start with "_".

A change to a frozen signature must go through the contract change process (docs/03 §10). After
the change is approved, refresh the snapshot and commit it; CODEOWNERS sends the file to M1:

    UPDATE_SIGNATURES=1 uv run pytest tests/contract/test_signatures.py
"""

import importlib
import inspect
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = Path(__file__).with_name("signatures.txt")
HEADER = "# Public entry-file signatures (tests/contract/test_signatures.py). Approval: M1.\n"


def entry_modules() -> list[str]:
    modules = REPO_ROOT / "app" / "modules"
    names = [
        f"app.modules.{path.parent.name}.{path.stem}"
        for path in sorted(modules.glob("*/*.py"))
        if path.stem in {"service", "jobs"}
    ]
    names += ["app.modules.drl.regulation", "app.modules.quality.guardrails", "app.llm.gateway"]
    return sorted(names)


def signature_lines(module_names: list[str]) -> list[str]:
    """One "module.function(signature)" line per public function, sorted."""
    lines = []
    for name in module_names:
        module = importlib.import_module(name)
        for attr, obj in vars(module).items():
            if attr.startswith("_") or not inspect.isfunction(obj) or obj.__module__ != name:
                continue
            lines.append(f"{name}.{attr}{inspect.signature(obj)}")
    return sorted(lines)


def snapshot_text() -> str:
    return HEADER + "\n".join(signature_lines(entry_modules())) + "\n"


def test_signatures_match_the_snapshot() -> None:
    current = snapshot_text()
    if os.environ.get("UPDATE_SIGNATURES") == "1":
        SNAPSHOT.write_text(current, encoding="utf-8")
        pytest.skip("signatures.txt rewritten; review the diff and commit it with M1's approval")
    expected = SNAPSHOT.read_text(encoding="utf-8")
    old, new = set(expected.splitlines()), set(current.splitlines())
    changes = [f"- {line}" for line in sorted(old - new)] + [
        f"+ {line}" for line in sorted(new - old)
    ]
    assert current == expected, (
        "Public signatures changed (contract change process, docs/03 §10):\n" + "\n".join(changes)
    )


def test_snapshot_covers_the_frozen_guardrails() -> None:
    lines = SNAPSHOT.read_text(encoding="utf-8").splitlines()
    assert "app.modules.quality.guardrails.wrap_untrusted(text: str) -> str" in lines, (
        "the M3 guardrails are part of the frozen contract (docs/03 §4.12)"
    )


def test_private_and_imported_names_are_left_out() -> None:
    lines = signature_lines(["app.modules.quality.guardrails"])
    assert not any("._" in line.split("(")[0] for line in lines)
    assert not any(".fuzz" in line for line in lines)  # imported, not defined there
