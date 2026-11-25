"""Every text-file read/write names its encoding (Windows defaults to cp1252, not UTF-8).

Owner: M1 (added after 867 test errors on a Windows laptop: ``Path.read_text()`` hit "Đ" in
data/vocab/activity_fields.yaml) | Layer: test
AST scan, no database or network. Flags ``Path.read_text()`` / ``Path.write_text()`` and the builtin
``open()`` in text mode without ``encoding=``. Binary modes (``"rb"``, ``"wb"``) are fine.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTS = ("app", "tests", "scripts", "alembic")


def calls_without_encoding(source: str) -> list[tuple[int, str]]:
    """(line, function) of text I/O calls that do not pass ``encoding``.

    >>> calls_without_encoding("p.read_text()")
    [(1, 'read_text')]
    >>> calls_without_encoding("p.read_text(encoding='utf-8'); open(f, 'rb')")
    []
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in {"read_text", "write_text"}:
            found.append((node.lineno, func.attr))
        elif isinstance(func, ast.Name) and func.id == "open":
            mode = node.args[1] if len(node.args) > 1 else None
            mode = next((k.value for k in node.keywords if k.arg == "mode"), mode)
            binary = isinstance(mode, ast.Constant) and "b" in str(mode.value)
            if not binary:
                found.append((node.lineno, "open"))
    return found


def test_scanner_flags_and_accepts_the_right_calls() -> None:
    assert calls_without_encoding("open('a')") == [(1, "open")]
    assert calls_without_encoding("open('a', 'w')") == [(1, "open")]
    assert calls_without_encoding("open('a', 'rb')") == []
    assert calls_without_encoding("open('a', encoding='utf-8')") == []
    assert calls_without_encoding("p.write_text('x')") == [(1, "write_text")]


def test_no_text_io_without_an_explicit_encoding() -> None:
    offenders: list[str] = []
    for root in ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for line, name in calls_without_encoding(source):
                offenders.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{line} {name}()")
    assert offenders == [], "add encoding='utf-8' to: " + ", ".join(offenders)
