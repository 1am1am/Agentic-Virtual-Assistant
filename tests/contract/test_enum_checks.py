"""Database CHECK lists equal the contract enums (IO-38; docs/handoff/Module_IO_Rules.md §17).

Owner: M3 | Layer: test
The ORM models build every enum CHECK from the enum itself (`enum_check`, app/models/base.py), so
the risk is the Alembic migrations, which spell the values out by hand. This test reads the
migrations statically (AST, no database) and compares every `<column> IN (...)` CHECK with the
model's, by constraint name. A later migration may replace a CHECK with
`op.create_check_constraint` after `op.drop_constraint(..., type_="check")`; the last definition
in revision-file order wins.
"""

import ast
import re
from pathlib import Path

from app.models import Base

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS = REPO_ROOT / "alembic" / "versions"
IN_LIST = re.compile(r"^\s*(\w+)\s+IN\s*\((.*)\)\s*$", re.DOTALL)


def in_values(sql: str) -> tuple[str, ...] | None:
    """Literals of a `<column> IN ('a', 'b')` CHECK, or None for any other CHECK.

    >>> in_values("status IN ('ok', 'failed')"), in_values("points >= 0")
    (('ok', 'failed'), None)
    """
    match = IN_LIST.match(sql)
    return tuple(re.findall(r"'([^']*)'", match.group(2))) if match else None


def _full_name(table: str, name: str) -> str:
    return name if name.startswith("ck_") else f"ck_{table}_{name}"


def model_checks() -> dict[str, tuple[str, ...]]:
    """Enum CHECKs of the ORM models: full constraint name → values."""
    checks = {}
    for table in Base.metadata.sorted_tables:
        for constraint in table.constraints:
            sqltext = getattr(constraint, "sqltext", None)
            values = in_values(str(sqltext)) if sqltext is not None else None
            if values is not None:
                checks[_full_name(table.name, str(constraint.name))] = values
    return checks


def _string(node: ast.AST | None) -> str | None:
    """A str constant, or `op.f("...")` around one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "f" and node.args:
        return _string(node.args[0])
    return None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def migration_checks(sources: list[str]) -> dict[str, tuple[str, ...]]:
    """Enum CHECKs after applying every migration source in order: full name → values."""
    checks: dict[str, tuple[str, ...]] = {}
    for source in sources:
        tree = ast.parse(source)
        upgrade_fn = next(
            (
                stmt
                for stmt in tree.body
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "upgrade"
            ),
            None,
        )
        root: ast.AST = upgrade_fn if upgrade_fn is not None else tree
        for node in ast.walk(root):
            if not isinstance(node, ast.Call):
                continue
            func = getattr(node.func, "attr", getattr(node.func, "id", None))
            if func == "CheckConstraint" and node.args:
                sql, name = _string(node.args[0]), _string(_keyword(node, "name"))
                values = in_values(sql) if sql else None
                if values is not None and name:
                    checks[name] = values
            elif func == "create_check_constraint" and len(node.args) >= 3:
                name, table, sql = (_string(a) for a in node.args[:3])
                values = in_values(sql) if sql else None
                if values is not None and name and table:
                    checks[_full_name(table, name)] = values
            elif (
                func == "drop_constraint"
                and len(node.args) >= 2
                and _string(_keyword(node, "type_")) == "check"
            ):
                name, table = _string(node.args[0]), _string(node.args[1])
                if name and table:
                    checks.pop(_full_name(table, name), None)
    return checks


def differences(
    models: dict[str, tuple[str, ...]], migrations: dict[str, tuple[str, ...]]
) -> list[str]:
    """Human-readable differences between the two CHECK maps (empty = in sync)."""
    problems = []
    for name in sorted(models.keys() | migrations.keys()):
        if name not in migrations:
            problems.append(f"{name}: in the models but in no migration")
        elif name not in models:
            problems.append(f"{name}: in a migration but not in the models")
        elif set(models[name]) != set(migrations[name]):
            missing = sorted(set(models[name]) - set(migrations[name]))
            extra = sorted(set(migrations[name]) - set(models[name]))
            problems.append(f"{name}: migration lacks {missing}, has extra {extra}")
    return problems


def test_migration_enum_checks_equal_the_models() -> None:
    sources = [p.read_text(encoding="utf-8") for p in sorted(VERSIONS.glob("*.py"))]
    problems = differences(model_checks(), migration_checks(sources))
    assert problems == [], "Enum CHECK drift (add a migration):\n" + "\n".join(problems)


def test_models_have_enum_checks() -> None:
    checks = model_checks()
    assert "ck_activities_status_valid" in checks
    assert len(checks) >= 30


# --- the comparison itself -----------------------------------------------------------------

MIGRATION = """
op.create_table("t", sa.CheckConstraint("status IN ('a', 'b')", name=op.f("ck_t_status_valid")))
"""


def test_drift_is_reported() -> None:
    migrations = migration_checks([MIGRATION])
    assert differences({"ck_t_status_valid": ("a", "b", "c")}, migrations) == [
        "ck_t_status_valid: migration lacks ['c'], has extra []"
    ]
    assert differences({}, migrations) == [
        "ck_t_status_valid: in a migration but not in the models"
    ]
    assert differences({"ck_t_kind_valid": ("x",)}, {}) == [
        "ck_t_kind_valid: in the models but in no migration"
    ]


def test_later_migration_replaces_a_check() -> None:
    later = """
op.drop_constraint("ck_t_status_valid", "t", type_="check")
op.create_check_constraint("status_valid", "t", "status IN ('a', 'b', 'c')")
"""
    migrations = migration_checks([MIGRATION, later])
    assert migrations == {"ck_t_status_valid": ("a", "b", "c")}
    assert differences({"ck_t_status_valid": ("a", "b", "c")}, migrations) == []
