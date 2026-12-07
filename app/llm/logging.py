"""One llm_call_logs row per call, without prompt content.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Also holds the payload observer hook that M3's `capture_gateway_payloads()` fixture uses to
check that no personal data reaches a prompt (IO-57). The observer list is empty in production.
"""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contracts.common import FrozenModel
from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.db import get_session_factory
from app.llm.schema import Part
from app.models.platform import LLMCallLog

logger = logging.getLogger("app.llm")

_MAX_ERROR_LENGTH = 200


def describe_error(exc: BaseException) -> str:
    """Return a short, content-free description: class name plus an integer status code.

    Never the message: a provider message can echo parts of the request (QA-02).

    >>> describe_error(ValueError("secret prompt text"))
    'ValueError'
    >>> class Boom(Exception):
    ...     code = 429
    >>> describe_error(Boom("x"))
    'Boom (429)'
    """
    text = type(exc).__name__
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        text += f" ({code})"
    return text[:_MAX_ERROR_LENGTH]


class CallLogEntry(FrozenModel):
    """The content of one `llm_call_logs` row. There is deliberately no field for prompt text."""

    purpose: LLMPurpose
    model_id: str
    prompt_version: str | None = None
    input_hash: str
    cache_hit: bool
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    latency_ms: int = Field(ge=0)
    status: LLMCallStatus
    error: str | None = Field(default=None, max_length=_MAX_ERROR_LENGTH)
    user_id: UUID | None = None

    @model_validator(mode="after")
    def _user_id_only_for_timetable(self) -> "CallLogEntry":
        """docs/02 and IO §10.1: `user_id` is set only for purpose `timetable`."""
        if self.user_id is not None and self.purpose is not LLMPurpose.TIMETABLE:
            raise ValueError("user_id may only be set for purpose 'timetable'")
        return self


def make_log_entry(
    *,
    purpose: LLMPurpose,
    model_id: str,
    prompt_version: str | None,
    input_hash: str,
    cache_hit: bool,
    latency_ms: int,
    status: LLMCallStatus,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    error: BaseException | None = None,
    user_id: UUID | None = None,
) -> CallLogEntry:
    """Build a log entry: drops `user_id` unless the purpose is `timetable`, describes `error`.

    >>> from uuid import uuid4
    >>> e = make_log_entry(purpose=LLMPurpose.EXTRACTION, model_id="m", prompt_version="extraction/v1",
    ...                    input_hash="h", cache_hit=False, latency_ms=5, status=LLMCallStatus.OK,
    ...                    user_id=uuid4())
    >>> e.user_id is None
    True
    """
    return CallLogEntry(
        purpose=purpose,
        model_id=model_id,
        prompt_version=prompt_version,
        input_hash=input_hash,
        cache_hit=cache_hit,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=max(0, latency_ms),
        status=status,
        error=describe_error(error) if error is not None else None,
        user_id=user_id if purpose is LLMPurpose.TIMETABLE else None,
    )


class CallLogStore(Protocol):
    """Where call logs are written. `write` is best effort and never raises."""

    def write(self, entry: CallLogEntry) -> None:
        """Persist one entry."""
        ...


_captured_call_logs: ContextVar[list[CallLogEntry] | None] = ContextVar(
    "captured_call_logs", default=None
)


@contextmanager
def capture_call_logs() -> Iterator[list[CallLogEntry]]:
    """Collect metadata for gateway operations in this context, alongside normal logging."""
    entries: list[CallLogEntry] = []
    token = _captured_call_logs.set(entries)
    try:
        yield entries
    finally:
        _captured_call_logs.reset(token)


def write_call_log(store: CallLogStore, entry: CallLogEntry) -> None:
    """Persist one operation and record it in the active evaluator, if present."""
    store.write(entry)
    captured = _captured_call_logs.get()
    if captured is not None:
        captured.append(entry)


class MemoryCallLogStore:
    """In-memory log for unit tests (no database)."""

    def __init__(self) -> None:
        self.entries: list[CallLogEntry] = []
        self._lock = threading.Lock()

    def write(self, entry: CallLogEntry) -> None:
        """Append the entry."""
        with self._lock:
            self.entries.append(entry)


class SqlCallLogStore:
    """`llm_call_logs` in PostgreSQL, written in its OWN session and committed at once (IO-47).

    The row survives when the caller's transaction rolls back. A database problem is logged
    (exception class only) and swallowed: logging must not break the call it describes.
    """

    def __init__(self, session_factory: Callable[[], Session] | None = None) -> None:
        self._session_factory = session_factory

    def write(self, entry: CallLogEntry) -> None:
        """Insert one row and commit."""
        factory = self._session_factory or get_session_factory()
        try:
            with factory() as session:
                session.add(
                    LLMCallLog(
                        purpose=entry.purpose.value,
                        model_id=entry.model_id,
                        prompt_version=entry.prompt_version,
                        input_hash=entry.input_hash,
                        cache_hit=entry.cache_hit,
                        input_tokens=entry.input_tokens,
                        output_tokens=entry.output_tokens,
                        latency_ms=entry.latency_ms,
                        status=entry.status.value,
                        error=entry.error,
                        user_id=entry.user_id,
                    )
                )
                session.commit()
        except SQLAlchemyError as exc:
            logger.warning("llm call log write failed: %s", type(exc).__name__)


# --- payload observers (privacy test hook) ---------------------------------------------------


class GatewayPayload(FrozenModel):
    """What the gateway is about to send to a model (or serve from cache/fake), for tests."""

    purpose: LLMPurpose
    prompt_version: str | None = None
    system_instruction: str = ""
    user_content: str
    schema_name: str | None = None
    mode: str


PayloadObserver = Callable[[GatewayPayload], None]
_observers: list[PayloadObserver] = []
_observers_lock = threading.Lock()


def describe_parts(parts: list[Part]) -> str:
    """Text stand-in for binary parts in a payload (never the bytes).

    >>> describe_parts([Part(mime_type="image/png", data=b"x")])
    '[1 binary part(s): image/png]'
    """
    return f"[{len(parts)} binary part(s): {', '.join(p.mime_type for p in parts)}]"


def add_payload_observer(observer: PayloadObserver) -> None:
    """Register `observer`; the gateway calls it before every request in every mode."""
    with _observers_lock:
        _observers.append(observer)


def remove_payload_observer(observer: PayloadObserver) -> None:
    """Unregister `observer` (no error if it is not registered)."""
    with _observers_lock:
        if observer in _observers:
            _observers.remove(observer)


def notify_payload_observers(payload: GatewayPayload) -> None:
    """Call every observer. An exception from an observer propagates ON PURPOSE: a privacy
    assertion inside it must fail the test that triggered the call."""
    with _observers_lock:
        observers = list(_observers)
    for observer in observers:
        observer(payload)


@contextmanager
def capture_payloads() -> Iterator[list[GatewayPayload]]:
    """Collect every payload sent through the gateway inside the `with` block.

    >>> with capture_payloads() as payloads:
    ...     notify_payload_observers(GatewayPayload(purpose=LLMPurpose.EXTRACTION, user_content="x", mode="fake"))
    >>> len(payloads)
    1
    """
    captured: list[GatewayPayload] = []
    add_payload_observer(captured.append)
    try:
        yield captured
    finally:
        remove_payload_observer(captured.append)
