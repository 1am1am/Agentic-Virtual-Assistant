"""Fake and replay LLM modes for tests and offline demos.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B: FakeLLM, fixtures, fake embeddings)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

`fake` mode answers from (1) rules registered with `FakeLLM.register` (newest first), then
(2) recorded fixtures `tests/fixtures/llm/<purpose>/<sha>.json`. `replay` mode is not here: it
serves answers from the `llm_cache` table only (see gateway.py).
"""

import hashlib
import json
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, JsonValue

from app.contracts.common import FrozenModel
from app.contracts.enums import LLMPurpose
from app.llm.cache import normalize_text
from app.llm.embeddings import EMBEDDING_DIMS, l2_normalize

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "llm"
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"\w+")


class FakeRequest(FrozenModel):
    """What a matcher sees: the request without any binary data."""

    purpose: LLMPurpose
    prompt_version: str | None = None
    system_instruction: str = ""
    user_content: str
    schema_name: str | None = None
    input_digest: str


class FakeAnswer(FrozenModel):
    """A fake response and where it came from."""

    value: JsonValue
    source: Literal["registered", "fixture"]


Matcher = Callable[[FakeRequest], bool]
ResponseFactory = Callable[[FakeRequest], "JsonValue | BaseModel"]


def _to_json(value: "JsonValue | BaseModel") -> JsonValue:
    """Turn a Pydantic model into JSON data; leave JSON data alone."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


class _Rule(FrozenModel):
    model_config = {"arbitrary_types_allowed": True, "frozen": True, "extra": "forbid"}

    purpose: LLMPurpose
    matcher: Matcher | None
    response: object  # JsonValue | BaseModel | ResponseFactory


class FakeLLM:
    """Process-wide registry of fake answers (use in tests; call `clear()` after each test).

    >>> FakeLLM.clear()
    >>> FakeLLM.register(LLMPurpose.EXTRACTION, None, {"ok": True})
    >>> req = FakeRequest(purpose=LLMPurpose.EXTRACTION, user_content="x", input_digest="0" * 64)
    >>> FakeLLM.resolve(req).value
    {'ok': True}
    >>> FakeLLM.clear()
    """

    _rules: ClassVar[list[_Rule]] = []
    _lock: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def register(
        cls,
        purpose: LLMPurpose,
        matcher: Matcher | None,
        response: "JsonValue | BaseModel | ResponseFactory",
    ) -> None:
        """Answer requests of `purpose` for which `matcher(request)` is true (None = every one).

        `response` is JSON data, a Pydantic model, or a function of the request returning either.
        A later registration wins over an earlier one.
        """
        with cls._lock:
            cls._rules.append(_Rule(purpose=purpose, matcher=matcher, response=response))

    @classmethod
    def clear(cls) -> None:
        """Remove every registered rule."""
        with cls._lock:
            cls._rules.clear()

    @classmethod
    def resolve(
        cls, request: FakeRequest, *, fixtures_dir: Path | None = None
    ) -> FakeAnswer | None:
        """Return the answer for `request`, or None if no rule and no fixture matches."""
        with cls._lock:
            rules = list(reversed(cls._rules))
        for rule in rules:
            if rule.purpose is not request.purpose:
                continue
            if rule.matcher is not None and not rule.matcher(request):
                continue
            response = rule.response
            if callable(response) and not isinstance(response, BaseModel):
                response = response(request)
            return FakeAnswer(value=_to_json(response), source="registered")  # type: ignore[arg-type]
        return load_fixture_response(
            request.purpose, request.input_digest, fixtures_dir=fixtures_dir or FIXTURES_DIR
        )


def fixture_path(purpose: LLMPurpose, digest: str, *, fixtures_dir: Path = FIXTURES_DIR) -> Path:
    """Path of `<fixtures_dir>/<purpose>/<digest>.json`; the digest must be 64 hex characters.

    >>> fixture_path(LLMPurpose.EXTRACTION, "a" * 64, fixtures_dir=Path("f")).as_posix()[:18]
    'f/extraction/aaaaa'
    """
    if not _DIGEST_RE.match(digest):
        raise ValueError("fixture digest must be 64 lowercase hex characters")
    return fixtures_dir / purpose.value / f"{digest}.json"


def load_fixture_response(
    purpose: LLMPurpose, digest: str, *, fixtures_dir: Path = FIXTURES_DIR
) -> FakeAnswer | None:
    """Read a recorded response; None if the file does not exist, ValueError if it is corrupt."""
    path = fixture_path(purpose, digest, fixtures_dir=fixtures_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        return FakeAnswer(value=json.loads(text), source="fixture")
    except ValueError as exc:
        raise ValueError(f"fixture {path.as_posix()} is not valid JSON") from exc


def save_fixture_response(
    purpose: LLMPurpose,
    digest: str,
    value: "JsonValue | BaseModel",
    *,
    fixtures_dir: Path = FIXTURES_DIR,
) -> Path:
    """Write a recorded response (used by M3 when recording from a real run). Synthetic or
    public data only (IO-60)."""
    path = fixture_path(purpose, digest, fixtures_dir=fixtures_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(_to_json(value), ensure_ascii=False, indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def fake_embedding(text: str, *, dims: int = EMBEDDING_DIMS) -> list[float]:
    """Deterministic unit vector for `text` (hashed bag of words): equal texts give cosine 1.0
    and texts that share words are closer than texts that do not.

    >>> v = fake_embedding("Workshop Python")
    >>> len(v), round(sum(x * x for x in v), 6)
    (768, 1.0)
    >>> fake_embedding("a b") == fake_embedding("b a")
    True
    """
    vector = [0.0] * dims
    tokens = _TOKEN_RE.findall(normalize_text(text).lower()) or [""]
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dims
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    return l2_normalize(vector)
