"""load_prompt(purpose, version) from prompts/<purpose>/vN.md.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk A)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import re
from pathlib import Path

import yaml

from app.contracts.enums import LLMPurpose
from app.llm.schema import PromptTemplate

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

_VERSION_RE = re.compile(r"^([a-z_]+)/v([1-9][0-9]*)$")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SYSTEM_HEADING = "## system"
_USER_HEADING = "## user"


class PromptError(ValueError):
    """A prompt file is missing or malformed. A developer error, not a user error (500)."""


def load_prompt(purpose: LLMPurpose, version: str) -> PromptTemplate:
    """Load `prompts/<purpose>/vN.md` (docs/03 §6); `version` is `"<purpose>/vN"`.

    Raises `PromptError` if the file is missing or malformed, or if the `purpose` / `version`
    in its front matter differ from the arguments.
    """
    return load_prompt_from(PROMPTS_DIR, purpose, version)


def load_prompt_from(prompts_dir: Path, purpose: LLMPurpose, version: str) -> PromptTemplate:
    """Like `load_prompt` but reads from `prompts_dir` (tests use a temporary directory).

    >>> import tempfile
    >>> d = Path(tempfile.mkdtemp()); (d / "extraction").mkdir()
    >>> _ = (d / "extraction" / "v1.md").write_text(
    ...     "---\\npurpose: extraction\\nversion: extraction/v1\\n---\\n## system\\nS\\n## user\\n{content}\\n"
    ... )
    >>> load_prompt_from(d, LLMPurpose.EXTRACTION, "extraction/v1").user_template
    '{content}'
    """
    match = _VERSION_RE.match(version)
    if match is None:
        raise PromptError(f"prompt version must look like '<purpose>/vN', got {version!r}")
    if match.group(1) != purpose.value:
        raise PromptError(f"version {version!r} does not belong to purpose {purpose.value!r}")
    path = prompts_dir / purpose.value / f"v{match.group(2)}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptError(
            f"cannot read prompt file {path.as_posix()}: {type(exc).__name__}"
        ) from exc
    return parse_prompt(text, purpose, version)


def parse_prompt(text: str, purpose: LLMPurpose, version: str) -> PromptTemplate:
    """Parse the text of a prompt file: front matter, `## system`, `## user`.

    >>> t = parse_prompt(
    ...     "---\\npurpose: extraction\\nversion: extraction/v2\\n---\\n## system\\nA\\n## user\\nB {content}",
    ...     LLMPurpose.EXTRACTION, "extraction/v2")
    >>> (t.system, t.user_template)
    ('A', 'B {content}')
    """
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise PromptError(f"{version}: the file must start with a '---' front matter block")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise PromptError(f"{version}: front matter is not closed by '---'") from None
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise PromptError(f"{version}: front matter is not valid YAML") from exc
    if not isinstance(meta, dict):
        raise PromptError(f"{version}: front matter must be a mapping")
    if meta.get("purpose") != purpose.value:
        raise PromptError(
            f"{version}: front matter purpose {meta.get('purpose')!r} != {purpose.value!r}"
        )
    if meta.get("version") != version:
        raise PromptError(
            f"{version}: front matter version {meta.get('version')!r} must equal {version!r}"
        )
    notes = meta.get("model_notes")
    if notes is not None and not isinstance(notes, str):
        raise PromptError(f"{version}: model_notes must be a string")

    system, user = _split_sections(lines[end + 1 :], version)
    return PromptTemplate(
        purpose=purpose,
        version=version,
        system=system,
        user_template=user,
        model_notes=notes.strip() if notes else None,
    )


def _split_sections(body: list[str], version: str) -> tuple[str, str]:
    """Return (system, user) text; each heading must appear exactly once, system first."""
    headings = [(i, line.rstrip()) for i, line in enumerate(body)]
    marks = [(i, h) for i, h in headings if h in (_SYSTEM_HEADING, _USER_HEADING)]
    if [h for _, h in marks] != [_SYSTEM_HEADING, _USER_HEADING]:
        raise PromptError(
            f"{version}: expected exactly one '{_SYSTEM_HEADING}' followed by one '{_USER_HEADING}'"
        )
    if "".join(body[: marks[0][0]]).strip():
        raise PromptError(f"{version}: text before '{_SYSTEM_HEADING}' is not allowed")
    system = "\n".join(body[marks[0][0] + 1 : marks[1][0]]).strip()
    user = "\n".join(body[marks[1][0] + 1 :]).strip()
    if not system or not user:
        raise PromptError(f"{version}: the system and user sections must not be empty")
    return system, user


def render_user(template: PromptTemplate, **values: str) -> str:
    """Fill the `{name}` placeholders of `template.user_template`.

    Every placeholder needs a value and every value needs a placeholder. Substitution is a
    single pass, so a value that itself contains `{content}` is not substituted again, and
    literal braces such as `{ "a": 1 }` are left alone.

    >>> t = PromptTemplate(purpose=LLMPurpose.EXTRACTION, version="extraction/v1",
    ...                    system="s", user_template="Date: {reference_date}\\n{content}")
    >>> render_user(t, reference_date="2026-11-19", content="{reference_date}")
    'Date: 2026-11-19\\n{reference_date}'
    """
    names = set(_PLACEHOLDER_RE.findall(template.user_template))
    missing = names - values.keys()
    extra = values.keys() - names
    if missing or extra:
        raise PromptError(
            f"{template.version}: placeholders missing values {sorted(missing)}, "
            f"values without placeholder {sorted(extra)}"
        )
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template.user_template)
