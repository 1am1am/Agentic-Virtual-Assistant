"""Multimodal transcription of pushed post images (Plan 4B, prompt `poster/v2`).

Owner: M9 | Layer: L5 | Status: implemented (Plan 4B; needs the Plan 4B CR)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md; CR docs/notes/cr-plan-4b-facebook-ingest.md

A file of its own because its LLM input is binary images, which `wrap_untrusted` (text only) cannot
wrap: tests/contract/test_untrusted_wrapping.py lists this file in KNOWN_UNWRAPPED (owner M3). The
image text is still treated as untrusted: the system instruction says so, the answer is validated by
Pydantic and cleaned with `prepare_untrusted_text`, and extraction later wraps it like any text.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

import app.llm.gateway as _llm_gateway
from app.contracts.enums import LLMPurpose
from app.llm.schema import Part
from app.modules.ingestion.poster import load_poster_prompt, validate_poster_bytes
from app.modules.quality.guardrails import prepare_untrusted_text

POSTER_IMAGES_PROMPT_VERSION = "poster/v2"
_PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "poster" / "v2.md"


class ImagesTranscription(BaseModel):
    """Validated answer of `poster/v2`: the text read on the images, or None."""

    model_config = ConfigDict(extra="forbid")

    text: str | None


def transcribe_images(images: list[tuple[bytes, str]]) -> str | None:
    """[LLM] Transcribe the text of up to 4 post images in one multimodal call (Plan 4B).

    Every image is validated like a poster (size, magic bytes, declared MIME). The images go to the
    gateway as binary `Part`s (`purpose=LLMPurpose.POSTER`, `poster/v2`); the instructions are the
    system instruction. The answer is untrusted text and is cleaned with `prepare_untrusted_text`.
    Returns None when no image has readable text. The bytes are not stored here; the caller
    deletes its temporary copy (IO-57 exception of Plan 4B).
    """
    if not images:
        return None
    parts = [Part(mime_type=validate_poster_bytes(data, mime), data=data) for data, mime in images]
    version, system_instruction, user_prompt = load_poster_prompt(_PROMPT_PATH)
    result = _llm_gateway.generate_structured(
        purpose=LLMPurpose.POSTER,
        prompt_version=version or POSTER_IMAGES_PROMPT_VERSION,
        system_instruction=f"{system_instruction}\n\n{user_prompt}".strip(),
        user_content=parts,
        schema=ImagesTranscription,
        temperature=0.1,
        cacheable=True,
    )
    text = result.value.text
    if text is None or not text.strip():
        return None
    return prepare_untrusted_text(text)
