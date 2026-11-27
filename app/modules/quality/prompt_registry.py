"""Prompt registry check (QA-03, T3.9): an evaluated prompt never changes silently.

Owner: M3 | Layer: L1 | Status: implemented (T3.9)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §2 (P1); spec QA-03; AGENTS.md §4.9.

`reports/eval/prompt_registry.yaml` lists every `prompts/<purpose>/vN.md` with the sha256 of its
sections (`## system` and `## user`; the front matter is not hashed, so fixing `model_notes` is
not a prompt change) and the evaluation report of that version, or a written waiver for a draft
that is not evaluated yet. `tests/contract/test_prompt_registry.py` fails CI when:

- a prompt file is not registered, or a registered file is gone;
- the sections of a registered prompt changed (create vN+1 and evaluate it instead);
- the code uses a prompt version (`PROMPT_VERSION = "..."`, `prompt_version="..."`) that is not
  registered;
- an evaluation report is missing or does not name its version.
"""

import hashlib
import re
from collections.abc import Callable, Iterable
from pathlib import Path

import yaml
from pydantic import model_validator

from app.contracts.common import FrozenModel

REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPTS_DIR = REPO_ROOT / "prompts"
REGISTRY_PATH = REPO_ROOT / "reports" / "eval" / "prompt_registry.yaml"
CODE_DIRS = ("app", "scripts")  # where prompt versions are used

_FILE_RE = re.compile(r"^v([1-9][0-9]*)\.md$")
_USE_RE = re.compile(r"\b(?:PROMPT_VERSION|prompt_version)\b[^\"\n]*=\s*\"([a-z_]+/v[1-9][0-9]*)\"")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class RegistryEntry(FrozenModel):
    """One prompt version: its section hash and its evaluation (or why there is none yet)."""

    sha256: str
    evaluation: str | None = None  # repo-relative path of the report that names this version
    waiver: str | None = None  # draft not evaluated yet: why, and what must happen before use

    @model_validator(mode="after")
    def _one_of(self) -> "RegistryEntry":
        if not _HASH_RE.match(self.sha256):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        if (self.evaluation is None) == (self.waiver is None):
            raise ValueError("give exactly one of evaluation (a report path) or waiver (a reason)")
        return self


def prompt_sections_hash(text: str) -> str:
    """[pure] sha256 of a prompt file without its front matter (line ends and trailing spaces
    normalized), so only a change of the `## system` / `## user` text changes it.

    >>> a = prompt_sections_hash("---\\nversion: x/v1\\n---\\n## system\\nS\\n## user\\nU\\n")
    >>> a == prompt_sections_hash("---\\nversion: x/v1\\nmodel_notes: new\\n---\\r\\n## system  \\r\\nS\\n## user\\nU")
    True
    >>> a == prompt_sections_hash("---\\nversion: x/v1\\n---\\n## system\\nS!\\n## user\\nU\\n")
    False
    """
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
        lines = lines[end + 1 :]
    body = "\n".join(line.rstrip() for line in lines).strip()
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def prompt_files(prompts_dir: Path = PROMPTS_DIR) -> dict[str, Path]:
    """`{"<purpose>/vN": path}` for every `prompts/<purpose>/vN.md` (RESULTS.md etc. ignored)."""
    return {
        f"{path.parent.name}/v{match.group(1)}": path
        for path in sorted(prompts_dir.glob("*/*.md"))
        if (match := _FILE_RE.match(path.name))
    }


def versions_used(sources: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """[pure] Prompt versions the code uses: `{version: ["file:line", ...]}`.

    `sources` are `(name, text)` pairs. Comments and doctest lines are not uses.

    >>> versions_used([("a.py", 'PROMPT_VERSION = "drl_tagger/v1"\\n# prompt_version="timetable/v1"')])
    {'drl_tagger/v1': ['a.py:1']}
    """
    used: dict[str, list[str]] = {}
    for name, text in sources:
        for number, line in enumerate(text.splitlines(), start=1):
            if line.lstrip().startswith(("#", ">>>", "...")):
                continue
            for version in _USE_RE.findall(line):
                used.setdefault(version, []).append(f"{name}:{number}")
    return used


def code_sources(repo_root: Path = REPO_ROOT) -> list[tuple[str, str]]:
    """`(repo-relative path, text)` of every Python file under `CODE_DIRS`."""
    return [
        (path.relative_to(repo_root).as_posix(), path.read_text(encoding="utf-8"))
        for directory in CODE_DIRS
        for path in sorted((repo_root / directory).rglob("*.py"))
        if "__pycache__" not in path.parts
    ]


def load_registry(path: Path = REGISTRY_PATH) -> dict[str, RegistryEntry]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {version: RegistryEntry.model_validate(e) for version, e in raw["prompts"].items()}


def report_names_version(version: str, report_path: str, text: str) -> bool:
    """[pure] The report names the version: `extraction/v1` anywhere, or a `| v1 |` table row
    in the purpose's own `prompts/<purpose>/RESULTS.md`.

    >>> report_names_version("extraction/v1", "reports/eval/x.md", "Prompt `extraction/v1`")
    True
    >>> report_names_version("regulation_draft/v1", "prompts/regulation_draft/RESULTS.md", "| v1 | ok |")
    True
    >>> report_names_version("extraction/v2", "reports/eval/x.md", "Prompt `extraction/v1`")
    False
    """
    purpose, number = version.split("/")
    if version in text:
        return True
    own_results = Path(report_path).parent.name == purpose
    return own_results and re.search(rf"^\|\s*{number}\s*\|", text, re.MULTILINE) is not None


def registry_problems(
    registry: dict[str, RegistryEntry],
    files: dict[str, str],
    used: dict[str, list[str]],
    read_report: Callable[[str], str | None],
) -> list[str]:
    """[pure] Every QA-03 violation, as messages that say what to do (empty = all good).

    `files`: `{version: file text}`; `used`: from `versions_used`; `read_report(path)` returns
    the report text or None when the file does not exist.
    """
    problems = []
    for version, text in sorted(files.items()):
        actual = prompt_sections_hash(text)
        entry = registry.get(version)
        purpose, number = version.split("/v")
        if entry is None:
            problems.append(
                f"{version}: prompts/{purpose}/v{number}.md is not in reports/eval/"
                f"prompt_registry.yaml. Evaluate it, then add it with sha256 {actual} and its "
                "report (QA-03)."
            )
        elif entry.sha256 != actual:
            problems.append(
                f"{version}: the prompt text changed after registration (sha256 {actual}, "
                f"registered {entry.sha256}). Do not edit a registered prompt: put the change "
                f"in prompts/{purpose}/v{int(number) + 1}.md and evaluate it (AGENTS.md §4.9). "
                "Front matter edits do not count."
            )
    for version in sorted(registry.keys() - files.keys()):
        problems.append(f"{version}: registered, but the prompt file does not exist.")
    for version, places in sorted(used.items()):
        if version not in registry:
            problems.append(
                f"{version}: used in {', '.join(places)} but not registered: a prompt version "
                "needs an evaluation report before the code uses it (QA-03)."
            )
    for version, entry in sorted(registry.items()):
        if entry.evaluation is None:
            continue
        report = read_report(entry.evaluation)
        if report is None:
            problems.append(f"{version}: evaluation report {entry.evaluation} does not exist.")
        elif not report_names_version(version, entry.evaluation, report):
            problems.append(
                f"{version}: {entry.evaluation} does not name {version}; register the report of "
                "this version."
            )
    return problems


def check_repository(repo_root: Path = REPO_ROOT) -> list[str]:
    """Run `registry_problems` on the repository files."""

    def read_report(relative: str) -> str | None:
        path = repo_root / relative
        return path.read_text(encoding="utf-8") if path.is_file() else None

    files = {
        version: path.read_text(encoding="utf-8")
        for version, path in prompt_files(repo_root / "prompts").items()
    }
    return registry_problems(
        load_registry(repo_root / "reports" / "eval" / "prompt_registry.yaml"),
        files,
        versions_used(code_sources(repo_root)),
        read_report,
    )
