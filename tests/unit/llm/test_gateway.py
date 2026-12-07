"""Unit tests for app/llm/gateway.py with a scripted client (no network, no database).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk C)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import inspect
import itertools
import math
from contextlib import nullcontext
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.llm._sdk import genai_errors
from app.llm.cache import MemoryCacheStore
from app.llm.fake import FakeLLM
from app.llm.gateway import Gateway, _classify_error, llm_status
from app.llm.logging import MemoryCallLogStore, capture_payloads
from app.llm.quota import TokenBucket
from app.llm.schema import Part, to_gemini_schema

VALID = '{"title": "Workshop", "n": null}'
INVALID = '{"title": 5, "n": "x"}'


class Out(BaseModel):
    title: str
    n: int | None


class TransportError(Exception):
    """Same NAMES as the httpx hierarchy but defined here: the gateway must recognise network
    errors from whichever HTTP package the SDK uses (the timeout probe raised `httpx2.*`)."""


class TimeoutException(TransportError):
    pass


class ConnectTimeout(TimeoutException):
    pass


class ReadTimeout(TimeoutException):
    pass


class ConnectError(TransportError):
    pass


class ConnectTimeoutHelper(Exception):
    """Contains a timeout name but is NOT one: matching is by exact class name."""


class ScriptedModels:
    """Stands in for `client.models`: returns or raises the scripted items in order."""

    def __init__(self, gen: list[Any], emb: list[Any]) -> None:
        self.gen = list(gen)
        self.emb = list(emb)
        self.generate_calls: list[dict[str, Any]] = []
        self.embed_calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.generate_calls.append({"model": model, "contents": contents, "config": config})
        return self._next(self.gen)

    def embed_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.embed_calls.append({"model": model, "contents": contents, "config": config})
        return self._next(self.emb)

    @staticmethod
    def _next(script: list[Any]) -> Any:
        item = script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def resp(text: str | None, prompt: int = 5, out: int = 7, thoughts: int = 3) -> Any:
    usage = SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts
    )
    return SimpleNamespace(text=text, usage_metadata=usage)


def emb_resp(count: int, dims: int = 768, offset: int = 0) -> Any:
    return SimpleNamespace(
        embeddings=[
            SimpleNamespace(values=[1.0 + ((i + offset + j) % 7) for j in range(dims)])
            for i in range(count)
        ]
    )


def api_error(code: int) -> Exception:
    body = {"error": {"code": code, "message": "SECRET PROMPT TEXT", "status": "S"}}
    cls = genai_errors.ServerError if code >= 500 else genai_errors.ClientError
    return cls(code, body)


class CountingBucket(TokenBucket):
    def __init__(self) -> None:
        super().__init__(1000)
        self.acquired = 0

    def acquire(self, *, max_wait_seconds: float = 10.0) -> bool:
        self.acquired += 1
        return super().acquire(max_wait_seconds=max_wait_seconds)


class RefusingBucket(TokenBucket):
    def acquire(self, *, max_wait_seconds: float = 10.0) -> bool:
        return False


@dataclass
class Harness:
    gw: Gateway
    models: ScriptedModels
    cache: MemoryCacheStore
    logs: MemoryCallLogStore
    sleeps: list[float] = field(default_factory=list)
    bucket: CountingBucket | None = None


def build(
    mode: str = "real",
    *,
    gen: list[Any] | None = None,
    emb: list[Any] | None = None,
    key: str = "test-key",
    model: str = "model-a",
    embed_model: str = "embed-a",
    cache: MemoryCacheStore | None = None,
    bucket: TokenBucket | None = None,
    monotonic: Any = None,
) -> Harness:
    settings = Settings(
        _env_file=None,
        llm_mode=mode,
        gemini_api_key=key,
        gemini_model=model,
        gemini_embed_model=embed_model,
    )
    models = ScriptedModels(gen or [], emb or [])
    cache = cache if cache is not None else MemoryCacheStore()
    logs = MemoryCallLogStore()
    sleeps: list[float] = []
    counting = CountingBucket() if bucket is None else None
    kwargs: dict[str, Any] = {}
    if monotonic is not None:
        kwargs["monotonic"] = monotonic
    gw = Gateway(
        settings_provider=lambda: settings,
        cache=cache,
        logs=logs,
        client_factory=lambda s: SimpleNamespace(models=models),
        bucket=bucket or counting,
        sleep=sleeps.append,
        **kwargs,
    )
    return Harness(gw, models, cache, logs, sleeps, counting)


def structured(h: Harness, *, user: Any = "announcement text", **overrides: Any):
    args: dict[str, Any] = {
        "purpose": LLMPurpose.EXTRACTION,
        "prompt_version": "extraction/v1",
        "system_instruction": "system rules",
        "user_content": user,
        "schema": Out,
    }
    args.update(overrides)
    return h.gw.generate_structured(**args)


@pytest.fixture(autouse=True)
def _clean() -> Any:
    FakeLLM.clear()
    gateway.reset_gateway()
    yield
    FakeLLM.clear()
    gateway.reset_gateway()


# ---------------------------------------------------------------- real mode: structured ---------


def test_real_call_returns_validated_value_and_logs_one_row() -> None:
    h = build(gen=[resp(VALID)])
    result = structured(h)
    assert result.value == Out(title="Workshop", n=None)
    assert (result.model_id, result.prompt_version, result.cache_hit) == (
        "model-a",
        "extraction/v1",
        False,
    )
    assert len(h.models.generate_calls) == 1
    [row] = h.logs.entries
    assert (row.purpose, row.status, row.cache_hit) == (
        LLMPurpose.EXTRACTION,
        LLMCallStatus.OK,
        False,
    )
    assert (row.model_id, row.prompt_version) == ("model-a", "extraction/v1")
    assert (row.input_tokens, row.output_tokens) == (5, 10)  # 7 candidate + 3 thinking tokens
    assert row.error is None and row.user_id is None


def test_request_uses_the_schema_json_mode_and_no_tools() -> None:
    h = build(gen=[resp(VALID)])
    structured(h, temperature=0.2)
    call = h.models.generate_calls[0]
    config = call["config"]
    assert call["model"] == "model-a" and call["contents"] == "announcement text"
    assert config.response_mime_type == "application/json"
    assert config.response_schema == to_gemini_schema(Out)
    assert config.system_instruction == "system rules"
    assert config.temperature == 0.2
    assert config.tools is None


def test_second_identical_call_is_a_cache_hit() -> None:
    h = build(gen=[resp(VALID)])
    first = structured(h)
    second = structured(h)
    assert (first.cache_hit, second.cache_hit) == (False, True)
    assert second.value == first.value
    assert len(h.models.generate_calls) == 1
    assert [e.cache_hit for e in h.logs.entries] == [False, True]
    assert h.logs.entries[0].input_hash == h.logs.entries[1].input_hash


@pytest.mark.parametrize(
    "change",
    [
        {"user": "other text"},
        {"system_instruction": "other rules"},
        {"temperature": 0.5},
        {"prompt_version": "extraction/v2"},
    ],
)
def test_any_change_of_the_request_misses_the_cache(change: dict[str, Any]) -> None:
    h = build(gen=[resp(VALID), resp(VALID)])
    structured(h)
    structured(h, **change)
    assert len(h.models.generate_calls) == 2


def test_cache_is_keyed_by_model() -> None:
    shared = MemoryCacheStore()
    structured(build(gen=[resp(VALID)], cache=shared, model="model-a"))
    other = build(gen=[resp(VALID)], cache=shared, model="model-b")
    structured(other)
    assert len(other.models.generate_calls) == 1


def test_cacheable_false_neither_reads_nor_writes_the_cache() -> None:
    h = build(gen=[resp(VALID), resp(VALID)])
    structured(h, cacheable=False)
    structured(h, cacheable=False)
    assert len(h.models.generate_calls) == 2 and len(h.cache) == 0


def test_timetable_is_never_cached_and_logs_the_user() -> None:
    user = uuid4()
    h = build(gen=[resp(VALID), resp(VALID)])
    for _ in range(2):
        structured(h, purpose=LLMPurpose.TIMETABLE, prompt_version="timetable/v1", user_id=user)
    assert len(h.models.generate_calls) == 2 and len(h.cache) == 0
    assert [e.user_id for e in h.logs.entries] == [user, user]


def test_user_id_is_not_logged_for_other_purposes() -> None:
    h = build(gen=[resp(VALID)])
    structured(h, user_id=uuid4())
    assert h.logs.entries[0].user_id is None


def test_invalid_output_gets_one_corrective_retry() -> None:
    h = build(gen=[resp(INVALID, prompt=5), resp(VALID, prompt=6)])
    result = structured(h)
    assert result.value.title == "Workshop"
    first, second = (c["contents"] for c in h.models.generate_calls)
    assert first == "announcement text"
    assert second.startswith("announcement text")
    assert "title: Input should be a valid string" in second
    assert "'x'" not in second  # error locations and messages only, never the rejected values
    [row] = h.logs.entries
    assert (row.status, row.input_tokens) == (LLMCallStatus.OK, 11)  # tokens of both requests
    assert h.bucket.acquired == 2


def test_two_invalid_outputs_raise_after_exactly_two_requests() -> None:
    h = build(gen=[resp(INVALID), resp("not json at all")])
    with pytest.raises(LLMOutputInvalidError):
        structured(h)
    assert len(h.models.generate_calls) == 2 and len(h.cache) == 0
    [row] = h.logs.entries
    assert row.status is LLMCallStatus.INVALID_OUTPUT and row.error is not None
    assert "not json" not in row.error


@pytest.mark.parametrize("text", [None, "", "   "])
def test_empty_response_counts_as_invalid(text: str | None) -> None:
    h = build(gen=[resp(text), resp(text)])
    with pytest.raises(LLMOutputInvalidError):
        structured(h)
    assert len(h.models.generate_calls) == 2


# ---------------------------------------------------------------- real mode: retries ------------


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (api_error(429), LLMCallStatus.RATE_LIMITED),
        (api_error(503), LLMCallStatus.ERROR),
        (ReadTimeout("slow"), LLMCallStatus.TIMEOUT),
        (ConnectError("down"), LLMCallStatus.ERROR),
        (api_error(408), LLMCallStatus.TIMEOUT),
    ],
)
def test_transient_failure_is_retried_twice_then_unavailable(
    failure: Exception, status: LLMCallStatus
) -> None:
    h = build(gen=[failure, failure, failure])
    with pytest.raises(LLMUnavailableError):
        structured(h)
    assert len(h.models.generate_calls) == 3
    assert h.sleeps == [1.0, 4.0]
    assert h.bucket.acquired == 3
    [row] = h.logs.entries
    assert row.status is status


def test_a_retry_can_succeed() -> None:
    h = build(gen=[api_error(429), ReadTimeout("slow"), resp(VALID)])
    assert structured(h).value.title == "Workshop"
    assert h.sleeps == [1.0, 4.0]
    [row] = h.logs.entries
    assert row.status is LLMCallStatus.OK


@pytest.mark.parametrize(
    "failure", [api_error(400), api_error(403), api_error(404), RuntimeError("x")]
)
def test_permanent_failure_is_not_retried(failure: Exception) -> None:
    h = build(gen=[failure])
    with pytest.raises(LLMUnavailableError):
        structured(h)
    assert len(h.models.generate_calls) == 1 and h.sleeps == []
    assert h.logs.entries[0].status is LLMCallStatus.ERROR


def test_provider_messages_never_reach_the_log_or_the_user_error() -> None:
    h = build(gen=[api_error(400)])
    with pytest.raises(LLMUnavailableError) as caught:
        structured(h)
    assert h.logs.entries[0].error == "ClientError (400)"
    assert "SECRET" not in repr(h.logs.entries[0]) + caught.value.message_vi


def test_quota_refusal_raises_without_calling_the_api() -> None:
    h = build(gen=[resp(VALID)], bucket=RefusingBucket(5))
    with pytest.raises(LLMUnavailableError):
        structured(h)
    assert h.models.generate_calls == []
    assert h.logs.entries[0].status is LLMCallStatus.RATE_LIMITED


@pytest.mark.parametrize(("key", "model"), [("", "model-a"), ("k", "")])
def test_missing_key_or_model_in_real_mode_raises_without_a_client(key: str, model: str) -> None:
    h = build(gen=[resp(VALID)], key=key, model=model)
    with pytest.raises(LLMUnavailableError):
        structured(h)
    assert h.models.generate_calls == []
    assert h.logs.entries[0].status is LLMCallStatus.ERROR


def test_latency_is_measured_with_the_injected_clock() -> None:
    ticks = itertools.count()
    h = build(gen=[resp(VALID)], monotonic=lambda: next(ticks) * 0.25)
    structured(h)
    assert h.logs.entries[0].latency_ms == 250


def test_binary_parts_are_sent_as_parts_and_never_logged() -> None:
    h = build(gen=[resp(VALID)])
    with capture_payloads() as seen:
        structured(h, user=[Part(mime_type="image/png", data=b"PNGBYTES")])
    contents = h.models.generate_calls[0]["contents"]
    assert isinstance(contents, list) and len(contents) == 1
    assert seen[0].user_content == "[1 binary part(s): image/png]"
    assert "PNGBYTES" not in repr(h.logs.entries)


# ---------------------------------------------------------------- replay mode --------------------


def test_replay_serves_the_cache_and_never_builds_a_client() -> None:
    warm = build(gen=[resp(VALID)])
    structured(warm)

    def boom(_: Settings) -> Any:
        raise AssertionError("replay must not create a client")

    replay = build("replay", cache=warm.cache)
    replay.gw._client_factory = boom
    result = structured(replay)
    assert result.cache_hit is True and result.value.title == "Workshop"
    assert replay.logs.entries[0].cache_hit is True


def test_replay_miss_raises_unavailable() -> None:
    replay = build("replay")
    with pytest.raises(LLMUnavailableError):
        structured(replay)
    assert replay.models.generate_calls == []
    assert replay.logs.entries[0].status is LLMCallStatus.ERROR


def test_replay_works_without_key_or_model_settings_for_the_same_cache_key() -> None:
    warm = build(gen=[resp(VALID)], model="model-a")
    structured(warm)
    replay = build("replay", cache=warm.cache, key="", model="model-a")
    assert structured(replay).cache_hit is True


# ---------------------------------------------------------------- fake mode ---------------------


def test_fake_mode_answers_from_registered_rules_without_touching_the_cache() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, Out(title="Fake", n=3))
    h = build("fake")
    result = structured(h)
    assert result.value == Out(title="Fake", n=3)
    assert (result.model_id, result.cache_hit) == ("fake", False)
    assert len(h.cache) == 0 and h.models.generate_calls == []
    [row] = h.logs.entries
    assert (row.model_id, row.status) == ("fake", LLMCallStatus.OK)


def test_fake_matcher_sees_the_prompt_text() -> None:
    FakeLLM.register(
        LLMPurpose.EXTRACTION, lambda r: "workshop" in r.user_content, {"title": "W", "n": None}
    )
    h = build("fake")
    assert structured(h, user="a workshop today").value.title == "W"
    with pytest.raises(LLMUnavailableError):
        structured(h, user="a seminar")


def test_fake_mode_without_an_answer_is_unavailable_and_logged() -> None:
    h = build("fake")
    with pytest.raises(LLMUnavailableError) as caught:
        structured(h)
    assert "fake_digest" in (caught.value.details or {})
    assert h.logs.entries[0].status is LLMCallStatus.ERROR


def test_fake_answer_is_validated_like_a_real_one() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, {"title": 5})
    h = build("fake")
    with pytest.raises(LLMOutputInvalidError):
        structured(h)
    assert h.logs.entries[0].status is LLMCallStatus.INVALID_OUTPUT


def test_fake_mode_needs_no_key() -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, {"title": "x", "n": None})
    h = build("fake", key="", model="", embed_model="")
    assert structured(h).value.title == "x"


# ---------------------------------------------------------------- payload observers -------------


@pytest.mark.parametrize("mode", ["real", "fake", "replay"])
def test_observers_see_the_prompt_in_every_mode(mode: str) -> None:
    FakeLLM.register(LLMPurpose.EXTRACTION, None, {"title": "x", "n": None})
    h = build(mode, gen=[resp(VALID)])
    expected_error = pytest.raises(LLMUnavailableError) if mode == "replay" else nullcontext()
    with capture_payloads() as seen, expected_error:
        structured(h)
    [payload] = seen
    assert payload.mode == mode and payload.user_content == "announcement text"
    assert (payload.purpose, payload.schema_name, payload.system_instruction) == (
        LLMPurpose.EXTRACTION,
        "Out",
        "system rules",
    )


def test_observers_also_see_cache_hits() -> None:
    h = build(gen=[resp(VALID)])
    structured(h)
    with capture_payloads() as seen:
        structured(h)
    assert len(seen) == 1


# ---------------------------------------------------------------- generate_text -----------------


def text_call(h: Harness, **overrides: Any):
    args: dict[str, Any] = {
        "purpose": LLMPurpose.CHANGE_SUMMARY,
        "prompt_version": "change_summary/v1",
        "system_instruction": "sys",
        "user_content": "changes",
    }
    args.update(overrides)
    return h.gw.generate_text(**args)


def test_generate_text_real_and_cached() -> None:
    h = build(gen=[resp("Giờ bắt đầu đã đổi.")])
    first, second = text_call(h), text_call(h)
    assert (first.value, first.cache_hit, second.cache_hit) == ("Giờ bắt đầu đã đổi.", False, True)
    config = h.models.generate_calls[0]["config"]
    assert config.response_schema is None and config.response_mime_type is None
    assert config.temperature == 0.3 and config.tools is None
    assert len(h.models.generate_calls) == 1


@pytest.mark.parametrize("text", [None, "", "  "])
def test_generate_text_rejects_empty_output(text: str | None) -> None:
    h = build(gen=[resp(text)])
    with pytest.raises(LLMOutputInvalidError):
        text_call(h)
    assert h.logs.entries[0].status is LLMCallStatus.INVALID_OUTPUT


def test_generate_text_fake_and_retries() -> None:
    FakeLLM.register(LLMPurpose.CHANGE_SUMMARY, None, "fake summary")
    assert text_call(build("fake")).value == "fake summary"
    FakeLLM.register(LLMPurpose.CHANGE_SUMMARY, None, {"not": "text"})
    with pytest.raises(LLMOutputInvalidError):
        text_call(build("fake"))
    h = build(gen=[api_error(503), resp("ok")])
    assert text_call(h).value == "ok" and h.sleeps == [1.0]


# ---------------------------------------------------------------- embeddings -------------------


def norm(vector: list[float]) -> float:
    return math.sqrt(sum(x * x for x in vector))


def test_embeddings_are_768_dim_unit_vectors_in_input_order() -> None:
    h = build(emb=[emb_resp(2)])
    vectors = h.gw.embed_texts(["Workshop", "Hội thảo"], task="similarity")
    assert [len(v) for v in vectors] == [768, 768]
    assert all(math.isclose(norm(v), 1.0, rel_tol=1e-9) for v in vectors)
    call = h.models.embed_calls[0]
    assert call["model"] == "embed-a" and call["contents"] == ["Workshop", "Hội thảo"]
    assert call["config"].task_type == "SEMANTIC_SIMILARITY"
    assert call["config"].output_dimensionality == 768


@pytest.mark.parametrize(
    ("task", "expected"),
    [("retrieval_document", "RETRIEVAL_DOCUMENT"), ("retrieval_query", "RETRIEVAL_QUERY")],
)
def test_embedding_task_types(task: str, expected: str) -> None:
    h = build(emb=[emb_resp(1)])
    h.gw.embed_texts(["x"], task=task)  # type: ignore[arg-type]
    assert h.models.embed_calls[0]["config"].task_type == expected


def test_embeddings_are_sent_in_batches_of_at_most_100() -> None:
    texts = [f"text {i}" for i in range(250)]
    h = build(emb=[emb_resp(100), emb_resp(100), emb_resp(50)])
    vectors = h.gw.embed_texts(texts, task="retrieval_document")
    assert [len(c["contents"]) for c in h.models.embed_calls] == [100, 100, 50]
    assert len(vectors) == 250 and len(h.cache) == 250
    assert [e.status for e in h.logs.entries] == [LLMCallStatus.OK] * 3  # one row per API request
    assert all(
        e.purpose is LLMPurpose.EMBEDDING and e.prompt_version is None for e in h.logs.entries
    )


def test_second_embedding_call_is_served_from_the_cache() -> None:
    h = build(emb=[emb_resp(2)])
    first = h.gw.embed_texts(["a", "b"], task="similarity")
    second = h.gw.embed_texts(["a", "b"], task="similarity")
    assert second == first and len(h.models.embed_calls) == 1
    assert [e.cache_hit for e in h.logs.entries] == [False, True]


def test_only_missing_texts_are_sent_and_duplicates_once() -> None:
    h = build(emb=[emb_resp(1), emb_resp(1, offset=3)])
    h.gw.embed_texts(["a"], task="similarity")
    vectors = h.gw.embed_texts(["a", "b", "a"], task="similarity")
    assert h.models.embed_calls[1]["contents"] == ["b"]
    assert vectors[0] == vectors[2] != vectors[1]


def test_text_is_normalized_before_caching_and_task_is_part_of_the_key() -> None:
    h = build(emb=[emb_resp(1), emb_resp(1)])
    h.gw.embed_texts(["a"], task="similarity")
    h.gw.embed_texts([" a\n"], task="similarity")
    assert len(h.models.embed_calls) == 1
    h.gw.embed_texts(["a"], task="retrieval_query")
    assert len(h.models.embed_calls) == 2


def test_empty_input_makes_no_call_and_no_log() -> None:
    h = build()
    assert h.gw.embed_texts([], task="similarity") == []
    assert h.logs.entries == []


def test_unknown_task_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="task"):
        build().gw.embed_texts(["x"], task="bogus")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad", [emb_resp(1, dims=10), emb_resp(2), SimpleNamespace(embeddings=None)]
)
def test_wrong_embedding_shape_is_invalid_output(bad: Any) -> None:
    h = build(emb=[bad])
    with pytest.raises(LLMOutputInvalidError):
        h.gw.embed_texts(["only one"], task="similarity")
    assert h.logs.entries[0].status is LLMCallStatus.INVALID_OUTPUT and len(h.cache) == 0


def test_embedding_retries_and_missing_embed_model() -> None:
    h = build(emb=[api_error(429), emb_resp(1)])
    h.gw.embed_texts(["a"], task="similarity")
    assert h.sleeps == [1.0]
    broken = build(embed_model="")
    with pytest.raises(LLMUnavailableError):
        broken.gw.embed_texts(["a"], task="similarity")


def test_embeddings_fake_and_replay() -> None:
    fake = build("fake")
    vectors = fake.gw.embed_texts(["a b", "c"], task="similarity")
    assert all(len(v) == 768 and math.isclose(norm(v), 1.0, rel_tol=1e-9) for v in vectors)
    assert len(fake.logs.entries) == 1 and len(fake.cache) == 0
    warm = build(emb=[emb_resp(1)])
    expected = warm.gw.embed_texts(["a"], task="similarity")
    replay = build("replay", cache=warm.cache)
    assert replay.gw.embed_texts(["a"], task="similarity") == expected
    with pytest.raises(LLMUnavailableError):
        replay.gw.embed_texts(["never seen"], task="similarity")


# ---------------------------------------------------------------- helpers and module API --------


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (api_error(429), (True, LLMCallStatus.RATE_LIMITED)),
        (api_error(500), (True, LLMCallStatus.ERROR)),
        (api_error(400), (False, LLMCallStatus.ERROR)),
        (ConnectTimeout("t"), (True, LLMCallStatus.TIMEOUT)),
        (ConnectError("c"), (True, LLMCallStatus.ERROR)),
        (ConnectionResetError(), (True, LLMCallStatus.ERROR)),
        (ValueError("bug"), (False, LLMCallStatus.ERROR)),
    ],
)
def test_classify_error(exc: Exception, expected: tuple[bool, LLMCallStatus]) -> None:
    assert _classify_error(exc) == expected


@pytest.mark.parametrize(
    ("mode", "key", "model", "embed", "expected"),
    [
        ("fake", "", "", "", "fake"),
        ("replay", "", "", "", "replay"),
        ("real", "k", "m", "e", "ok"),
        ("real", "", "m", "e", "misconfigured"),
        ("real", "k", "", "e", "misconfigured"),
        ("real", "k", "m", "", "misconfigured"),
    ],
)
def test_llm_status(mode: str, key: str, model: str, embed: str, expected: str) -> None:
    settings = Settings(
        _env_file=None,
        llm_mode=mode,
        gemini_api_key=key,
        gemini_model=model,
        gemini_embed_model=embed,
    )
    assert llm_status(settings) == expected


def test_public_signatures_match_doc_03() -> None:
    structured_sig = inspect.signature(gateway.generate_structured)
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in structured_sig.parameters.values())
    assert list(structured_sig.parameters) == [
        "purpose",
        "prompt_version",
        "system_instruction",
        "user_content",
        "schema",
        "temperature",
        "cacheable",
        "user_id",
        "timeout_seconds",
    ]
    assert structured_sig.parameters["temperature"].default == 0.1
    assert structured_sig.parameters["timeout_seconds"].default is None
    text_sig = inspect.signature(gateway.generate_text)
    assert list(text_sig.parameters) == [
        "purpose",
        "prompt_version",
        "system_instruction",
        "user_content",
        "temperature",
        "cacheable",
    ]
    assert text_sig.parameters["temperature"].default == 0.3
    embed_sig = inspect.signature(gateway.embed_texts)
    assert list(embed_sig.parameters) == ["texts", "task"]
    assert embed_sig.parameters["task"].kind is inspect.Parameter.KEYWORD_ONLY
    assert callable(gateway.load_prompt)


def test_module_functions_use_the_installed_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "fake")
    get_settings.cache_clear()
    try:
        stores = gateway.install_memory_stores()
        FakeLLM.register(LLMPurpose.EXTRACTION, None, {"title": "x", "n": None})
        result = gateway.generate_structured(
            purpose=LLMPurpose.EXTRACTION,
            prompt_version="extraction/v1",
            system_instruction="s",
            user_content="u",
            schema=Out,
        )
        assert result.value.title == "x"
        assert len(stores.logs.entries) == 1
        assert gateway.get_gateway() is gateway.get_gateway()
    finally:
        get_settings.cache_clear()


def test_errors_are_recognised_by_class_name_not_by_package() -> None:
    assert ConnectTimeout.__module__ == __name__  # not httpx, not httpx2
    assert _classify_error(ConnectTimeout("t")) == (True, LLMCallStatus.TIMEOUT)
    assert _classify_error(ConnectTimeoutHelper("t")) == (False, LLMCallStatus.ERROR)


@pytest.mark.parametrize("package", ["httpx", "httpx2"])
def test_real_http_library_exceptions_are_recognised(package: str) -> None:
    lib = pytest.importorskip(package)
    assert _classify_error(lib.ConnectTimeout("t")) == (True, LLMCallStatus.TIMEOUT)
    assert _classify_error(lib.ReadTimeout("t")) == (True, LLMCallStatus.TIMEOUT)
    assert _classify_error(lib.ConnectError("c")) == (True, LLMCallStatus.ERROR)


@pytest.mark.parametrize("scripted", [api_error(429), resp(INVALID)])
def test_bounded_generation_makes_one_attempt(scripted: Any) -> None:
    h = build(gen=[scripted], monotonic=lambda: 0.0)
    expected = LLMUnavailableError if isinstance(scripted, Exception) else LLMOutputInvalidError
    with pytest.raises(expected):
        structured(h, timeout_seconds=1.25)
    assert len(h.models.generate_calls) == 1
    options = h.models.generate_calls[0]["config"].http_options
    assert options.timeout == 1250
    assert options.headers == {"X-Server-Timeout": "30"}
    assert options.retry_options.attempts == 1
    assert h.sleeps == []
