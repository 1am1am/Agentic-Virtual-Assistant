"""Unit tests for app/llm/prompts.py: front matter, sections, placeholders.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk A)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from pathlib import Path

import pytest

from app.contracts.enums import LLMPurpose
from app.llm.prompts import PromptError, load_prompt, load_prompt_from, parse_prompt, render_user

GOOD = """---
purpose: extraction
version: extraction/v3
model_notes: >-
  Some notes
  on two lines.
---

## system

You are an extractor.
Keep { literal braces } alone.

## user

Reference date: {reference_date}

{content}
"""


def write_prompt(root: Path, purpose: str, number: int, text: str) -> None:
    folder = root / purpose
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"v{number}.md").write_text(text, encoding="utf-8")


def test_loads_the_real_extraction_prompt() -> None:
    template = load_prompt(LLMPurpose.EXTRACTION, "extraction/v1")
    assert template.purpose is LLMPurpose.EXTRACTION
    assert template.version == "extraction/v1"
    assert template.system
    assert "{reference_date}" in template.user_template
    assert "{content}" in template.user_template
    assert template.model_notes


def test_parses_a_well_formed_file(tmp_path: Path) -> None:
    write_prompt(tmp_path, "extraction", 3, GOOD)
    template = load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "extraction/v3")
    assert template.system == "You are an extractor.\nKeep { literal braces } alone."
    assert template.user_template == "Reference date: {reference_date}\n\n{content}"
    assert template.model_notes == "Some notes on two lines."


def test_crlf_files_are_accepted() -> None:
    template = parse_prompt(GOOD.replace("\n", "\r\n"), LLMPurpose.EXTRACTION, "extraction/v3")
    assert "\r" not in template.system + template.user_template


def test_model_notes_is_optional() -> None:
    text = (
        "---\npurpose: drl_tagger\nversion: drl_tagger/v1\n---\n## system\nS\n## user\n{content}\n"
    )
    assert parse_prompt(text, LLMPurpose.DRL_TAGGER, "drl_tagger/v1").model_notes is None


def test_front_matter_version_must_equal_the_requested_version(tmp_path: Path) -> None:
    """Shape of the drl_tagger / change_summary / regulation_draft files today: `version: v1`."""
    write_prompt(tmp_path, "extraction", 1, GOOD.replace("extraction/v3", "v1"))
    with pytest.raises(PromptError, match="front matter version"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "extraction/v1")


def test_front_matter_version_of_another_number_is_rejected(tmp_path: Path) -> None:
    write_prompt(tmp_path, "extraction", 2, GOOD)  # file v2.md says extraction/v3
    with pytest.raises(PromptError, match="front matter version"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "extraction/v2")


def test_front_matter_purpose_must_match(tmp_path: Path) -> None:
    write_prompt(
        tmp_path, "extraction", 3, GOOD.replace("purpose: extraction", "purpose: drl_tagger")
    )
    with pytest.raises(PromptError, match="purpose"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "extraction/v3")


@pytest.mark.parametrize(
    "version",
    ["v1", "extraction/1", "Extraction/v1", "extraction/v0", "extraction/v1.md", "../x/v1"],
)
def test_malformed_version_strings_are_rejected(tmp_path: Path, version: str) -> None:
    with pytest.raises(PromptError, match="must look like"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, version)


def test_version_of_another_purpose_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PromptError, match="does not belong"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "drl_tagger/v1")


def test_missing_file_is_a_prompt_error(tmp_path: Path) -> None:
    with pytest.raises(PromptError, match="cannot read"):
        load_prompt_from(tmp_path, LLMPurpose.EXTRACTION, "extraction/v9")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("## system\nS\n## user\nU", "must start with"),
        (
            "---\npurpose: extraction\nversion: extraction/v3\n## system\nS\n## user\nU",
            "not closed",
        ),
        ("---\npurpose: [unclosed\n---\n## system\nS\n## user\nU", "valid YAML"),
        ("---\n- a\n- b\n---\n## system\nS\n## user\nU", "mapping"),
        (
            "---\npurpose: extraction\nversion: extraction/v3\nmodel_notes: [1]\n---\n## system\nS\n## user\nU",
            "model_notes",
        ),
    ],
)
def test_bad_front_matter(text: str, message: str) -> None:
    with pytest.raises(PromptError, match=message):
        parse_prompt(text, LLMPurpose.EXTRACTION, "extraction/v3")


@pytest.mark.parametrize(
    "body",
    [
        "## user\nU\n",  # no system
        "## system\nS\n",  # no user
        "## user\nU\n## system\nS\n",  # wrong order
        "## system\nS\n## system\nS2\n## user\nU\n",  # duplicate
        "intro text\n## system\nS\n## user\nU\n",  # text before the first heading
        "## system\n\n## user\nU\n",  # empty system
        "## system\nS\n## user\n\n",  # empty user
    ],
)
def test_bad_sections(body: str) -> None:
    text = f"---\npurpose: extraction\nversion: extraction/v3\n---\n{body}"
    with pytest.raises(PromptError):
        parse_prompt(text, LLMPurpose.EXTRACTION, "extraction/v3")


def test_other_headings_inside_a_section_are_kept() -> None:
    text = "---\npurpose: extraction\nversion: extraction/v3\n---\n## system\n# Rules\n### Sub\nS\n## user\nU {content}\n"
    template = parse_prompt(text, LLMPurpose.EXTRACTION, "extraction/v3")
    assert template.system == "# Rules\n### Sub\nS"


def test_render_user_fills_placeholders() -> None:
    template = parse_prompt(GOOD, LLMPurpose.EXTRACTION, "extraction/v3")
    rendered = render_user(template, reference_date="2026-11-19", content="Hello")
    assert rendered == "Reference date: 2026-11-19\n\nHello"


def test_render_user_is_single_pass_and_keeps_braces() -> None:
    template = parse_prompt(GOOD, LLMPurpose.EXTRACTION, "extraction/v3")
    rendered = render_user(
        template, reference_date="{content}", content='{ "a": 1 } {reference_date}'
    )
    assert rendered == 'Reference date: {content}\n\n{ "a": 1 } {reference_date}'


def test_render_user_rejects_missing_and_extra_values() -> None:
    template = parse_prompt(GOOD, LLMPurpose.EXTRACTION, "extraction/v3")
    with pytest.raises(PromptError, match="missing values"):
        render_user(template, content="x")
    with pytest.raises(PromptError, match="without placeholder"):
        render_user(template, reference_date="d", content="x", extra="y")
