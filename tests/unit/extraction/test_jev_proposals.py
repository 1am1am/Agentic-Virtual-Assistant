"""Verify a Gemini quote must come from the selected source window."""

from unittest.mock import Mock

import pytest

from app.contracts.enums import LLMPurpose
from app.llm import gateway
from app.llm.schema import LLMResult, PromptTemplate
from app.modules.extraction import jev_assist
from app.modules.extraction.candidates import build_candidates

fixture_prompt = PromptTemplate(
    purpose=LLMPurpose.EXTRACTION,
    version="extraction/v24",
    system="Quote only the evidence for the requested field.",
    user_template="{activity_id} {field} {content}",
)


def test_assist_cannot_offer_a_quote_outside_the_requested_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "Hội thảo Dữ liệu Mở\nThời gian diễn ra lúc 08:00 ngày 21/11/2026.\n"
        "Đăng ký tại https://example.org/other"
    )
    index = build_candidates(text)
    anchor = index.for_kind("title")[0]
    window = jev_assist.proposal_window(index, anchor, "schedule")
    assert window is not None
    monkeypatch.setattr(jev_assist, "load_prompt", lambda *_: fixture_prompt)
    generate = Mock(
        return_value=LLMResult(
            value=jev_assist.ExcerptProposal(excerpt="https://example.org/other"),
            model_id="fake",
            prompt_version="extraction/v24",
            cache_hit=False,
            latency_ms=0,
        )
    )
    monkeypatch.setattr(gateway, "generate_structured", generate)
    assert jev_assist.propose(index, anchor, "schedule", window, 1) == ()
    assert "https://example.org/other" not in generate.call_args.kwargs["user_content"]
