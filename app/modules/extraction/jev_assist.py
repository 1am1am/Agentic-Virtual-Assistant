"""Request one optional Gemini excerpt for a known evidence gap."""

import re

from app.contracts.common import FrozenModel
from app.contracts.enums import LLMPurpose
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.llm.prompts import load_prompt, render_user
from app.modules.extraction import prompt
from app.modules.extraction.candidates import Candidate, CandidateSet, candidates_from_excerpt
from app.modules.extraction.validate import fold

ASSIST_PROMPT_VERSION = "extraction/v24"
# Require a strong signal in the supplied text. A mere field label or an attachment
# reference does not establish that a value exists.
_CUES = {
    "schedule": re.compile(
        r"\b(?:thoi gian|dien ra|chuyen sang|doi sang|doi lich sang|bat dau|"
        r"khoi hanh|starts? (?:at|on)|moved to)\b[^\n]*"
        r"(?:\d{1,2}\s*(?:[/hg:]|gio\b|thang\b|a\.?m\b|p\.?m\b)|\d{4}-\d{2}-)"
    ),
    "location": re.compile(
        r"\b(?:dia diem|venue|location)\s*[:–-]\s*\S.{2,}|"
        r"\b(?:tai|at)\s+(?:hoi truong|giang duong|phong|hall|room)\s+\S"
    ),
    "url": re.compile(r"\b(?:dang ky|register|registration)\b[^\n]+https?://\S+"),
}
_UNAVAILABLE = re.compile(
    r"\b(?:xem tep|tep dinh kem|file dinh kem|se thong bao sau|to be announced|see attachment)\b"
)
_MAX_EXCERPT_CHARS = 900
_FIELD_REQUESTS = {
    "schedule": "ngày và khung giờ hoạt động diễn ra (loại giờ điểm danh hoặc hạn đăng ký)",
    "location": "địa điểm hoạt động",
    "url": "URL đăng ký tham gia hoạt động",
}


class ExcerptProposal(FrozenModel):
    """A literal source excerpt to verify before it becomes a candidate."""

    excerpt: str | None


def proposal_window(index: CandidateSet, anchor: Candidate, kind: str) -> tuple[int, int] | None:
    """Pick one unambiguous, local span with evidence of an unparsed value."""
    pattern = _CUES.get(kind)
    if pattern is None:
        return None
    start, end = index.activity_span(anchor)
    windows = []
    for occurrence in re.finditer(r"[^\n]+", index.source[start:end]):
        line = occurrence[0]
        folded = fold(line)
        if (
            len(line) <= _MAX_EXCERPT_CHARS
            and pattern.search(folded)
            and not _UNAVAILABLE.search(folded)
        ):
            windows.append((start + occurrence.start(), start + occurrence.end()))
    return windows[0] if len(windows) == 1 else None


def propose(
    index: CandidateSet,
    anchor: Candidate,
    kind: str,
    window: tuple[int, int],
    timeout_seconds: float,
) -> tuple[Candidate, ...]:
    """Reparse a unique Gemini quote within its original, permitted line."""
    start, end = window
    excerpt = index.source[start:end]
    template = load_prompt(LLMPurpose.EXTRACTION, ASSIST_PROMPT_VERSION)
    user_content = render_user(
        template,
        field=_FIELD_REQUESTS[kind],
        activity_id=anchor.id,
        content=prompt.provider_evidence(excerpt),
    )
    try:
        answer = gateway.generate_structured(
            purpose=LLMPurpose.EXTRACTION,
            prompt_version=ASSIST_PROMPT_VERSION,
            system_instruction=template.system,
            user_content=user_content,
            schema=ExcerptProposal,
            timeout_seconds=timeout_seconds,
        )
    except (LLMUnavailableError, LLMOutputInvalidError):
        return ()
    quote = answer.value.excerpt
    if not quote or len(quote) > len(excerpt) or excerpt.count(quote) != 1:
        return ()
    quote_start = start + excerpt.index(quote)
    return candidates_from_excerpt(index, anchor, kind, quote_start, quote_start + len(quote))
