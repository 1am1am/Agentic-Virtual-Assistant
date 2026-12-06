# Module M01 — Platform, Local Runtime & LLM Gateway

| Item | Value |
|---|---|
| Owner | **M1 (Tech Lead)** |
| Reviewer | M3 (tests), owners of each integration point |
| Requirements | AUTH-01, AUTH-02, QA-02, DEV-01, DEV-02, DEV-05, DEV-08, NFR security/reliability/maintainability |
| Product AI features | LLM gateway (structured output, embeddings, cache, call log) — used by M2, M5, M6 |
| Packages | `app/main.py`, `app/config.py`, `app/db.py`, `app/jobs.py`, `app/core/`, `app/llm/`, `app/contracts/` (custodian), base templates, `alembic/`, Docker, CI |

**Project context.** CampusQuest Assistant is a localhost Python web app (FastAPI + Jinja2/HTMX + PostgreSQL/pgvector + Gemini + Google Calendar) that helps HCMUS students find activities giving ĐRL (Điểm Rèn Luyện), see estimated ĐRL from official rules, get recommendations and track participation. All 9 members code with AI assistants. This module is the foundation everyone builds on. Contracts: `docs/03_API_and_Integration_Contracts.md`.

## 1. Purpose
Provide the running app skeleton on localhost, shared infrastructure (config, DB, auth, events, errors, time, secret encryption), the frozen contracts, and the **only** path to Gemini with caching, retries, logging and test modes.

## 2. Scope and responsibilities
- Repository, tooling (uv, ruff, pytest, pre-commit, secret scan), CI (GitHub Actions with a Postgres service), `Dockerfile`, `docker-compose.yml` (app + `pgvector/pgvector:pg16`, ports bound to `127.0.0.1`), `Makefile`, `.env.example`.
- `create_app()`, routers, static files, `base.html` (navbar with bell partial, open-tasks partial slot, flash messages, footer with regulation version), HTMX + CSRF setup, error pages.
- Settings, DB engine/session, `get_db`, initial Alembic migration (every table in doc 02).
- Auth: verified signup and password recovery in production, sign in and out, Argon2id, revocable browser sessions, rate limits, and ownership checks. Plan 3 defines student and admin roles. [T1.15](../planning/T1.15_Account_Security.md) adds account settings and SMTP configuration.
- `AppError` hierarchy, request ID middleware, logging config, event bus, `timeutil`, `encrypt_secret`/`decrypt_secret` (Fernet), `canonicalize_url`/`activity_url`/`safe_next` (`app/core/urls.py`), `load_fixture` for stubs (`app/core/stubs.py`).
- Contracts v1.3 in `app/contracts/` and the change process; `AGENTS.md` (single source of the AI rules) and `data/vocab/activity_fields.yaml`.
- LLM gateway: `generate_structured`, `generate_text` (P1), `embed_texts`, prompt loading, cache, call log, `real/fake/replay`, quota guard (T1.6: implemented in `app/llm/`).
- `/dev/llm-logs` page (no content; `app/core/dev_routes.py`), the `llm` field of `/health`, `scripts/llm_smoke.py` (real-API check), `scripts/delete_user.py`, `make backup` / `make restore`.
- Integration lead in Week 2: keeps `main` green, runs the demo-laptop setup with M4.
- Production runtime (T1.12, after the demo): one VPS with Docker Compose (`db`, one-shot `migrate`, `app` with one uvicorn worker, `caddy`), production settings guard, backups and runbook (`docs/planning/04_Local_Runtime_and_Demonstration.md` §9, `docs/notes/deploy-runbook.md`). `/internal/*` and `/dev/*` are never public.

Out of scope: module business logic, prompt wording, Google Calendar (M7).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| `.env` (`DATABASE_URL`, `SECRET_KEY`, `GEMINI_*`, `LLM_MODE`, `GOOGLE_*`, `CALENDAR_TOKEN_KEY`, `APP_ENV`, flags) | Running app; `Settings` |
| Register/login forms | `users` rows, session cookie |
| LLM requests (purpose, prompt version, content, schema) | Validated objects; `llm_call_logs`, `llm_cache` rows |

## 4. Data structures
Tables: `users`, `llm_call_logs`, `llm_cache` (doc 02 §4.1). All of `app/contracts`. Gateway types (`app/llm/schema.py`): `LLMResult[T]`, `PromptTemplate(purpose, version, system, user_template, model_notes)`, `Part(mime_type, data)` (P1 poster).

Prompt file `prompts/<purpose>/vN.md`: front matter (`purpose`, `version` = `<purpose>/vN`, `model_notes`), `## system`, `## user` with `{reference_date}` and `{content}` placeholders (other purposes use the placeholders they need, e.g. `{changes_json}`; `render_user` requires exactly the placeholders in the file).

## 5. APIs and interfaces
Doc 03 §4.1 and §6 (binding). Internal helpers: `hash_password`, `verify_password`, `issue_session`, `read_session`, `csrf_token`, `verify_csrf`, `FakeLLM.register(purpose, matcher, response)`, `to_gemini_schema`, `load_prompt` / `render_user`, `capture_payloads()`, `install_memory_stores()` / `reset_gateway()`. Routes: `/login`, `/register`, `/logout`, `/health`, `/dev/llm-logs`.

## 6. Dependencies
None upstream. Downstream: every module. On Day 3 every module's `service.py` must exist with stubs so `create_app()` starts.

## 7. Main processing flows
**Structured generation:** payload observers (M3 privacy hook) → `fake`: `FakeLLM` rule or fixture, validated, no cache; otherwise cache key → hit → log + return; `replay` → cache only, a miss = `LLMUnavailableError`; `real` → configuration check (key and model) → call Gemini with `response_schema` = `to_gemini_schema(schema)` → validate → ONE corrective retry with the error appended → transport retries ×2 on 429/5xx/408/timeout/connection errors (1 s, 4 s; 30 s request timeout; one quota token per request) → cache → one log row → `LLMResult`. Logs and cache rows are written in the gateway's own session and committed independently of the caller; both are best effort (a database error is logged and the call continues). `generate_text` is the same without a schema; `embed_texts` caches per text, sends only the misses once each in batches of ≤ 100, one log row per API request.

**Event bus:** `publish` sets `occurred_at` with `event.model_copy(update={"occurred_at": now()})` (the field is `None` until then), appends to `db.info["events"]`; SQLAlchemy `after_commit` dispatches; `after_rollback` clears.

**Login:** lowercase email → lock check → Argon2 verify → failures counted (lock 15 min after 5) → cookie → redirect to `safe_next(next, "/")` (option B, decided 2026-11-19; IO §14.3). **Register** redirects to `safe_next(next, "/onboarding")` (a new account is never onboarded; decided 2026-11-26, bug bash #13). The home route (M7) redirects to `/onboarding` when the profile is not onboarded, so `app/core` never imports a module (ADR-14).

**Start-up:** `alembic upgrade head` (in the container command) → `create_app()` → register jobs from `app/jobs.py` → run start-up jobs once (notification catch-up, task expiry, stale calendar sync) in a background thread so the first page is not blocked.

## 8. Error handling and edge cases
- Gemini schema subset: `to_gemini_schema()` inlines `$defs`, turns `anyOf null` into `nullable`, drops `title`, `additionalProperties` and `default` (the smoke test showed that the API rejects `additionalProperties`; `title` is dropped as a precaution) and raises `ValueError` for recursive models, other unions and unknown keywords; unit-tested on `ExtractionOutputLLM` and `TaggerOutputLLM`. Since contracts 1.3.1 it also lists every property of an object as required (Pydantic omits defaulted fields), so a field with a Python default, such as `LLMActivity.notice`, is still required for Gemini.
- Missing API key or model in `real` mode → app starts; `/health` shows `llm: misconfigured` (status stays 200); LLM calls raise `LLMUnavailableError` (a cache hit is still served).
- `SECRET_KEY` missing or shorter than 16 characters → the app **refuses to start** under uvicorn (the lifespan raises `RuntimeError` before the scheduler starts; bug bash #12, decided 2026-11-26). `create_app()`, `TestClient(app)` without `with` and `/health` do not fail, so tests that build `Settings` without a key still work.
- `LLM_MAX_CALLS_PER_MINUTE` token bucket (`app/llm/quota.py`): one token per Gemini request, retries included; waits up to 10 s for a token, then `LLMUnavailableError` and a `rate_limited` log row.
- The `google-genai` SDK is imported only through `app/llm/_sdk.py`, which silences the SDK's own compile-time `SyntaxWarning` (invalid escape in `google/genai/types.py`) and nothing else; a direct `import google.genai` elsewhere brings the warning back in CI.
- Network errors are recognised by CLASS NAME along the base classes (`ConnectTimeout`, `ReadTimeout`, `ConnectError`, …), not by one package: the SDK raised `httpx2` errors in the timeout probe.
- Content-free log: `llm_call_logs.error` is the exception class plus HTTP code; the provider message is never stored. Output tokens in the log include Gemini "thinking" tokens.
- `replay` needs a warmed cache: the key covers model, prompt version, system and user text, schema and temperature, so a prompt, schema or model change misses (re-warm in T1.11).
- Opening the app via `127.0.0.1` → middleware redirects to `localhost` (cookie and OAuth host must match).
- Event handler exception → logged; other handlers still run.
- Laptop sleeps → jobs resume; catch-up handled by modules' start-up jobs.

## 9. Testing requirements
- Unit: password hashing, session signing/expiry, CSRF, rate limit, `to_gemini_schema`, cache key, retry policy (mock client), fake/replay, Fernet round trip, event dispatch after commit only.
- Integration: register → login → `/profile`; anonymous → redirect; `tests/integration/test_authz.py` framework (others add their routes).
- **Auth tests (T1.5):** `tests/unit/core/` `test_security`, `test_logging`, `test_middleware`, `test_deps`, `test_auth_routes` (the last one on a real PostgreSQL, throwaway database); `tests/integration/` `conftest.py` (database `cq_t15_<hex>`, `login_as`, `make_user`), `test_auth_flow.py`, and `test_authz.py`: module owners append an `AuthzCase` to `AUTHZ_CASES` (see the file's docstring); the same file sweeps every route of the app and fails when one neither is public nor calls `require_user`. Enumerate routes with `app.openapi()`, not `app.routes` (newer FastAPI keeps included routers as lazy objects).
- **Contract tests (T1.2):** `tests/contract/test_contracts_basic.py` checks imports, the enum snapshot taken from doc 03 §2 and IO §12.1, the frozen/forbid policy, the field maps, the keys of `activity_fields.yaml` and the JSON round trip of the key DTOs. Change an enum, DTO or field map and the docs and this test in the same PR.
- **Contract tests (1.3.1):** `test_notice_contract.py`, `test_notice_verification_contract.py` and `test_notice_upsert_outcome.py` (shared notice cases, legacy read rules, invariants, `notice_edit` round trip), `test_notice_fixtures.py`; `test_text_encoding.py` fails when a text read or write has no `encoding=` (Windows reads cp1252 by default).
- **Gateway tests (T1.6):** `tests/unit/llm/` `test_schema`, `test_prompts`, `test_cache`, `test_call_log`, `test_fake`, `test_quota`, `test_embeddings`, `test_llm_settings`, `test_gateway` (scripted client: retries, corrective retry, cache hit, the three modes, embeddings batching), `test_llm_smoke_script`, `test_sdk`; `tests/unit/core/test_llm_stores_pg.py` (real PostgreSQL: own-session commit survives a rollback); `tests/unit/core/test_health.py` (`llm` field); `tests/integration/test_llm_logs_page.py`; `tests/contract/signatures.txt` lists the public functions of `app/llm/gateway.py` (regenerate with `UPDATE_SIGNATURES=1`, M1 approves). `tests/unit/llm/conftest.py` removes the LLM environment variables, because `Settings(_env_file=None)` still reads real ones. Test API-key placeholders are built at run time (`"fake-" * 4`) so gitleaks does not flag them. Real API: `uv run python scripts/llm_smoke.py` (not in CI).
- **Bug bash tests (2026-11-26):** `tests/unit/core/test_jobs.py` (SECRET_KEY start-up check, hourly `expire_tasks` and its start-up run), `test_main_wiring.py` (M9 and catalog routers wired, no duplicate (method, path) among module routers, temporary `/`, catalog upsert bound), `test_page_guards.py` (no private Jinja environment, no POST form without CSRF); `tests/integration/test_authz.py` has the `/submissions/{raw_id}` cases.
- **Base UI tests (T1.7):** `tests/unit/core/` `test_filters`, `test_base_templates`, `test_templating`, `test_components`, `test_auth_pages` (no database). They render the real templates with the shared Jinja environment, check every fixed label of Frontend doc §5, the CSRF header on `<body>`, the HTMX config, the navigation and an XSS case per macro; `test_auth_pages` also pins the markup the PostgreSQL auth tests read (`<p role="alert">`, `name="csrf_token" value="…"`, plain `<td>` cells).
- **Privacy test helper:** `capture_gateway_payloads()` fixture used by M3 to assert no personal fields in prompts; it wraps `app.llm.logging.capture_payloads()` (code in `docs/notes/t1-6-gateway-notes.md` §5).
- CI: ruff, pytest with Postgres, coverage, secret scan.

## 10. Files / components
`pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `Makefile` (`dev`, `up`, `down`, `test`, `lint`, `db-reset`, `backup`, `restore`), `.github/workflows/ci.yml`, `.pre-commit-config.yaml`, `CODEOWNERS`, `app/{main,config,db,jobs}.py`, `app/core/{deps,security,auth_routes,dev_routes,errors,events,timeutil,crypto,urls,stubs,logging,middleware,templating}.py`, `app/llm/{gateway,schema,embeddings,cache,fake,prompts,logging,quota,_sdk}.py`, `app/contracts/*.py`, `app/models/{base,platform}.py`, templates `base.html`, `error.html`, `auth/{login,register}.html`, `dev/llm_logs.html`, `components/{flash,pagination,badge,empty_state,form_errors}.html`, `app/web/static/**`, `data/vocab/activity_fields.yaml`, `AGENTS.md`, `CLAUDE.md`, `.github/**`, `app/web/filters.py`, `alembic/versions/0001_initial.py`, `scripts/delete_user.py`, `scripts/llm_smoke.py`.

## 11. Acceptance criteria
- `make up` on a fresh clone → `http://localhost:8000/health` 200 with `db: ok` (Day 2).
- Contracts v1.3 merged with all owners' approval; initial migration creates every table in doc 02 (Day 3).
- AUTH-01/02 acceptance incl. IDOR tests; QA-02: one log row per LLM call, no prompt text or email in logs (test).
- Gateway: schema-valid extraction output in `real` mode; second identical call is a cache hit; whole test suite runs in `fake`; `replay` works offline.
- `make backup` + `make restore` round trip tested once (Day 11).

## 12. AI coding assistant handoff

T1.15 adds M1-owned account settings, SMTP delivery, tests under core/integration,
the 0003 M1 migration and the auth policy in `data/config/auth.yaml`. Review its
schema changes with the Tech Lead. See [account email operations](../notes/account-email.md).
**Your task:** implement the platform, local runtime and LLM gateway above (Python 3.12, FastAPI sync routes, SQLAlchemy 2.0, Alembic, Pydantic v2, `google-genai`, Jinja2 + HTMX).
**You may modify:** `app/core/**`, `app/llm/**`, `app/{main,config,db,jobs}.py`, `app/models/{__init__,base,platform}.py`, `alembic/**`, `app/web/templates/{base,error}.html`, `app/web/templates/{auth,dev}/**`, the M1 components (`flash`, `pagination`, `badge`, `empty_state`, `form_errors`), `app/web/static/**`, `app/web/filters.py`, `data/vocab/activity_fields.yaml`, root tooling files, `.github/**`, `AGENTS.md`, `CLAUDE.md`, `tests/unit/{core,llm}/**`, `scripts/{delete_user,llm_smoke}.py`, `tests/integration/test_llm_logs_page.py` (T1.6 exception).
**Keep consistent:** `app/contracts/*` must match doc 03 exactly; tables must match doc 02. On any contradiction, stop and report it.
**Do not:** add Celery/Redis/LangChain/a JS build, a serverless or multi-server hosting config, or any hosting file other than the single-VPS files of T1.12 (`docker-compose.prod.yml`, `Caddyfile`, `.env.production.example`, production `Makefile` targets); call Gemini outside `app/llm`; log prompts, tokens or user data; weaken auth to make tests pass.
**Verify first:** `google-genai` method/config names with a 10-line smoke script (DEV-07).
**Definition of done:** §11 passes in CI; `README.md` setup in ≤ 10 commands.
