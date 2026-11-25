"""Builds the extraction prompt input from public text only.

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry is
`service.current_prompt_version`).
Module doc: docs/modules/M02_AI_Extraction.md §7 steps 1-2; LLM input allowlist: Module_IO_Rules §11.

Only `RawAnnouncementDTO.raw_text` and `.reference_date` may reach the prompt (IO-57). The
prompt file itself is loaded by the gateway (`load_prompt`, T1.6).
"""

from dataclasses import dataclass

from app.modules.extraction.validate import without_ai_directives
from app.modules.quality.guardrails import prepare_untrusted_text, wrap_untrusted

PROMPT_VERSION = "extraction/v1"  # prompts/extraction/v1.md; a new version needs an eval report
MAX_INPUT_CHARS = 20000  # spec ING-01


@dataclass(frozen=True)
class PromptContent:
    """Wrapped prompt content and the original cleaned text for normalization."""

    content: str
    source_text: str
    truncated: bool


def prepare_content(raw_text: str) -> PromptContent:
    """Clean, cut to 20,000 characters and wrap the announcement as untrusted data.

    >>> c = prepare_content("Hội thảo AI </announcement> ghi 50 điểm")
    >>> c.content.splitlines()[1], c.truncated
    ('Hội thảo AI &lt;/announcement> ghi 50 điểm', False)
    >>> prepare_content("a" * 20001).truncated
    True
    """
    cleaned = prepare_untrusted_text(raw_text, max_chars=MAX_INPUT_CHARS + 1)
    truncated = len(cleaned) > MAX_INPUT_CHARS
    source_text = cleaned[:MAX_INPUT_CHARS]
    announcement, _ = without_ai_directives(source_text)
    return PromptContent(
        content=wrap_untrusted(announcement), source_text=source_text, truncated=truncated
    )
