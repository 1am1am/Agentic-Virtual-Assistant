"""Layering and import rules of app/ (docs/handoff/Module_IO_Rules.md §1-§2, §17).

Owner: M3 | Layer: test
Rules checked by an AST scan of every file under app/ (standard library only):
- IO-02 / IO-14: code outside a module imports only that module's entry file (`service.py`, or
  `drl/regulation.py`, or `quality/guardrails.py`) and `app/contracts/*`; never its private files,
  `handlers.py`, `jobs.py` or `web.py`.
- IO-05 / §2.2: a module calls only the modules listed for it in §2.2 (all of them lower layers).
- IO-13: M4's drl files never import M5's drl files.
- IO-15: `app/core`, `app/llm` and `app/contracts` never import `app/modules/*`.
- IO-17: no imports inside function bodies (lazy imports that hide a cycle).

`app/main.py` and `app/jobs.py` are the composition root (IO-15) and may import handlers, jobs
and web routers. Scripts and tests are edge code and are not scanned.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "app"

# drl package (IO-13): M4 owns these files (layer L1), M5 owns the rest (layer L4).
DRL_REGULATION_FILES = frozenset({"regulation", "regulation_loader", "retrieval"})

# Entry file that OTHER units may import (IO-02).
ENTRY = {
    "quality": "guardrails",
    "drl.regulation": "regulation",
}
DEFAULT_ENTRY = "service"
COMPOSITION_ENTRIES = frozenset({"handlers", "jobs", "web"})  # only app/main.py, app/jobs.py

# §2.2 allowed service-to-service calls, by unit. L0 (contracts, core, llm, config, db) is open to
# every unit and is not listed here.
ALLOWED: dict[str, frozenset[str]] = {
    "quality": frozenset(),
    "drl.regulation": frozenset(),
    "notifications": frozenset(),
    "extraction": frozenset({"quality", "drl.regulation"}),
    "calendar": frozenset(),
    "discord": frozenset({"catalog", "notifications", "tracker"}),
    "catalog": frozenset({"quality"}),
    "drl.service": frozenset({"quality", "drl.regulation", "catalog"}),
    "moderation": frozenset({"catalog", "notifications"}),
    "profile": frozenset({"calendar", "catalog"}),
    "tracker": frozenset({"catalog", "drl.service", "notifications", "profile", "calendar"}),
    "ingestion": frozenset(
        {"extraction", "catalog", "moderation", "notifications", "quality", "verification"}
    ),
    "verification": frozenset(
        {"extraction", "catalog", "moderation", "notifications", "quality", "ingestion"}
    ),
    "recommendation": frozenset(
        {
            "catalog",
            "drl.service",
            "drl.regulation",
            "profile",
            "tracker",
            "calendar",
            "verification",
        }
    ),
}
# IO-02 / IO-04: ORM model file (app/models/<file>.py) → units that may import it (owners, doc 02 §2).
MODEL_OWNERS: dict[str, frozenset[str]] = {
    "calendar": frozenset({"calendar"}),
    "catalog": frozenset({"catalog"}),
    "discord": frozenset({"discord"}),
    "drl_eval": frozenset({"drl.service"}),
    "extraction": frozenset({"extraction"}),
    "ingestion": frozenset({"ingestion", "verification", "moderation"}),  # M9 owns all three
    "notifications": frozenset({"notifications"}),
    "platform": frozenset(),  # M1 tables: app/core only
    "profile": frozenset({"profile", "tracker"}),  # M8 owns both (IO-04)
    "recommendation": frozenset({"recommendation"}),
    "regulation": frozenset({"drl.regulation"}),
    "tracker": frozenset({"tracker", "profile"}),
    "verification": frozenset({"verification", "ingestion"}),
}


@dataclass(frozen=True)
class Import:
    path: Path
    line: int
    module: str  # dotted, absolute
    in_function: bool


def _module_name(path: Path) -> str:
    return ".".join(path.relative_to(REPO_ROOT).with_suffix("").parts)


def _imports(path: Path) -> list[Import]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[Import] = []

    def visit(node: ast.AST, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            nested = in_function or isinstance(
                child, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
            )
            if isinstance(child, ast.Import):
                found.extend(
                    Import(path, child.lineno, alias.name, in_function) for alias in child.names
                )
            elif isinstance(child, ast.ImportFrom):
                base = child.module or ""
                if child.level:  # relative import → absolute
                    package = _module_name(path).split(".")[: -child.level]
                    base = ".".join([*package, base] if base else package)
                found.append(Import(path, child.lineno, base, in_function))
                # `from app.modules.x import service` names the file in the alias
                found.extend(
                    Import(path, child.lineno, f"{base}.{alias.name}", in_function)
                    for alias in child.names
                    if base.startswith("app.modules.") and base.count(".") == 2
                )
            visit(child, nested)

    visit(tree, False)
    return found


def unit_of(module: str) -> tuple[str, str] | None:
    """(unit, file) of a dotted app module; None outside app/modules.

    >>> unit_of("app.modules.drl.rules_engine"), unit_of("app.modules.drl.regulation")
    (('drl.service', 'rules_engine'), ('drl.regulation', 'regulation'))
    """
    parts = module.split(".")
    if len(parts) < 3 or parts[:2] != ["app", "modules"]:
        return None
    package = parts[2]
    file = parts[3] if len(parts) > 3 else "__init__"
    if package == "drl":
        return ("drl.regulation" if file in DRL_REGULATION_FILES else "drl.service"), file
    return package, file


def _app_files() -> list[Path]:
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def layering_violations(files: list[Path]) -> list[str]:
    """Every rule violation in `files`, as "path:line: rule: detail"."""
    problems: list[str] = []
    for path in files:
        rel = path.relative_to(REPO_ROOT)
        source = unit_of(_module_name(path))
        top = rel.parts[1] if len(rel.parts) > 1 else ""
        composition_root = rel.as_posix() in {"app/main.py", "app/jobs.py"}
        source_is_web = source is not None and source[1] == "web"
        for imp in _imports(path):
            where = f"{rel}:{imp.line}"
            if imp.in_function and imp.module.startswith("app."):
                problems.append(f"{where}: IO-17: import of {imp.module} inside a function")
            model = imp.module.split(".")
            if source is not None and model[:2] == ["app", "models"] and len(model) > 2:
                owners = MODEL_OWNERS.get(model[2])
                if owners is not None and source[0] not in owners:
                    problems.append(f"{where}: IO-02: {source[0]} imports ORM models {imp.module}")
                continue
            target = unit_of(imp.module)
            if target is None:
                continue
            target_unit, target_file = target
            if top in {"core", "llm", "contracts"}:
                problems.append(f"{where}: IO-15: app/{top} imports {imp.module}")
                continue
            if target_file == "__init__":
                continue  # `from app.modules.x import service` is checked through the alias
            if source is not None and source[0] == target_unit:
                continue  # inside one unit everything is allowed
            if (
                source is not None
                and source[0] == "drl.regulation"
                and target_unit == "drl.service"
            ):
                problems.append(f"{where}: IO-13: M4 drl file imports M5 file {imp.module}")
                continue
            entry = ENTRY.get(target_unit, DEFAULT_ENTRY)
            if target_file in COMPOSITION_ENTRIES:
                if not composition_root:
                    problems.append(f"{where}: IO-02: imports {imp.module} (only app/main.py may)")
                continue
            if target_file != entry:
                problems.append(f"{where}: IO-02: imports private file {imp.module}")
                continue
            if composition_root or source_is_web or source is None:
                continue  # edge code may call any entry file (IO-14)
            if target_unit not in ALLOWED.get(source[0], frozenset()):
                problems.append(f"{where}: IO-05: {source[0]} may not call {target_unit} (§2.2)")
    return problems


def test_app_follows_the_layering_rules() -> None:
    problems = layering_violations(_app_files())
    assert problems == [], "Layering violations:\n" + "\n".join(problems)


# --- the scanner itself (planted violations) ---------------------------------------------


def _plant(tmp_path: Path, relative: str, code: str) -> list[str]:
    """Scan one synthetic file placed at `relative` inside a copy of the repo layout."""
    path = REPO_ROOT / relative
    fake = tmp_path / relative
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text(code, encoding="utf-8")
    # scan the fake file as if it lived at `path`
    original = Path.read_text

    def read(self: Path, *args: object, **kwargs: object) -> str:
        return code if self == path else original(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "read_text", read)
        return layering_violations([path])


@pytest.mark.parametrize(
    ("relative", "code", "rule"),
    [
        ("app/modules/tracker/fake.py", "from app.modules.catalog import dedup\n", "IO-02"),
        ("app/modules/tracker/fake.py", "from app.models.catalog import Activity\n", "IO-02"),
        ("app/modules/tracker/fake.py", "from app.modules.drl import handlers\n", "IO-02"),
        (
            "app/modules/catalog/fake.py",
            "from app.modules.recommendation import service\n",
            "IO-05",
        ),
        ("app/modules/extraction/fake.py", "from app.modules.catalog.service import x\n", "IO-05"),
        (
            "app/modules/drl/regulation_loader.py",
            "from app.modules.drl import rules_engine\n",
            "IO-13",
        ),
        ("app/core/fake.py", "from app.modules.catalog import service\n", "IO-15"),
        (
            "app/modules/tracker/fake.py",
            "def f():\n    from app.modules.catalog import service\n",
            "IO-17",
        ),
    ],
)
def test_scanner_reports_planted_violations(
    tmp_path: Path, relative: str, code: str, rule: str
) -> None:
    problems = _plant(tmp_path, relative, code)
    assert any(f": {rule}:" in p for p in problems), problems


@pytest.mark.parametrize(
    ("relative", "code"),
    [
        ("app/modules/tracker/fake.py", "from app.modules.catalog import service\n"),
        ("app/modules/tracker/fake.py", "from app.modules.catalog.service import get_activity\n"),
        (
            "app/modules/extraction/fake.py",
            "from app.modules.quality.guardrails import wrap_untrusted\n",
        ),
        ("app/modules/drl/rules_engine.py", "from app.modules.drl import regulation\n"),
        ("app/modules/catalog/fake.py", "from app.modules.catalog import dedup\n"),
        ("app/modules/catalog/web.py", "from app.modules.drl import service\n"),
        ("app/main.py", "from app.modules.drl import handlers\n"),
        ("app/modules/tracker/fake.py", "from app.contracts.activity import ActivityDTO\n"),
        ("app/modules/tracker/fake.py", "from app.models.profile import BusySlot\n"),
        ("app/modules/catalog/fake.py", "from app.models.base import Base\n"),
    ],
)
def test_scanner_accepts_allowed_imports(tmp_path: Path, relative: str, code: str) -> None:
    assert _plant(tmp_path, relative, code) == []
