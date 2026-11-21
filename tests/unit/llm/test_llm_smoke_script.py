"""Tests for scripts/llm_smoke.py with a scripted client (the real run needs a key and a network).

Owner: M1 | Status: implemented (T1.6)
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors

from app.config import Settings
from app.llm.fake import fake_embedding

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "llm_smoke.py"
# Low-entropy placeholder built at run time: looks like nothing to gitleaks, yet is unique enough to detect a leak.
KEY = "fake-" * 4

spec = importlib.util.spec_from_file_location("llm_smoke", SCRIPT)
assert spec is not None and spec.loader is not None
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

ACTIVITY = {
    "title": "Workshop Python",
    "summary": None,
    "organizer": None,
    "format": "offline",
    "location_text": None,
    "campus_hint": None,
    "online_platform": None,
    "overall_start": None,
    "overall_end": None,
    "sessions": [],
    "attendance_requirement": "unknown",
    "registration_url": None,
    "registration_deadline": None,
    "eligibility": {
        "open_to_all_students": None,
        "faculties": [],
        "cohorts": [],
        "other_conditions": None,
    },
    "roles_offered": [],
    "required_evidence": None,
    "explicit_drl": [],
    "activity_tags": [],
    "is_past_event": False,
    "is_cancellation_notice": False,
    "ambiguities": [],
    "field_evidence": {"title": None, "overall_start": None, "location_text": None},
}
EXTRACTION_JSON = json.dumps(
    {"is_activity": True, "detection_reason": "ok", "activities": [ACTIVITY]}
)


class Client:
    """Scripted client: valid extraction JSON and deterministic embeddings."""

    def __init__(self, fail_with: Exception | None = None) -> None:
        self.calls = 0
        self.fail_with = fail_with
        self.models = self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.calls += 1
        if self.fail_with:
            raise self.fail_with
        return SimpleNamespace(text=EXTRACTION_JSON, usage_metadata=None)

    def embed_content(self, *, model: str, contents: list[str], config: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=fake_embedding(t)) for t in contents]
        )


def settings(**overrides: str) -> Settings:
    values = {
        "llm_mode": "real",
        "gemini_api_key": KEY,
        "gemini_model": "model-a",
        "gemini_embed_model": "embed-a",
    } | overrides
    return Settings(_env_file=None, **values)


def test_all_checks_pass_with_a_working_client(capsys: pytest.CaptureFixture[str]) -> None:
    client = Client()
    assert smoke.run_smoke(settings(), client_factory=lambda s: client) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and out.count("[PASS]") == 8
    assert client.calls == 2  # one extraction request and one embedding request; the rest is cache


def test_output_never_contains_the_key_or_the_announcement(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke.run_smoke(settings(), client_factory=lambda s: Client())
    out = capsys.readouterr().out
    assert KEY not in out
    assert smoke.SAMPLE_ANNOUNCEMENT not in out
    assert "THÔNG BÁO" not in out


def test_incomplete_settings_fail_fast_without_a_client(capsys: pytest.CaptureFixture[str]) -> None:
    def boom(_: Settings) -> Any:
        raise AssertionError("no client must be created")

    assert smoke.run_smoke(settings(gemini_model=""), client_factory=boom) == 1
    assert "Fill GEMINI_API_KEY" in capsys.readouterr().out


def test_gateway_errors_are_reported_not_raised(capsys: pytest.CaptureFixture[str]) -> None:
    error = genai_errors.ClientError(400, {"error": {"code": 400, "message": "x", "status": "S"}})
    failures = smoke.run_smoke(settings(), client_factory=lambda s: Client(fail_with=error))
    out = capsys.readouterr().out
    assert failures >= 1 and "LLM_UNAVAILABLE" in out
    assert "ClientError (400)" in out  # the content-free log line


def test_process_wide_gateway_is_reset_afterwards() -> None:
    from app.llm import gateway

    smoke.run_smoke(settings(), client_factory=lambda s: Client())
    assert gateway._gateway is None
