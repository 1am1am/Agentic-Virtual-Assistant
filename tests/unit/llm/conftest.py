"""Fixtures for tests/unit/llm.

Owner: M1 | Status: implemented (T1.6 chunk D)

``Settings(_env_file=None)`` ignores the .env FILE but still reads real environment variables, so a
developer who exported GEMINI_API_KEY (or whose shell loads .env) would see tests fail. Every test
here therefore starts without any LLM-related variable; a test that needs one sets it itself.
"""

from collections.abc import Iterator

import pytest

LLM_ENVIRONMENT_VARIABLES = (
    "GEMINI_API_KEY",
    "TYPESAFE_API_KEY",
    "TYPESAFE_MODEL",
    "TYPESAFE_MAX_CALLS_PER_MINUTE",
    "JEV_EXTRACTION_TIMEOUT_SECONDS",
    "GEMINI_MODEL",
    "GEMINI_EMBED_MODEL",
    "LLM_MODE",
    "LLM_MAX_CALLS_PER_MINUTE",
    "SHOW_LLM_LOG_PAGE",
)


@pytest.fixture(autouse=True)
def _hermetic_llm_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove every LLM-related environment variable for the duration of the test."""
    for name in LLM_ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    yield
