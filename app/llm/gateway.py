"""The shared gateway to TypeSafe Jev and Gemini (docs/03 §6).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk C)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Flow of one call (M01 §7), per `LLM_MODE`:
- `fake`:   registered fake answer or recorded fixture; the cache is not used.
- `replay`: the `llm_cache` table only; a miss raises `LLMUnavailableError`.
- `real`:   cache hit -> return; otherwise Gemini with the transport and validation retries below.
Every call writes exactly one `llm_call_logs` row (no prompt text, no personal data) in the
gateway's own session. Payload observers (M3's privacy fixture) see every prompt first.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal, NoReturn
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.core.timeutil import now
from app.llm._sdk import genai, genai_errors, genai_types
from app.llm.cache import (
    CacheEntry,
    CacheStore,
    MemoryCacheStore,
    SqlCacheStore,
    canonical_json,
    compute_cache_key,
    input_digest,
    normalize_embedding_input,
    normalize_input,
)
from app.llm.embeddings import (
    EMBEDDING_DIMS,
    MAX_EMBED_BATCH,
    TASK_TYPES,
    batched,
    extract_vectors,
)
from app.llm.fake import FakeLLM, FakeRequest, fake_embedding
from app.llm.logging import (
    CallLogStore,
    GatewayPayload,
    MemoryCallLogStore,
    SqlCallLogStore,
    describe_parts,
    make_log_entry,
    notify_payload_observers,
    write_call_log,
)
from app.llm.prompts import load_prompt
from app.llm.quota import TokenBucket
from app.llm.schema import LLMResult, Part, PromptTemplate, to_gemini_schema
from app.llm.typesafe import (
    SYSTEM_ONE_URL,
    SystemOneRequest,
    SystemOneResponse,
    TypeSafeHTTPError,
    retry_after_seconds,
)

__all__ = [
    "Gateway",
    "LLMResult",
    "PromptTemplate",
    "embed_texts",
    "evaluate_jev",
    "generate_structured",
    "generate_text",
    "get_gateway",
    "install_memory_stores",
    "llm_status",
    "load_prompt",
    "reset_gateway",
    "set_gateway",
]

REQUEST_TIMEOUT_MS = 30_000  # doc 03 §6: 30 s (google-genai HttpOptions.timeout is in milliseconds)
RETRY_DELAYS_SECONDS = (1.0, 4.0)  # 429 / 5xx / timeout: 2 retries after 1 s and 4 s
MAX_QUOTA_WAIT_SECONDS = 10.0
_MAX_CORRECTION_CHARS = 1000


class _CallFailed(Exception):
    """A Gemini request failed for good (private; always converted to LLMUnavailableError)."""

    def __init__(self, status: LLMCallStatus, cause: BaseException | None) -> None:
        super().__init__(status.value)
        self.status = status
        self.cause = cause


@dataclass
class _Usage:
    """Token counts summed over the requests of one call (None until the API reports them)."""

    input_tokens: int | None = None
    output_tokens: int | None = None

    def add(self, response: Any) -> None:
        """Add `response.usage_metadata`; output counts include "thinking" tokens."""
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return
        prompt = getattr(meta, "prompt_token_count", None)
        out = getattr(meta, "candidates_token_count", None)
        thoughts = getattr(meta, "thoughts_token_count", None)
        if isinstance(prompt, int):
            self.input_tokens = (self.input_tokens or 0) + prompt
        if isinstance(out, int) or isinstance(thoughts, int):
            self.output_tokens = (
                (self.output_tokens or 0)
                + (out if isinstance(out, int) else 0)
                + (thoughts if isinstance(thoughts, int) else 0)
            )


@dataclass(frozen=True)
class _Ctx:
    """What the log row of one call needs."""

    purpose: LLMPurpose
    model_id: str
    prompt_version: str | None
    input_hash: str
    started: float
    user_id: UUID | None


# The HTTP library of the SDK may be `httpx` or a renamed copy (the T1.6 timeout probe raised
# `httpx2.ConnectTimeout`), so network errors are recognised by CLASS NAME along the MRO, not by
# `isinstance` against one package.
_TIMEOUT_CLASS_NAMES = frozenset(
    {"TimeoutException", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout"}
)
_TRANSPORT_CLASS_NAMES = frozenset(
    {
        "TransportError",
        "NetworkError",
        "ConnectError",
        "ReadError",
        "WriteError",
        "ProtocolError",
        "RemoteProtocolError",
        "ProxyError",
    }
)


def _class_names(exc: BaseException) -> frozenset[str]:
    """Names of the exception's class and all its base classes (package-independent)."""
    return frozenset(cls.__name__ for cls in type(exc).__mro__)


def _classify_error(exc: BaseException) -> tuple[bool, LLMCallStatus]:
    """Return (retryable, log status) for an exception raised by a Gemini request.

    >>> _classify_error(TimeoutError())
    (True, <LLMCallStatus.TIMEOUT: 'timeout'>)
    >>> _classify_error(RuntimeError("closed"))
    (False, <LLMCallStatus.ERROR: 'error'>)
    """
    if isinstance(exc, genai_errors.APIError):
        code = exc.code
        if code == 429:
            return True, LLMCallStatus.RATE_LIMITED
        if code == 408:
            return True, LLMCallStatus.TIMEOUT
        if isinstance(code, int) and code >= 500:
            return True, LLMCallStatus.ERROR
        return False, LLMCallStatus.ERROR
    names = _class_names(exc)
    if isinstance(exc, TimeoutError) or names & _TIMEOUT_CLASS_NAMES:
        return True, LLMCallStatus.TIMEOUT
    if isinstance(exc, ConnectionError) or names & _TRANSPORT_CLASS_NAMES:
        return True, LLMCallStatus.ERROR
    return False, LLMCallStatus.ERROR


def _correction_text(exc: BaseException) -> str:
    """Text appended to the prompt for the single corrective retry: error locations and messages
    only (never the input values)."""
    if isinstance(exc, ValidationError):
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()
        )
    else:
        details = str(exc) or type(exc).__name__
    return (
        "\n\nYour previous answer was rejected: "
        f"{details[:_MAX_CORRECTION_CHARS]}. "
        "Answer again with ONLY valid JSON that matches the schema."
    )


def _generate_with_timeout(
    remaining: float,
    *,
    send: Callable[..., Any],
    config: genai_types.GenerateContentConfig,
) -> Any:
    """Set the per-call SDK timeout and disable SDK retries for Gemini assist."""
    # google-genai otherwise copies the short client timeout into X-Server-Timeout.
    # Gemini rejects that header for short assist budgets. Keep the normal server
    # deadline and enforce the remaining budget at the client.
    options = genai_types.HttpOptions(
        timeout=max(1, int(remaining * 1000)),
        headers={"X-Server-Timeout": str(REQUEST_TIMEOUT_MS // 1000)},
        retry_options=genai_types.HttpRetryOptions(attempts=1),
    )
    return send(config=config.model_copy(update={"http_options": options}))


class Gateway:
    """The gateway with injectable collaborators (tests pass fakes; production uses defaults)."""

    def __init__(
        self,
        *,
        settings_provider: Callable[[], Settings] = get_settings,
        cache: CacheStore | None = None,
        logs: CallLogStore | None = None,
        client_factory: Callable[[Settings], Any] | None = None,
        bucket: TokenBucket | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings_provider = settings_provider
        self._cache: CacheStore = cache if cache is not None else SqlCacheStore()
        self._logs: CallLogStore = logs if logs is not None else SqlCallLogStore()
        self._client_factory = client_factory or _default_client_factory
        self._bucket = bucket
        self._typesafe_bucket: TokenBucket | None = None
        self._sleep = sleep
        self._monotonic = monotonic
        self._client: Any = None
        self._lock = threading.Lock()

    # ----- public operations -------------------------------------------------------------

    def evaluate_jev(
        self,
        *,
        prompt_version: str,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
        timeout_seconds: float | None = None,
    ) -> LLMResult[SystemOneResponse]:
        """Evaluate typed questions about allowlisted public activity data with Jev."""
        started = self._monotonic()
        settings = self._settings_provider()
        mode = settings.llm_mode
        model_id = settings.typesafe_model
        try:
            request = SystemOneRequest(model=model_id, state=state, questions=questions)
            body = request.serialize()
        except ValueError:
            raise LLMOutputInvalidError() from None
        normalized = "typesafe/systemone:" + body
        purpose = (
            LLMPurpose.DRL_TAGGER
            if prompt_version.startswith("drl_tagger/")
            else LLMPurpose.EXTRACTION
        )
        cache_key = compute_cache_key(
            purpose=purpose,
            model_id=model_id,
            prompt_version=prompt_version,
            normalized_input=normalized,
        )
        ctx = _Ctx(purpose, model_id, prompt_version, cache_key, started, None)
        schema_name = SystemOneResponse.__name__
        self._observe(purpose, prompt_version, "", body, schema_name, mode)

        if mode == "fake":
            data = self._fake_answer(ctx, "", body, schema_name, normalized)
            value = self._validate_jev(ctx, request, data)
            self._record(ctx, LLMCallStatus.OK)
            return self._jev_result(ctx, value, prompt_version, cache_hit=False)

        hit = self._cache.get(cache_key)
        cached = _validate_json(SystemOneResponse, hit.response_json) if hit else None
        if cached is not None and cached.matches(request):
            self._record(ctx, LLMCallStatus.OK, cache_hit=True)
            return self._jev_result(ctx, cached, prompt_version, cache_hit=True)
        key = settings.typesafe_api_key.get_secret_value().strip()
        if mode == "replay" or not key:
            self._fail(ctx, LLMCallStatus.ERROR, None, _Usage())

        budget = settings.jev_extraction_timeout_seconds
        if timeout_seconds is not None:
            budget = min(budget, timeout_seconds)
        response = self._send_jev(ctx, settings, body, key, started + budget)
        try:
            data = response.json()
        except ValueError:
            self._record(ctx, LLMCallStatus.INVALID_OUTPUT)
            raise LLMOutputInvalidError() from None
        value = self._validate_jev(ctx, request, data)
        self._cache.put(
            CacheEntry(
                cache_key=cache_key,
                purpose=purpose,
                model_id=model_id,
                prompt_version=prompt_version,
                response_json=value.model_dump(mode="json"),
            )
        )
        usage = _Usage(value.usage.input_tokens, value.usage.output_tokens)
        self._record(ctx, LLMCallStatus.OK, usage=usage)
        return self._jev_result(ctx, value, prompt_version, cache_hit=False)

    def generate_structured[T: BaseModel](
        self,
        *,
        purpose: LLMPurpose,
        prompt_version: str,
        system_instruction: str,
        user_content: str | list[Part],
        schema: type[T],
        temperature: float = 0.1,
        cacheable: bool = True,
        user_id: UUID | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResult[T]:
        """Ask for validated JSON. A supplied budget permits one live request (docs/03 §6)."""
        settings = self._settings_provider()
        mode = settings.llm_mode
        schema_json = to_gemini_schema(schema)
        normalized = normalize_input(
            system_instruction=system_instruction,
            user_content=user_content,
            schema_json=schema_json,
            temperature=temperature,
        )
        ctx = self._context(settings, purpose, prompt_version, normalized, user_id)
        self._observe(
            purpose, prompt_version, system_instruction, user_content, schema.__name__, mode
        )
        result_type = LLMResult[schema]  # type: ignore[valid-type]

        def build(value: T, *, cache_hit: bool) -> LLMResult[T]:
            return result_type(
                value=value,
                model_id=ctx.model_id,
                prompt_version=prompt_version,
                cache_hit=cache_hit,
                latency_ms=self._elapsed_ms(ctx),
            )

        if mode == "fake":
            answer = self._fake_answer(
                ctx, system_instruction, user_content, schema.__name__, normalized
            )
            value = self._validate_or_fail(ctx, schema, answer, _Usage())
            self._record(ctx, LLMCallStatus.OK)
            return build(value, cache_hit=False)

        use_cache = cacheable and purpose is not LLMPurpose.TIMETABLE
        if use_cache:
            hit = self._cache.get(ctx.input_hash)
            cached = _validate_json(schema, hit.response_json) if hit else None
            if cached is not None:
                self._record(ctx, LLMCallStatus.OK, cache_hit=True)
                return build(cached, cache_hit=True)
        if mode == "replay":
            self._fail(ctx, LLMCallStatus.ERROR, None, _Usage())
        self._require_configured(ctx, settings, need_embed=False)

        usage = _Usage()
        extra: str | None = None
        value: T | None = None
        attempts = 1 if timeout_seconds is not None else 2
        for attempt in range(1, attempts + 1):
            config = genai_types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=temperature,
                response_mime_type="application/json",
                response_schema=schema_json,
            )
            contents = _contents(user_content, extra)
            client = self._get_client(settings)
            send = partial(client.models.generate_content, model=ctx.model_id, contents=contents)
            if timeout_seconds is None:
                response = self._send(ctx, usage, partial(send, config=config))
            else:
                bounded = partial(_generate_with_timeout, send=send, config=config)
                response = self._send_bounded(ctx, settings, timeout_seconds, bounded)
            usage.add(response)
            try:
                text = getattr(response, "text", None)
                if not text:
                    raise ValueError("empty response")
                value = schema.model_validate_json(text)
                break
            except ValueError as exc:  # pydantic's ValidationError is a ValueError
                if attempt == attempts:
                    self._record(ctx, LLMCallStatus.INVALID_OUTPUT, usage=usage, error=exc)
                    raise LLMOutputInvalidError() from None
                extra = _correction_text(exc)
        assert value is not None
        if use_cache:
            self._cache.put(
                CacheEntry(
                    cache_key=ctx.input_hash,
                    purpose=purpose,
                    model_id=ctx.model_id,
                    prompt_version=prompt_version,
                    response_json=value.model_dump(mode="json"),
                )
            )
        self._record(ctx, LLMCallStatus.OK, usage=usage)
        return build(value, cache_hit=False)

    def generate_text(
        self,
        *,
        purpose: LLMPurpose,
        prompt_version: str,
        system_instruction: str,
        user_content: str,
        temperature: float = 0.3,
        cacheable: bool = True,
    ) -> LLMResult[str]:
        """[service] Ask the model for plain text (P1 change summary). No validation retry."""
        settings = self._settings_provider()
        mode = settings.llm_mode
        normalized = normalize_input(
            system_instruction=system_instruction,
            user_content=user_content,
            schema_json=None,
            temperature=temperature,
        )
        ctx = self._context(settings, purpose, prompt_version, normalized, None)
        self._observe(purpose, prompt_version, system_instruction, user_content, None, mode)

        def build(value: str, *, cache_hit: bool) -> LLMResult[str]:
            return LLMResult[str](
                value=value,
                model_id=ctx.model_id,
                prompt_version=prompt_version,
                cache_hit=cache_hit,
                latency_ms=self._elapsed_ms(ctx),
            )

        if mode == "fake":
            answer = self._fake_answer(ctx, system_instruction, user_content, None, normalized)
            if not isinstance(answer, str) or not answer:
                self._record(ctx, LLMCallStatus.INVALID_OUTPUT)
                raise LLMOutputInvalidError()
            self._record(ctx, LLMCallStatus.OK)
            return build(answer, cache_hit=False)

        use_cache = cacheable and purpose is not LLMPurpose.TIMETABLE
        if use_cache:
            hit = self._cache.get(ctx.input_hash)
            if hit is not None and isinstance(hit.response_json, str):
                self._record(ctx, LLMCallStatus.OK, cache_hit=True)
                return build(hit.response_json, cache_hit=True)
        if mode == "replay":
            self._fail(ctx, LLMCallStatus.ERROR, None, _Usage())
        self._require_configured(ctx, settings, need_embed=False)

        usage = _Usage()
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction, temperature=temperature
        )
        client = self._get_client(settings)
        response = self._send(
            ctx,
            usage,
            partial(
                client.models.generate_content,
                model=ctx.model_id,
                contents=user_content,
                config=config,
            ),
        )
        usage.add(response)
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            self._record(ctx, LLMCallStatus.INVALID_OUTPUT, usage=usage)
            raise LLMOutputInvalidError()
        if use_cache:
            self._cache.put(
                CacheEntry(
                    cache_key=ctx.input_hash,
                    purpose=purpose,
                    model_id=ctx.model_id,
                    prompt_version=prompt_version,
                    response_json=text,
                )
            )
        self._record(ctx, LLMCallStatus.OK, usage=usage)
        return build(text, cache_hit=False)

    def embed_texts(
        self,
        texts: list[str],
        *,
        task: Literal["similarity", "retrieval_document", "retrieval_query"],
    ) -> list[list[float]]:
        """[service] 768-dimensional L2-normalized vectors, in the order of `texts`.

        Cached per text. Real mode sends only the cache misses, once each, in batches of at most
        100 (one log row per API request; one row with cache_hit for a call served from cache).
        """
        if task not in TASK_TYPES:
            raise ValueError(f"unknown embedding task {task!r}")
        if not texts:
            return []
        settings = self._settings_provider()
        mode = settings.llm_mode
        purpose = LLMPurpose.EMBEDDING
        model_id = "fake" if mode == "fake" else settings.gemini_embed_model
        keys = [
            compute_cache_key(
                purpose=purpose,
                model_id=model_id,
                prompt_version=None,
                normalized_input=normalize_embedding_input(t, task=task, dims=EMBEDDING_DIMS),
            )
            for t in texts
        ]
        call_hash = compute_cache_key(
            purpose=purpose,
            model_id=model_id,
            prompt_version=None,
            normalized_input=canonical_json(keys),
        )
        ctx = _Ctx(purpose, model_id, None, call_hash, self._monotonic(), None)
        self._observe(purpose, None, "", "\n".join(texts), None, mode)

        if mode == "fake":
            vectors = [fake_embedding(t) for t in texts]
            self._record(ctx, LLMCallStatus.OK)
            return vectors

        found: dict[str, list[float]] = {}
        for key in dict.fromkeys(keys):
            hit = self._cache.get(key)
            vector = _cached_vector(hit)
            if vector is not None:
                found[key] = vector
        missing = [
            (k, t) for k, t in dict.fromkeys(zip(keys, texts, strict=True)) if k not in found
        ]

        if not missing:
            self._record(ctx, LLMCallStatus.OK, cache_hit=True)
            return [found[k] for k in keys]
        if mode == "replay":
            self._fail(ctx, LLMCallStatus.ERROR, None, _Usage())
        self._require_configured(ctx, settings, need_embed=True)

        client = self._get_client(settings)
        config = genai_types.EmbedContentConfig(
            task_type=TASK_TYPES[task], output_dimensionality=EMBEDDING_DIMS
        )
        for batch in batched(missing, MAX_EMBED_BATCH):
            batch_texts = [t for _, t in batch]
            batch_ctx = _Ctx(
                purpose,
                model_id,
                None,
                compute_cache_key(
                    purpose=purpose,
                    model_id=model_id,
                    prompt_version=None,
                    normalized_input=canonical_json([k for k, _ in batch]),
                ),
                self._monotonic(),
                None,
            )
            usage = _Usage()
            response = self._send(
                batch_ctx,
                usage,
                partial(
                    client.models.embed_content,
                    model=model_id,
                    contents=batch_texts,
                    config=config,
                ),
            )
            try:
                vectors = extract_vectors(response, len(batch))
            except ValueError as exc:
                self._record(batch_ctx, LLMCallStatus.INVALID_OUTPUT, error=exc)
                raise LLMOutputInvalidError() from exc
            for (key, _), vector in zip(batch, vectors, strict=True):
                found[key] = vector
                self._cache.put(
                    CacheEntry(
                        cache_key=key,
                        purpose=purpose,
                        model_id=model_id,
                        prompt_version=None,
                        response_json=vector,
                    )
                )
            self._record(batch_ctx, LLMCallStatus.OK)
        return [found[k] for k in keys]

    # ----- internals -----------------------------------------------------------------------

    def _context(
        self,
        settings: Settings,
        purpose: LLMPurpose,
        prompt_version: str,
        normalized: str,
        user_id: UUID | None,
    ) -> _Ctx:
        model_id = "fake" if settings.llm_mode == "fake" else settings.gemini_model
        key = compute_cache_key(
            purpose=purpose,
            model_id=model_id,
            prompt_version=prompt_version,
            normalized_input=normalized,
        )
        return _Ctx(purpose, model_id, prompt_version, key, self._monotonic(), user_id)

    def _elapsed_ms(self, ctx: _Ctx) -> int:
        return max(0, int((self._monotonic() - ctx.started) * 1000))

    def _record(
        self,
        ctx: _Ctx,
        status: LLMCallStatus,
        *,
        cache_hit: bool = False,
        usage: _Usage | None = None,
        error: BaseException | None = None,
    ) -> None:
        """Write the single log row of a call (own session; never raises)."""
        write_call_log(
            self._logs,
            make_log_entry(
                purpose=ctx.purpose,
                model_id=ctx.model_id or "unconfigured",
                prompt_version=ctx.prompt_version,
                input_hash=ctx.input_hash,
                cache_hit=cache_hit,
                latency_ms=self._elapsed_ms(ctx),
                status=status,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                error=error,
                user_id=ctx.user_id,
            ),
        )

    def _fail(
        self,
        ctx: _Ctx,
        status: LLMCallStatus,
        cause: BaseException | None,
        usage: _Usage,
    ) -> NoReturn:
        """Log the call as failed and raise LLMUnavailableError."""
        self._record(ctx, status, usage=usage, error=cause)
        raise LLMUnavailableError() from cause

    def _require_configured(self, ctx: _Ctx, settings: Settings, *, need_embed: bool) -> None:
        """Real mode needs a key and a model; otherwise the call fails (the app still starts)."""
        model = settings.gemini_embed_model if need_embed else settings.gemini_model
        if not settings.gemini_api_key.get_secret_value() or not model:
            self._fail(ctx, LLMCallStatus.ERROR, None, _Usage())

    def _observe(
        self,
        purpose: LLMPurpose,
        prompt_version: str | None,
        system_instruction: str,
        user_content: str | list[Part],
        schema_name: str | None,
        mode: str,
    ) -> None:
        notify_payload_observers(
            GatewayPayload(
                purpose=purpose,
                prompt_version=prompt_version,
                system_instruction=system_instruction,
                user_content=user_content
                if isinstance(user_content, str)
                else describe_parts(user_content),
                schema_name=schema_name,
                mode=mode,
            )
        )

    def _fake_answer(
        self,
        ctx: _Ctx,
        system_instruction: str,
        user_content: str | list[Part],
        schema_name: str | None,
        normalized: str,
    ) -> Any:
        request = FakeRequest(
            purpose=ctx.purpose,
            prompt_version=ctx.prompt_version,
            system_instruction=system_instruction,
            user_content=user_content
            if isinstance(user_content, str)
            else describe_parts(user_content),
            schema_name=schema_name,
            input_digest=input_digest(normalized),
        )
        answer = FakeLLM.resolve(request)
        if answer is None:
            self._record(ctx, LLMCallStatus.ERROR)
            raise LLMUnavailableError(
                details={"fake_digest": request.input_digest, "purpose": ctx.purpose.value}
            )
        return answer.value

    def _validate_or_fail[T: BaseModel](
        self, ctx: _Ctx, schema: type[T], data: Any, usage: _Usage
    ) -> T:
        try:
            return schema.model_validate(data)
        except ValidationError as exc:
            self._record(ctx, LLMCallStatus.INVALID_OUTPUT, usage=usage, error=exc)
            raise LLMOutputInvalidError() from exc

    def _validate_jev(self, ctx: _Ctx, request: SystemOneRequest, data: Any) -> SystemOneResponse:
        value = _validate_json(SystemOneResponse, data)
        if value is None or not value.matches(request):
            self._record(ctx, LLMCallStatus.INVALID_OUTPUT)
            raise LLMOutputInvalidError()
        return value

    def _jev_result(
        self, ctx: _Ctx, value: SystemOneResponse, prompt_version: str, *, cache_hit: bool
    ) -> LLMResult[SystemOneResponse]:
        return LLMResult[SystemOneResponse](
            value=value,
            model_id=value.model,
            prompt_version=prompt_version,
            cache_hit=cache_hit,
            latency_ms=self._elapsed_ms(ctx),
        )

    def _remaining(self, ctx: _Ctx, deadline: float) -> float:
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            self._fail(ctx, LLMCallStatus.TIMEOUT, None, _Usage())
        return remaining

    def _send_bounded[R](
        self, ctx: _Ctx, settings: Settings, budget: float, send: Callable[[float], R]
    ) -> R:
        """Send a Gemini assist request without retries and within the remaining job budget."""
        deadline = ctx.started + budget
        wait = min(self._remaining(ctx, deadline), MAX_QUOTA_WAIT_SECONDS)
        if not self._get_bucket(settings).acquire(max_wait_seconds=wait):
            self._fail(ctx, LLMCallStatus.RATE_LIMITED, None, _Usage())
        remaining = self._remaining(ctx, deadline)
        try:
            response = send(remaining)
        except Exception as exc:  # noqa: BLE001 - classify SDK errors without logging bodies
            _, status = _classify_error(exc)
            self._record(ctx, status, error=exc)
            raise LLMUnavailableError() from None
        self._remaining(ctx, deadline)
        return response

    def _send_jev(
        self, ctx: _Ctx, settings: Settings, body: str, key: str, deadline: float
    ) -> httpx.Response:
        """Send one System One operation and bound retry and quota waits by its deadline."""
        with self._lock:
            if self._typesafe_bucket is None:
                self._typesafe_bucket = TokenBucket(
                    settings.typesafe_max_calls_per_minute, clock=self._monotonic, sleep=self._sleep
                )
            bucket = self._typesafe_bucket
        error: BaseException | None = None
        status = LLMCallStatus.ERROR
        for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
            wait = min(self._remaining(ctx, deadline), MAX_QUOTA_WAIT_SECONDS)
            if not bucket.acquire(max_wait_seconds=wait):
                self._fail(ctx, LLMCallStatus.RATE_LIMITED, error, _Usage())
            remaining = self._remaining(ctx, deadline)
            retry_after = None
            try:
                response = httpx.post(
                    SYSTEM_ONE_URL,
                    content=body.encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                    },
                    timeout=remaining,
                    follow_redirects=False,
                )
            except httpx.TransportError as exc:
                error = exc
                retryable, status = _classify_error(exc)
            else:
                code = response.status_code
                if response.is_success:
                    self._remaining(ctx, deadline)
                    return response
                error = TypeSafeHTTPError(code)
                if code in (400, 413, 422):
                    self._record(ctx, LLMCallStatus.INVALID_OUTPUT, error=error)
                    raise LLMOutputInvalidError()
                retryable = code in (408, 429) or code >= 500
                status = {
                    408: LLMCallStatus.TIMEOUT,
                    429: LLMCallStatus.RATE_LIMITED,
                }.get(code, LLMCallStatus.ERROR)
                if header := response.headers.get("Retry-After"):
                    retry_after = retry_after_seconds(header, now())
            if not retryable or attempt == len(RETRY_DELAYS_SECONDS):
                break
            delay = max(RETRY_DELAYS_SECONDS[attempt], retry_after or 0)
            if delay >= self._remaining(ctx, deadline):
                break
            self._sleep(delay)
        self._fail(ctx, status, error, _Usage())

    def _get_client(self, settings: Settings) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._client_factory(settings)
            return self._client

    def _get_bucket(self, settings: Settings) -> TokenBucket:
        with self._lock:
            if self._bucket is None:
                self._bucket = TokenBucket(settings.llm_max_calls_per_minute)
            return self._bucket

    def _send[R](self, ctx: _Ctx, usage: _Usage, send: Callable[[], R]) -> R:
        """Run one Gemini request: quota token per attempt, 2 retries (1 s, 4 s) on 429/5xx/timeout.

        Any final failure is logged and raised as LLMUnavailableError.
        """
        bucket = self._get_bucket(self._settings_provider())
        last: BaseException | None = None
        status = LLMCallStatus.ERROR
        for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
            if not bucket.acquire(max_wait_seconds=MAX_QUOTA_WAIT_SECONDS):
                self._fail(ctx, LLMCallStatus.RATE_LIMITED, None, usage)
            try:
                return send()
            except Exception as exc:  # noqa: BLE001 - classified below, never leaked
                retryable, status = _classify_error(exc)
                last = exc
                if not retryable or attempt == len(RETRY_DELAYS_SECONDS):
                    break
                self._sleep(RETRY_DELAYS_SECONDS[attempt])
        self._fail(ctx, status, last, usage)


def _default_client_factory(settings: Settings) -> Any:
    """Build the google-genai client (30 s request timeout). Hold on to the result: a client
    that is garbage-collected is closed (smoke test 2a)."""
    return genai.Client(
        api_key=settings.gemini_api_key.get_secret_value(),
        http_options=genai_types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
    )


def _contents(user_content: str | list[Part], extra: str | None) -> Any:
    """Gemini `contents`: the text itself, or binary parts followed by the text (P1 poster)."""
    if isinstance(user_content, str):
        return user_content + (extra or "")
    parts: list[Any] = [
        genai_types.Part.from_bytes(data=p.data, mime_type=p.mime_type) for p in user_content
    ]
    if extra:
        parts.append(genai_types.Part.from_text(text=extra.strip()))
    return parts


def _validate_json[T: BaseModel](schema: type[T], data: Any) -> T | None:
    """Validate cached JSON; a stale or corrupt entry counts as a miss."""
    try:
        return schema.model_validate(data)
    except ValidationError:
        return None


def _cached_vector(entry: CacheEntry | None) -> list[float] | None:
    """A cached embedding, or None if missing or malformed."""
    if entry is None:
        return None
    value = entry.response_json
    if (
        isinstance(value, list)
        and len(value) == EMBEDDING_DIMS
        and all(isinstance(x, int | float) and not isinstance(x, bool) for x in value)
    ):
        return [float(x) for x in value]
    return None


# ----- process-wide gateway and the public functions of docs/03 §6 ----------------------------

_gateway: Gateway | None = None
_gateway_lock = threading.Lock()


def get_gateway() -> Gateway:
    """Return the process-wide gateway (created on first use with the real stores)."""
    global _gateway
    with _gateway_lock:
        if _gateway is None:
            _gateway = Gateway()
        return _gateway


def set_gateway(gateway: Gateway | None) -> None:
    """Replace the process-wide gateway (tests); None makes the next call build a default one."""
    global _gateway
    with _gateway_lock:
        _gateway = gateway


def reset_gateway() -> None:
    """Forget the process-wide gateway."""
    set_gateway(None)


@dataclass(frozen=True)
class MemoryStores:
    """The in-memory stores installed by `install_memory_stores`."""

    cache: MemoryCacheStore
    logs: MemoryCallLogStore


def install_memory_stores() -> MemoryStores:
    """Make the process-wide gateway use in-memory cache and log stores (tests without a DB).

    >>> stores = install_memory_stores()
    >>> len(stores.cache), len(stores.logs.entries)
    (0, 0)
    >>> reset_gateway()
    """
    stores = MemoryStores(cache=MemoryCacheStore(), logs=MemoryCallLogStore())
    set_gateway(Gateway(cache=stores.cache, logs=stores.logs))
    return stores


def evaluate_jev(
    *,
    prompt_version: str,
    state: dict[str, Any] | str,
    questions: dict[str, dict[str, Any]],
    timeout_seconds: float | None = None,
) -> LLMResult[SystemOneResponse]:
    """Evaluate public activity questions through the process-wide TypeSafe gateway."""
    return get_gateway().evaluate_jev(
        prompt_version=prompt_version,
        state=state,
        questions=questions,
        timeout_seconds=timeout_seconds,
    )


def generate_structured[T: BaseModel](
    *,
    purpose: LLMPurpose,
    prompt_version: str,
    system_instruction: str,
    user_content: str | list[Part],
    schema: type[T],
    temperature: float = 0.1,
    cacheable: bool = True,
    user_id: UUID | None = None,
    timeout_seconds: float | None = None,
) -> LLMResult[T]:
    """[service] Structured generation through the process-wide gateway (docs/03 §6)."""
    return get_gateway().generate_structured(
        purpose=purpose,
        prompt_version=prompt_version,
        system_instruction=system_instruction,
        user_content=user_content,
        schema=schema,
        temperature=temperature,
        cacheable=cacheable,
        user_id=user_id,
        timeout_seconds=timeout_seconds,
    )


def generate_text(
    *,
    purpose: LLMPurpose,
    prompt_version: str,
    system_instruction: str,
    user_content: str,
    temperature: float = 0.3,
    cacheable: bool = True,
) -> LLMResult[str]:
    """[service] Plain-text generation through the process-wide gateway (P1)."""
    return get_gateway().generate_text(
        purpose=purpose,
        prompt_version=prompt_version,
        system_instruction=system_instruction,
        user_content=user_content,
        temperature=temperature,
        cacheable=cacheable,
    )


def embed_texts(
    texts: list[str],
    *,
    task: Literal["similarity", "retrieval_document", "retrieval_query"],
) -> list[list[float]]:
    """[service] 768-dimensional, L2-normalized embeddings through the process-wide gateway."""
    return get_gateway().embed_texts(texts, task=task)


def llm_status(
    settings: Settings | None = None,
) -> Literal["ok", "misconfigured", "fake", "replay"]:
    """The `llm` field of /health: configuration check without provider calls.

    >>> llm_status(Settings(_env_file=None, llm_mode="fake"))
    'fake'
    >>> empty = {"gemini_api_key": "", "gemini_model": "", "gemini_embed_model": ""}
    >>> llm_status(Settings(_env_file=None, llm_mode="real", **empty))
    'misconfigured'
    >>> full = {"gemini_api_key": "k", "gemini_model": "m", "gemini_embed_model": "e"}
    >>> llm_status(Settings(_env_file=None, llm_mode="real", **full))
    'ok'
    """
    current = settings or get_settings()
    if current.llm_mode == "fake":
        return "fake"
    if current.llm_mode == "replay":
        return "replay"
    gemini_generation = current.gemini_api_key.get_secret_value().strip() and current.gemini_model
    if current.extraction_provider == "jev":
        configured = current.typesafe_api_key.get_secret_value().strip() and (
            not current.jev_gemini_assist or gemini_generation
        )
    else:
        configured = gemini_generation and current.gemini_embed_model
    return "ok" if configured else "misconfigured"
