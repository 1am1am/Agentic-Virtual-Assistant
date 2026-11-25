# T1.6 — LLM gateway: notes for the other owners

Owner: M1 · Status: T1.6 implemented (2026-11-21) · Module doc: `docs/modules/M01_Platform_and_LLM_Gateway.md`
Contract: `docs/03_API_and_Integration_Contracts.md` §6 (unchanged signatures). If the repository differs, the repository wins.

## 1. How to call the gateway (M2, M5, M6, M9)

```python
from app.llm.gateway import embed_texts, generate_structured, generate_text, load_prompt
from app.llm.prompts import render_user

template = load_prompt(LLMPurpose.EXTRACTION, "extraction/v1")        # PromptTemplate
user = render_user(template, reference_date="2026-11-21", content=wrapped_text)
result = generate_structured(
    purpose=LLMPurpose.EXTRACTION, prompt_version=template.version,
    system_instruction=template.system, user_content=user, schema=ExtractionOutputLLM,
)                                                                       # LLMResult[ExtractionOutputLLM]
vectors = embed_texts(["title — summary"], task="similarity")           # list[list[float]], 768, unit length
```

- Only the allowlist in `Module_IO_Rules.md` §11 may go into `user_content` (IO-57). Never log or print prompts.
- Errors you can get: `LLMUnavailableError` (503: no key, quota, replay miss, network after retries, no fake answer),
  `LLMOutputInvalidError` (502: output failed validation twice). Catch them where the contract says (IO-55).
- The gateway never returns `None`; failures raise. Cached answers have `result.cache_hit == True`.

## 2. Modes (`LLM_MODE`)

| Mode | Source of answers | Cache | Needs key |
|---|---|---|---|
| `real` | cache, else Gemini | read + write (`llm_cache`) | yes (a miss without key raises `LLMUnavailableError`) |
| `fake` | `FakeLLM.register(...)`, else `tests/fixtures/llm/<purpose>/<sha>.json` | not used | no |
| `replay` | `llm_cache` only; a miss raises `LLMUnavailableError` | read | no |

- The cache key covers purpose, model ID, prompt version, system text, user text, the converted schema and the
  temperature. Change any of them and replay misses: warm the cache again (T1.11) after a prompt, schema or model change.
- Fixture name `<sha>` = SHA-256 of the normalized input WITHOUT the model (`app.llm.cache.input_digest`), so a recorded
  real answer also works in `fake`. `save_fixture_response(...)` writes one (synthetic or public data only, IO-60).
- `FakeLLM.register(purpose, matcher_or_None, response)`: `response` is JSON data, a Pydantic model, or a function of
  the `FakeRequest`; the newest registration wins; fake answers are validated like real ones.
- `embed_texts` in `fake` mode returns deterministic hashed bag-of-words vectors (equal texts → cosine 1.0, shared
  words → closer).

## 3. Behaviour worth knowing

- Retries: 429 / 5xx / 408 / timeouts / connection errors are retried twice (1 s, then 4 s); other 4xx are not retried.
  Network errors are recognised by CLASS NAME (`ConnectTimeout`, `ReadTimeout`, `ConnectError`, …), because the SDK's
  HTTP library may be `httpx2` instead of `httpx` (seen in the timeout probe).
- One corrective retry on invalid output; the appended text has error locations and messages only.
- Quota: `LLM_MAX_CALLS_PER_MINUTE` token bucket, one token per API request (retries count); waits up to 10 s, then
  `LLMUnavailableError` and a `rate_limited` log row.
- Logs: one `llm_call_logs` row per call (per API request for embeddings), written in the gateway's own session; `error`
  is the exception class plus HTTP code only; `user_id` only for `timetable`; `timetable` is never cached.
- Request timeout: `HttpOptions(timeout=30_000)`; the SDK unit is milliseconds (confirmed by the SDK field and a probe that
  failed immediately with `ConnectTimeout` at `timeout=1`).
- Output tokens in the log include Gemini "thinking" tokens.
- `GET /health` has an `llm` field: `ok | misconfigured | fake | replay`. A missing key never makes `/health` 503.
- `GET /dev/llm-logs` (flag `SHOW_LLM_LOG_PAGE`, login required, 404 when off) shows the log without content.
- Smoke test against the real API: `uv run python scripts/llm_smoke.py` (needs `.env`; prints no key and no prompt text).

## 4. Prompt owners: front matter must carry the full version

`load_prompt(purpose, "<purpose>/vN")` requires `version: <purpose>/vN` in the front matter (IO §15, doc 03 §6).
`extraction/v1.md` already does. These three still say `version: v1` and make `load_prompt` raise `PromptError`:

| File | Owner | Change |
|---|---|---|
| `prompts/drl_tagger/v1.md` | M5 | `version: v1` → `version: drl_tagger/v1` |
| `prompts/change_summary/v1.md` | M6 | `version: v1` → `version: change_summary/v1` |
| `prompts/regulation_draft/v1.md` | M4 | `version: v1` → `version: regulation_draft/v1` |

`change_summary/v1.md` also uses the placeholder `{changes_json}` (not `{content}`): `render_user(template, changes_json=...)`
accepts exactly the placeholders the file contains and rejects missing or extra values. A prompt change needs a new
version file and an evaluation report (AGENTS.md §4.9); a front-matter fix alone is not a prompt change.

## 5. M3: what to add to `tests/conftest.py`

```python
import pytest

from app.llm import gateway
from app.llm.fake import FakeLLM
from app.llm.logging import capture_payloads


@pytest.fixture
def capture_gateway_payloads():
    """Every prompt the gateway handles during the test, in every mode (IO-57 privacy suite)."""
    with capture_payloads() as payloads:  # list[GatewayPayload]
        yield payloads


@pytest.fixture(autouse=True)
def fake_llm():
    """Start and end each test without registered fake answers."""
    FakeLLM.clear()
    yield FakeLLM
    FakeLLM.clear()


@pytest.fixture(autouse=True)
def llm_memory_stores():
    """In-memory cache and call log: tests need no database for LLM calls (.cache, .logs.entries)."""
    stores = gateway.install_memory_stores()
    yield stores
    gateway.reset_gateway()
```

- Set `LLM_MODE=fake` for the test session. `GatewayPayload` has `purpose`, `prompt_version`, `system_instruction`,
  `user_content`, `schema_name`, `mode`; binary parts appear as `[n binary part(s): mime]`, never as bytes.
- Observer exceptions propagate on purpose: put the privacy assertion inside an observer and the call under test fails.
- Tests that need the real tables must not use `llm_memory_stores` (or call `gateway.reset_gateway()` first).
- Environment: `Settings(_env_file=None)` still reads real environment variables. `tests/unit/llm/conftest.py` removes the
  LLM ones for its folder; do the same where a test depends on defaults.

## 6. Open points

- The google-genai version in `uv.lock` was 3.3.0 when the smoke tests ran; `types.Part.from_bytes` / `Part.from_text`
  (P1 poster) are covered by a mock test only: check them when M9 builds the poster feature (DEV-07).
- PR size: T1.6 is far above the 400-line guideline (docs/planning/02 §4); it is split along the commit series
  (schema+prompts, stores, fake, settings, gateway, dev page, smoke script, docs).
