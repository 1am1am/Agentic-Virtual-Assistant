"""Static checks of the `backup` and `restore` targets of the Makefile (T1.11).

Owner: M1 | Layer: test | Status: implemented (T1.11)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

No Docker, no database, no network: the Makefile is read as text. The behaviour itself (a dump that
round-trips, a refused file, a rollback after a failed restore) was rehearsed against PostgreSQL 16
with a stand-in for `docker compose`; the round trip on the real stack is the manual step in
docs/notes/t1-11-backup-restore.md.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MAKEFILE = ROOT / "Makefile"


def makefile_text() -> str:
    return MAKEFILE.read_text(encoding="utf-8")


def recipe(target: str) -> list[str]:
    """The recipe lines of a target, with `\\` continuations joined and the leading tab removed."""
    lines = makefile_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{target}:"))
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line.startswith("\t"):
            break
        if line.strip():
            body.append(line[1:] if line.startswith("\t") else line)
    joined: list[str] = []
    carry = ""
    for line in body:
        if line.endswith("\\"):
            carry += line[:-1].strip() + " "
        else:
            joined.append((carry + line.strip()).strip())
            carry = ""
    return joined


def index_of(lines: list[str], fragment: str) -> int:
    return next(i for i, line in enumerate(lines) if fragment in line)


def test_both_targets_exist_and_are_phony() -> None:
    text = makefile_text()
    phony = next(line for line in text.splitlines() if line.startswith(".PHONY"))
    for target in ("backup", "restore"):
        assert re.search(rf"^{target}:", text, re.MULTILINE)
        assert target in phony.split()


def test_every_recipe_line_starts_with_a_tab() -> None:
    """Make rejects space-indented recipes; a continuation line must also begin with a tab."""
    for number, line in enumerate(makefile_text().splitlines(), start=1):
        if line.startswith(" ") and line.strip():
            pytest.fail(f"Makefile line {number} starts with spaces, not a tab")


def test_the_dump_name_is_computed_once_per_run() -> None:
    text = makefile_text()
    assert re.search(r"^DUMP_FILE\s*:=", text, re.MULTILINE)  # `:=` evaluates `date` once
    assert "$(DUMP_DIR)/$(DUMP_FILE)" in " ".join(recipe("backup"))


def test_the_dump_check_looks_for_the_users_table() -> None:
    check = next(line for line in makefile_text().splitlines() if line.startswith("DUMP_CHECK"))
    assert "pg_restore -l DUMPPATH" in check
    assert "TABLE DATA public users" in check


def test_backup_checks_the_dump_before_copying_it_out_and_cleans_up_on_failure() -> None:
    lines = recipe("backup")
    assert index_of(lines, "pg_dump") < index_of(lines, "$(DUMP_CHECK)")
    assert index_of(lines, "$(DUMP_CHECK)") < index_of(lines, " cp db:")
    check_line = lines[index_of(lines, "$(DUMP_CHECK)")]
    assert "rm -f /tmp/campusquest.dump" in check_line and "exit 1" in check_line
    assert any(line.startswith("@test -s $(DUMP_DIR)/$(DUMP_FILE)") for line in lines)


def test_restore_validates_the_argument_and_the_file_before_touching_the_database() -> None:
    lines = recipe("restore")
    for fragment in ('test -n "$(FILE)"', 'test -f "$(FILE)"', 'test -s "$(FILE)"'):
        assert index_of(lines, fragment) < index_of(lines, "stop app")
    assert index_of(lines, "$(DUMP_CHECK)") < index_of(lines, "stop app")
    assert index_of(lines, "stop app") < index_of(lines, "--clean")


def test_restore_runs_in_one_transaction_and_reports_the_rollback() -> None:
    lines = recipe("restore")
    command = lines[index_of(lines, "--clean")]
    for flag in ("--clean", "--if-exists", "--no-owner", "--single-transaction"):
        assert flag in command
    assert "--exit-on-error" not in command  # implied by --single-transaction
    assert "rolled back" in command and "exit 1" in command


def test_restore_removes_its_temp_file_on_every_path_and_prints_the_row_counts() -> None:
    lines = recipe("restore")
    assert sum("rm -f /tmp/restore.dump" in line for line in lines) == 3
    assert any("psql" in line and "$(VERIFY_SQL)" in line for line in lines)


def test_the_verification_query_prints_counts_and_the_migration_only() -> None:
    sql = next(
        line for line in makefile_text().splitlines() if line.startswith("VERIFY_SQL")
    ).lower()
    for wanted in ("count(*) from users", "count(*) from activities", "alembic_version"):
        assert wanted in sql
    for personal in ("email", "password", "token", "display_name", "raw_text"):
        assert personal not in sql


def test_the_makefile_holds_no_secret_value() -> None:
    pattern = re.compile(r"^\s*[A-Za-z_]*(PASSWORD|SECRET|KEY|TOKEN)[A-Za-z_]*\s*[:?+]?=\s*\S")
    offenders = [line for line in makefile_text().splitlines() if pattern.match(line)]
    assert offenders == []


def test_dumps_are_kept_out_of_git() -> None:
    gitignore = ROOT / ".gitignore"
    if not gitignore.exists():
        pytest.skip("no .gitignore in this checkout")
    entries = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines()}
    assert entries & {"backups/", "/backups/", "backups", "/backups", "*.dump"}
