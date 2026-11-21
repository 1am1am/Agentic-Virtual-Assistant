"""llm_cache read/write; cache keys.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import hashlib
import json
import logging
import threading
import unicodedata
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import Field, JsonValue, model_validator
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contracts.common import FrozenModel
from app.contracts.enums import LLMPurpose
from app.db import get_session_factory
from app.llm.schema import Part
from app.models.platform import LLMCache

logger = logging.getLogger(__name__)

_KEY_SEPARATOR = "\x1f"  # ASCII unit separator: ("ab", "c") and ("a", "bc") hash differently


def normalize_text(value: str) -> str:
    """Normalize text before hashing: Unicode NFC, `\\n` line endings, stripped ends.

    >>> normalize_text("  a\\r\\nb \\n")
    'a\\nb'
    """
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no spaces, non-ASCII kept.

    >>> canonical_json({"b": 1, "a": "é"})
    '{"a":"é","b":1}'
    """
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def normalize_input(
    *,
    system_instruction: str,
    user_content: str | list[Part],
    schema_json: dict[str, Any] | None = None,
    temperature: float | None = None,
) -> str:
    """Canonical text of everything that shapes a generation request (cache and digest basis).

    Binary parts are represented by their SHA-256, so the text stays small. The schema is the
    already converted Gemini schema (or None for plain text), so a schema change never reuses an
    old answer.

    >>> a = normalize_input(system_instruction="s", user_content="u", temperature=0.1)
    >>> a == normalize_input(system_instruction=" s ", user_content="u\\r\\n", temperature=0.1)
    True
    >>> a == normalize_input(system_instruction="s", user_content="u", temperature=0.2)
    False
    """
    content: dict[str, Any]
    if isinstance(user_content, str):
        content = {"text": normalize_text(user_content)}
    else:
        content = {
            "parts": [
                {"mime_type": p.mime_type, "sha256": hashlib.sha256(p.data).hexdigest()}
                for p in user_content
            ]
        }
    return canonical_json(
        {
            "system": normalize_text(system_instruction),
            "user": content,
            "schema": schema_json,
            "temperature": None if temperature is None else round(temperature, 4),
        }
    )


def normalize_embedding_input(text: str, *, task: str, dims: int) -> str:
    """Canonical text of one embedding request (cached per text, not per batch).

    >>> normalize_embedding_input("Hi", task="similarity", dims=768)
    '{"dims":768,"task":"similarity","text":"Hi"}'
    """
    return canonical_json({"task": task, "dims": dims, "text": normalize_text(text)})


def input_digest(normalized_input: str) -> str:
    """SHA-256 hex of the normalized input; names the fake fixture files (no model in it).

    >>> len(input_digest("x"))
    64
    """
    return hashlib.sha256(normalized_input.encode("utf-8")).hexdigest()


def compute_cache_key(
    *,
    purpose: LLMPurpose,
    model_id: str,
    prompt_version: str | None,
    normalized_input: str,
) -> str:
    """SHA-256 of purpose + model + prompt version + normalized input (docs/02 §4.1).

    The same value is stored as `input_hash` in `llm_call_logs`.

    >>> k = compute_cache_key(purpose=LLMPurpose.EXTRACTION, model_id="m",
    ...                       prompt_version="extraction/v1", normalized_input="x")
    >>> k == compute_cache_key(purpose=LLMPurpose.EXTRACTION, model_id="m2",
    ...                        prompt_version="extraction/v1", normalized_input="x")
    False
    """
    joined = _KEY_SEPARATOR.join([purpose.value, model_id, prompt_version or "", normalized_input])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


class CacheEntry(FrozenModel):
    """One cached, already validated model output."""

    cache_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    purpose: LLMPurpose
    model_id: str
    prompt_version: str | None = None
    response_json: JsonValue

    @model_validator(mode="after")
    def _never_cache_timetable(self) -> "CacheEntry":
        """The pasted timetable is personal data: it is never cached (docs/02 §4.1)."""
        if self.purpose is LLMPurpose.TIMETABLE:
            raise ValueError("purpose 'timetable' is never cached")
        return self


class CacheStore(Protocol):
    """Where cached outputs live. Both methods are best effort: they never raise."""

    def get(self, cache_key: str) -> CacheEntry | None:
        """Return the entry, or None on a miss (or on any storage problem)."""
        ...

    def put(self, entry: CacheEntry) -> None:
        """Store the entry; an existing key is left unchanged."""
        ...


class MemoryCacheStore:
    """In-memory store for unit tests (no database)."""

    def __init__(self) -> None:
        self._entries: dict[str, CacheEntry] = {}
        self._lock = threading.Lock()

    def get(self, cache_key: str) -> CacheEntry | None:
        """Return the entry or None."""
        with self._lock:
            return self._entries.get(cache_key)

    def put(self, entry: CacheEntry) -> None:
        """Store the entry unless the key exists."""
        with self._lock:
            self._entries.setdefault(entry.cache_key, entry)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class SqlCacheStore:
    """`llm_cache` in PostgreSQL. Every call uses its own session and commits on its own (IO-47).

    A database problem is logged (exception class only) and treated as a miss / a skipped write:
    the cache is an optimisation, never a reason to fail a request.
    """

    def __init__(self, session_factory: Callable[[], Session] | None = None) -> None:
        self._session_factory = session_factory

    def _new_session(self) -> Session:
        factory = self._session_factory or get_session_factory()
        return factory()

    def get(self, cache_key: str) -> CacheEntry | None:
        """Read one entry; None on a miss or a database error."""
        try:
            with self._new_session() as session:
                row = session.get(LLMCache, cache_key)
                if row is None:
                    return None
                return CacheEntry(
                    cache_key=row.cache_key,
                    purpose=LLMPurpose(row.purpose),
                    model_id=row.model_id,
                    prompt_version=row.prompt_version,
                    response_json=row.response_json,
                )
        except (SQLAlchemyError, ValueError) as exc:
            logger.warning("llm cache read failed: %s", type(exc).__name__)
            return None

    def put(self, entry: CacheEntry) -> None:
        """Insert one entry (`ON CONFLICT DO NOTHING`); errors are logged and swallowed."""
        statement = (
            pg_insert(LLMCache)
            .values(
                cache_key=entry.cache_key,
                purpose=entry.purpose.value,
                model_id=entry.model_id,
                prompt_version=entry.prompt_version,
                response_json=entry.response_json,
            )
            .on_conflict_do_nothing(index_elements=["cache_key"])
        )
        try:
            with self._new_session() as session:
                session.execute(statement)
                session.commit()
        except SQLAlchemyError as exc:
            logger.warning("llm cache write failed: %s", type(exc).__name__)
