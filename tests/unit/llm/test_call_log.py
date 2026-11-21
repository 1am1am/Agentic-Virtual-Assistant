"""Unit tests for app/llm/logging.py: log entries, stores, payload observers.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect

from app.contracts.enums import LLMCallStatus, LLMPurpose
from app.llm.logging import (
    CallLogEntry,
    GatewayPayload,
    MemoryCallLogStore,
    add_payload_observer,
    capture_payloads,
    describe_error,
    describe_parts,
    make_log_entry,
    notify_payload_observers,
    remove_payload_observer,
)
from app.llm.schema import Part
from app.models.platform import LLMCallLog


def entry(**overrides) -> CallLogEntry:
    args = {
        "purpose": LLMPurpose.EXTRACTION,
        "model_id": "m",
        "prompt_version": "extraction/v1",
        "input_hash": "h" * 64,
        "cache_hit": False,
        "latency_ms": 12,
        "status": LLMCallStatus.OK,
    }
    args.update(overrides)
    return make_log_entry(**args)


def payload(text: str = "x") -> GatewayPayload:
    return GatewayPayload(purpose=LLMPurpose.EXTRACTION, user_content=text, mode="fake")


def test_log_entry_has_no_content_fields() -> None:
    names = set(CallLogEntry.model_fields)
    assert not {
        n for n in names if any(w in n for w in ("prompt_text", "content", "text", "email", "body"))
    }


def test_log_entry_fields_match_the_table_columns() -> None:
    columns = {c.key for c in inspect(LLMCallLog).columns} - {"id", "created_at"}
    assert set(CallLogEntry.model_fields) == columns


def test_user_id_is_dropped_unless_timetable() -> None:
    user = uuid4()
    assert entry(user_id=user).user_id is None
    assert (
        entry(purpose=LLMPurpose.TIMETABLE, prompt_version="timetable/v1", user_id=user).user_id
        == user
    )


def test_entry_model_itself_rejects_user_id_for_other_purposes() -> None:
    with pytest.raises(ValidationError, match="timetable"):
        CallLogEntry(
            purpose=LLMPurpose.EXTRACTION,
            model_id="m",
            input_hash="h",
            cache_hit=False,
            latency_ms=1,
            status=LLMCallStatus.OK,
            user_id=uuid4(),
        )


def test_describe_error_never_includes_the_message() -> None:
    class ApiBoom(Exception):
        code = 503

    assert describe_error(ValueError("my secret prompt")) == "ValueError"
    assert describe_error(ApiBoom("my secret prompt")) == "ApiBoom (503)"
    assert (
        "secret"
        not in entry(error=ValueError("my secret prompt"), status=LLMCallStatus.ERROR).error
    )


def test_non_integer_code_is_ignored() -> None:
    class Odd(Exception):
        code = "x-secret"

    assert describe_error(Odd()) == "Odd"


def test_negative_latency_is_clamped() -> None:
    assert entry(latency_ms=-5).latency_ms == 0


def test_memory_store_collects_entries() -> None:
    store = MemoryCallLogStore()
    store.write(entry())
    store.write(entry(cache_hit=True))
    assert [e.cache_hit for e in store.entries] == [False, True]


def test_capture_payloads_collects_and_unregisters() -> None:
    with capture_payloads() as seen:
        notify_payload_observers(payload("one"))
        notify_payload_observers(payload("two"))
    notify_payload_observers(payload("three"))  # after the block: nobody listens
    assert [p.user_content for p in seen] == ["one", "two"]


def test_observer_exceptions_propagate_on_purpose() -> None:
    def strict(p: GatewayPayload) -> None:
        assert "@" not in p.user_content, "email in prompt"

    add_payload_observer(strict)
    try:
        with pytest.raises(AssertionError, match="email"):
            notify_payload_observers(payload("a@b.vn"))
    finally:
        remove_payload_observer(strict)
    notify_payload_observers(payload("a@b.vn"))  # removed: no error


def test_remove_unknown_observer_is_a_no_op() -> None:
    remove_payload_observer(lambda p: None)


def test_describe_parts_never_shows_bytes() -> None:
    text = describe_parts([Part(mime_type="image/png", data=b"SECRETBYTES")])
    assert text == "[1 binary part(s): image/png]"
