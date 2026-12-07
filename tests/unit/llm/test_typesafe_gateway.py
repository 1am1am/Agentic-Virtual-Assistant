"""TypeSafe request, response, retry and cache coverage without network access."""

import json
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm.cache import MemoryCacheStore
from app.llm.fake import FakeLLM
from app.llm.gateway import Gateway
from app.llm.logging import MemoryCallLogStore, capture_payloads
from app.llm.typesafe import SYSTEM_ONE_URL, ChoiceAnswer, NoulAnswer
from tests.unit.llm.test_typesafe_schema import REQUEST, RESPONSE

MODEL = REQUEST["model"]
QUESTIONS = REQUEST["questions"]


@pytest.fixture(autouse=True)
def clear_fake_answers() -> Iterator[None]:
    FakeLLM.clear()
    yield
    FakeLLM.clear()


def post_script(
    monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response | httpx.TransportError
) -> list[dict[str, Any]]:
    """Capture fake transport calls and serve only the specified responses."""
    pending = iter(responses)
    requests: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        assert url == SYSTEM_ONE_URL
        requests.append(kwargs)
        response = next(pending)
        if isinstance(response, httpx.TransportError):
            raise response
        return response

    monkeypatch.setattr(httpx, "post", post)
    return requests


def extract(gateway: Gateway, **kwargs: Any):
    return gateway.evaluate_jev(
        **{
            "prompt_version": "extraction/v8",
            "state": {"announcement": "<announcement>Hội thảo</announcement>"},
            "questions": QUESTIONS,
            **kwargs,
        }
    )


def settings(mode: str = "real") -> Settings:
    return Settings(
        _env_file=None,
        llm_mode=mode,
        typesafe_api_key="transport-test-key",
    )


def test_jev_live_call_is_logged_and_replayed_with_ordered_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = post_script(monkeypatch, httpx.Response(200, json=RESPONSE))
    mode = ["real"]
    logs = MemoryCallLogStore()
    gw = Gateway(settings_provider=lambda: settings(mode[0]), logs=logs, cache=MemoryCacheStore())
    with capture_payloads() as payloads:
        answer = extract(gw)
        mode[0] = "replay"
        assert extract(gw).cache_hit
        reordered = deepcopy(QUESTIONS)
        reordered["slot"]["criteria"] = dict(reversed(tuple(QUESTIONS["slot"]["criteria"].items())))
        with pytest.raises(LLMUnavailableError):
            extract(gw, questions=reordered)
    assert len(requests) == 1
    assert json.loads(requests[0]["content"])["questions"] == QUESTIONS
    assert not requests[0]["follow_redirects"]
    assert isinstance(answer.value.answers["event"], NoulAnswer)
    assert isinstance(answer.value.answers["slot"], ChoiceAnswer)
    assert answer.value.answers["slot"].choice == "earlier"
    assert logs.entries[0].input_tokens == RESPONSE["usage"]["input_tokens"]
    assert logs.entries[0].output_tokens == RESPONSE["usage"]["output_tokens"]
    assert logs.entries[1].cache_hit and logs.entries[1].input_tokens is None
    assert all(
        set(json.loads(payload.user_content)) == {"model", "state", "questions"}
        for payload in payloads
    )
    assert all("transport-test-key" not in payload.user_content for payload in payloads)


def test_invalid_jev_answers_fail_without_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    data = deepcopy(RESPONSE)
    data["answers"]["slot"]["choice"] = "outside"
    requests = post_script(monkeypatch, httpx.Response(200, json=data))
    cache = MemoryCacheStore()
    logs = MemoryCallLogStore()
    gw = Gateway(settings_provider=settings, cache=cache, logs=logs)
    with pytest.raises(LLMOutputInvalidError):
        extract(gw)
    assert len(requests) == 1
    assert not len(cache)
    assert logs.entries[0].status == LLMCallStatus.INVALID_OUTPUT


def test_fake_jev_uses_typed_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = post_script(monkeypatch)
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        lambda request: request.schema_name == "SystemOneResponse",
        RESPONSE,
    )
    gw = Gateway(
        settings_provider=lambda: settings("fake"),
        logs=MemoryCallLogStore(),
        cache=MemoryCacheStore(),
    )
    assert extract(gw).value.model == MODEL
    assert not requests


@pytest.mark.parametrize("budget, successful", [(3.5, True), (2, False)])
def test_retry_after_respects_remaining_budget(
    monkeypatch: pytest.MonkeyPatch, budget: float, successful: bool
) -> None:
    requests = post_script(
        monkeypatch,
        httpx.Response(429, headers={"Retry-After": "3"}, content=b"body not safe to log"),
        httpx.Response(200, json=RESPONSE),
    )
    time = [0.0]
    logs = MemoryCallLogStore()
    gw = Gateway(
        settings_provider=settings,
        logs=logs,
        cache=MemoryCacheStore(),
        monotonic=lambda: time[0],
        sleep=lambda delay: time.__setitem__(0, time[0] + delay),
    )
    if successful:
        assert extract(gw, timeout_seconds=budget).latency_ms == 3000
        assert requests[1]["timeout"] == 0.5
    else:
        with pytest.raises(LLMUnavailableError):
            extract(gw, timeout_seconds=budget)
        assert len(requests) == 1
        assert time[0] == 0.0
        assert logs.entries[0].status == LLMCallStatus.RATE_LIMITED


@pytest.mark.parametrize("retryable", [httpx.Response(529), httpx.ReadTimeout("transport timeout")])
def test_jev_retries_overload_and_read_timeout_within_budget(
    monkeypatch: pytest.MonkeyPatch, retryable: httpx.Response | httpx.TransportError
) -> None:
    requests = post_script(monkeypatch, retryable, httpx.Response(200, json=RESPONSE))
    elapsed = [0.0]
    logs = MemoryCallLogStore()
    gw = Gateway(
        settings_provider=settings,
        logs=logs,
        cache=MemoryCacheStore(),
        monotonic=lambda: elapsed[0],
        sleep=lambda delay: elapsed.__setitem__(0, elapsed[0] + delay),
    )
    assert extract(gw, timeout_seconds=2).latency_ms == 1000
    assert [request["timeout"] for request in requests] == [2.0, 1.0]
    assert [entry.status for entry in logs.entries] == [LLMCallStatus.OK]


@pytest.mark.parametrize(
    ("code", "exception"),
    [(401, LLMUnavailableError), (402, LLMUnavailableError), (413, LLMOutputInvalidError)],
)
def test_terminal_status_has_one_attempt_and_a_content_free_log(
    monkeypatch: pytest.MonkeyPatch, code: int, exception: type[Exception]
) -> None:
    requests = post_script(monkeypatch, httpx.Response(code, content=b"body not safe to log"))
    logs = MemoryCallLogStore()
    gw = Gateway(settings_provider=settings, cache=MemoryCacheStore(), logs=logs)
    with pytest.raises(exception):
        extract(gw)
    assert len(requests) == 1
    assert logs.entries[0].error == f"TypeSafeHTTPError ({code})"
