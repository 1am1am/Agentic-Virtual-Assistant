"""IO-32: only app/core/timeutil.py may read the system clock. AST scan of app/; no database needed."""

import ast
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[3] / "app"
ALLOWED = {APP_DIR / "core" / "timeutil.py"}
_CLOCK_METHODS = {"now", "utcnow", "today"}
_CLASS_NAMES = {"datetime", "date"}


def find_clock_calls(source: str) -> list[int]:
    """Return the line numbers of datetime.now()/utcnow()/today() style calls in ``source``."""
    tree = ast.parse(source)
    class_aliases = set(_CLASS_NAMES)
    module_aliases = {"datetime"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            class_aliases |= {a.asname or a.name for a in node.names if a.name in _CLASS_NAMES}
        elif isinstance(node, ast.Import):
            module_aliases |= {a.asname or a.name for a in node.names if a.name == "datetime"}
    lines: list[int] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _CLOCK_METHODS:
            continue
        target = node.func.value
        direct = isinstance(target, ast.Name) and target.id in class_aliases
        via_module = (
            isinstance(target, ast.Attribute)
            and target.attr in _CLASS_NAMES
            and isinstance(target.value, ast.Name)
            and target.value.id in module_aliases
        )
        if direct or via_module:
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import datetime\nx = datetime.now()\n",
        "from datetime import datetime\nx = datetime.utcnow()\n",
        "from datetime import date\nx = date.today()\n",
        "import datetime\nx = datetime.datetime.now()\n",
        "import datetime as dt\nx = dt.datetime.utcnow()\n",
        "from datetime import datetime as dt\nx = dt.now()\n",
    ],
)
def test_detector_finds_clock_reads(source: str) -> None:
    assert find_clock_calls(source) == [2]


@pytest.mark.parametrize(
    "source",
    [
        "from app.core import timeutil\nx = timeutil.now()\n",
        "from sqlalchemy import func\nx = func.now()\n",
        "from datetime import datetime, UTC\nx = datetime(2026, 1, 1, tzinfo=UTC)\n",
        "from datetime import datetime\nx = datetime.fromisoformat('2026-01-01T00:00:00+00:00')\n",
    ],
)
def test_detector_ignores_other_calls(source: str) -> None:
    assert find_clock_calls(source) == []


def test_only_timeutil_reads_the_system_clock() -> None:
    offenders = {
        f"{path.relative_to(APP_DIR.parent).as_posix()}:{line}"
        for path in APP_DIR.rglob("*.py")
        if path not in ALLOWED
        for line in find_clock_calls(path.read_text(encoding="utf-8"))
    }
    assert not offenders, f"use app.core.timeutil.now() instead: {sorted(offenders)}"
