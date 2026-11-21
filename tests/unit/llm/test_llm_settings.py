"""Unit tests for the Gemini and quota settings added to app/config.py (T1.6).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import pytest
from pydantic import ValidationError

from app.config import Settings

# Low-entropy placeholder built at run time: looks like nothing to gitleaks, yet is unique enough to detect a leak.
FAKE_KEY = "fake-" * 4


def test_defaults_need_no_secret() -> None:
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key.get_secret_value() == ""
    assert settings.gemini_model == ""
    assert settings.gemini_embed_model == ""
    assert settings.llm_max_calls_per_minute == 10
    assert settings.show_llm_log_page is False


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("GEMINI_MODEL", "model-a")
    monkeypatch.setenv("GEMINI_EMBED_MODEL", "embed-b")
    monkeypatch.setenv("LLM_MAX_CALLS_PER_MINUTE", "30")
    monkeypatch.setenv("SHOW_LLM_LOG_PAGE", "true")
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key.get_secret_value() == FAKE_KEY
    assert (settings.gemini_model, settings.gemini_embed_model) == ("model-a", "embed-b")
    assert settings.llm_max_calls_per_minute == 30
    assert settings.show_llm_log_page is True


def test_the_key_never_appears_in_repr() -> None:
    settings = Settings(_env_file=None, gemini_api_key=FAKE_KEY)
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings.model_dump())


def test_quota_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MAX_CALLS_PER_MINUTE", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
