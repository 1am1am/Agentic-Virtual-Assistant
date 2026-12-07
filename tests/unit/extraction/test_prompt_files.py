"""Format checks for the extraction prompt files (T2.2).

Owner: M2 | Layer: test
File format: docs/modules/M01 §4 and docs/handoff/Module_IO_Rules.md §15 (front matter
`purpose`, `version` = "<purpose>/vN", `model_notes`; sections `## system` and `## user`).
"""

import re
from pathlib import Path

import pytest
import yaml

PROMPT_DIR = Path(__file__).resolve().parents[3] / "prompts" / "extraction"
TAGS_FILE = PROMPT_DIR.parents[1] / "data" / "vocab" / "activity_tags.yaml"
PROMPT_FILES = sorted(PROMPT_DIR.glob("v*.md"))


def split_prompt(path: Path) -> tuple[dict, str, str]:
    """Return (front matter, system text, user text) of a prompt file."""
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    assert match, f"{path.name}: missing front matter"
    front = yaml.safe_load(match.group(1))
    body = match.group(2)
    parts = re.split(r"^## (system|user)\s*$", body, flags=re.MULTILINE)
    sections = dict(zip(parts[1::2], parts[2::2], strict=True))
    assert set(sections) == {"system", "user"}, f"{path.name}: needs ## system and ## user"
    return front, sections["system"], sections["user"]


def test_at_least_one_prompt_version_exists() -> None:
    assert PROMPT_FILES


@pytest.mark.parametrize("path", PROMPT_FILES, ids=lambda p: p.name)
def test_front_matter(path: Path) -> None:
    front, _, _ = split_prompt(path)
    assert front["purpose"] == "extraction"
    assert front["version"] == f"extraction/{path.stem}"
    assert front.get("model_notes")


@pytest.mark.parametrize("path", PROMPT_FILES, ids=lambda p: p.name)
def test_user_template_has_exactly_the_two_placeholders(path: Path) -> None:
    _, _, user = split_prompt(path)
    expected = (
        ["activity_id", "content", "field"]
        if path.stem in {"v9", "v11", "v13", "v14", "v16", "v18", "v20", "v22", "v24"}
        else ["content", "reference_date"]
    )
    assert sorted(re.findall(r"\{(\w*)\}", user)) == expected


@pytest.mark.parametrize("path", PROMPT_FILES, ids=lambda p: p.name)
def test_system_text_has_no_braces(path: Path) -> None:
    """The system text must survive str.format-style templating unchanged."""
    _, system, _ = split_prompt(path)
    assert "{" not in system and "}" not in system


@pytest.mark.parametrize(
    "path", [p for p in PROMPT_FILES if int(p.stem[1:]) <= 7], ids=lambda p: p.name
)
def test_gemini_full_extraction_system_text_lists_every_allowed_tag(path: Path) -> None:
    _, system, _ = split_prompt(path)
    tags = yaml.safe_load(TAGS_FILE.read_text(encoding="utf-8"))
    for tag in tags:
        assert re.search(rf"^- {tag}:", system, re.MULTILINE), f"tag {tag} not described"
