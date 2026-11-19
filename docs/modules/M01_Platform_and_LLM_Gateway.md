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
- Auth: register, login, logout, Argon2, signed session cookie (`COOKIE_SECURE=false` on http), login rate limit, `require_user`, authz test framework. No roles.
- `AppError` hierarchy, request ID middleware, logging config, event bus, `timeutil`, `encrypt_secret`/`decrypt_secret` (Fernet), `canonicalize_url`/`activity_url`/`safe_next` (`app/core/urls.py`), `load_fixture` for stubs (`app/core/stubs.py`).
- Contracts v1.3 in `app/contracts/` and the change process; `AGENTS.md` (single source of the AI rules) and `data/vocab/activity_fields.yaml`.
- LLM gateway: `generate_structured`, `generate_text` (P1), `embed_texts`, prompt loading, cache, call log, `real/fake/replay`, quota guard.
- `/dev/llm-logs` page (no content), `scripts/delete_user.py`, `make backup` / `make restore`.
- Integration lead in Week 2: keeps `main` green, runs the demo-laptop setup with M4.

Out of scope: module business logic, prompt wording, Google Calendar (M7).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| `.env` (`DATABASE_URL`, `SECRET_KEY`, `GEMINI_*`, `LLM_MODE`, `GOOGLE_*`, `CALENDAR_TOKEN_KEY`, `APP_ENV`, flags) | Running app; `Settings` |
| Register/login forms | `users` rows, session cookie |
| LLM requests (purpose, prompt version, content, schema) | Validated objects; `llm_call_logs`, `llm_cache` rows |

## 4. Data structures
Tables: `users`, `llm_call_logs`, `llm_cache` (doc 02 §4.1). All of `app/contracts`. Gateway types: `LLMResult[T]`, `PromptTemplate(purpose, version, system, user_template)`.

Prompt file `prompts/<purpose>/vN.md`: front matter (`purpose`, `version`, `model_notes`), `## system`, `## user` with `{reference_date}` and `{content}` placeholders.

## 5. APIs and interfaces
Doc 03 §4.1 and §6 (binding). Internal helpers: `hash_password`, `verify_password`, `issue_session`, `read_session`, `csrf_token`, `verify_csrf`, `FakeLLM.register(purpose, matcher, response)`. Routes: `/login`, `/register`, `/logout`, `/health`, `/dev/llm-logs`.

## 6. Dependencies
None upstream. Downstream: every module. On Day 3 every module's `service.py` must exist with stubs so `create_app()` starts.

## 7. Main processing flows
**Structured generation:** cache key → hit → log + return; `fake` → fixture; `replay` → cache only, miss = `LLMUnavailableError`; else call Gemini with `response_schema` → validate → one retry with the error appended → retries ×2 on 429/5xx/timeout (1 s, 4 s) → log row → cache → `LLMResult`. Logs and cache rows are written in the gateway's own session and committed independently of the caller.

**Event bus:** `publish` sets `occurred_at` with `event.model_copy(update={"occurred_at": now()})` (the field is `None` until then), appends to `db.info["events"]`; SQLAlchemy `after_commit` dispatches; `after_rollback` clears.

**Login:** lowercase email → lock check → Argon2 verify → failures counted (lock 15 min after 5) → cookie → redirect to `safe_next(next, "/")` (option B, decided 2026-11-19; IO §14.3). The home route (M7) redirects to `/onboarding` when the profile is not onboarded, so `app/core` never imports a module (ADR-14).

**Start-up:** `alembic upgrade head` (in the container command) → `create_app()` → register jobs from `app/jobs.py` → run start-up jobs once (notification catch-up, task expiry, stale calendar sync) in a background thread so the first page is not blocked.

## 8. Error handling and edge cases
- Gemini schema subset: `to_gemini_schema()` inlines `$defs` and turns `anyOf null` into `nullable`; unit-test with every LLM schema. Pydantic also emits `additionalProperties: false` (from `extra="forbid"`) and `title` in the schemas of `ExtractionOutputLLM` and `TaggerOutputLLM`: in the T1.6 smoke test (DEV-07) find which keywords the installed `google-genai` rejects (expected: these two) and make the converter drop them.
- Missing API key in `real` mode → app starts; `/health` shows `llm: misconfigured`; LLM calls raise `LLMUnavailableError`.
- `LLM_MAX_CALLS_PER_MINUTE` token bucket.
- Opening the app via `127.0.0.1` → middleware redirects to `localhost` (cookie and OAuth host must match).
- Event handler exception → logged; other handlers still run.
- Laptop sleeps → jobs resume; catch-up handled by modules' start-up jobs.

## 9. Testing requirements
- Unit: password hashing, session signing/expiry, CSRF, rate limit, `to_gemini_schema`, cache key, retry policy (mock client), fake/replay, Fernet round trip, event dispatch after commit only.
- Integration: register → login → `/profile`; anonymous → redirect; `tests/integration/test_authz.py` framework (others add their routes).
- **Auth tests (T1.5):** `tests/unit/core/` `test_security`, `test_logging`, `test_middleware`, `test_deps`, `test_auth_routes` (the last one on a real PostgreSQL, throwaway database); `tests/integration/` `conftest.py` (database `cq_t15_<hex>`, `login_as`, `make_user`), `test_auth_flow.py`, and `test_authz.py`: module owners append an `AuthzCase` to `AUTHZ_CASES` (see the file's docstring); the same file sweeps every route of the app and fails when one neither is public nor calls `require_user`. Enumerate routes with `app.openapi()`, not `app.routes` (newer FastAPI keeps included routers as lazy objects).
- **Contract tests (T1.2):** `tests/contract/test_contracts_basic.py` checks imports, the enum snapshot taken from doc 03 §2 and IO §12.1, the frozen/forbid policy, the field maps, the keys of `activity_fields.yaml` and the JSON round trip of the key DTOs. Change an enum, DTO or field map and the docs and this test in the same PR.
- **Privacy test helper:** `capture_gateway_payloads()` fixture used by M3 to assert no personal fields in prompts.
- CI: ruff, pytest with Postgres, coverage, secret scan.

## 10. Files / components
`pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `Makefile` (`dev`, `up`, `down`, `test`, `lint`, `db-reset`, `backup`, `restore`), `.github/workflows/ci.yml`, `.pre-commit-config.yaml`, `CODEOWNERS`, `app/{main,config,db,jobs}.py`, `app/core/{deps,security,auth_routes,errors,events,timeutil,crypto,urls,stubs,logging,middleware,templating}.py`, `app/llm/{gateway,schema,embeddings,cache,fake,prompts,logging}.py`, `app/contracts/*.py`, `app/models/{base,platform}.py`, templates `base.html`, `error.html`, `auth/{login,register}.html`, `dev/llm_logs.html`, `components/{flash,pagination,badge,empty_state,form_errors}.html`, `app/web/static/**`, `data/vocab/activity_fields.yaml`, `AGENTS.md`, `CLAUDE.md`, `.github/**`, `app/web/filters.py`, `alembic/versions/0001_initial.py`, `scripts/delete_user.py`.

## 11. Acceptance criteria
- `make up` on a fresh clone → `http://localhost:8000/health` 200 with `db: ok` (Day 2).
- Contracts v1.3 merged with all owners' approval; initial migration creates every table in doc 02 (Day 3).
- AUTH-01/02 acceptance incl. IDOR tests; QA-02: one log row per LLM call, no prompt text or email in logs (test).
- Gateway: schema-valid extraction output in `real` mode; second identical call is a cache hit; whole test suite runs in `fake`; `replay` works offline.
- `make backup` + `make restore` round trip tested once (Day 11).

## 12. AI coding assistant handoff
**Your task:** implement the platform, local runtime and LLM gateway above (Python 3.12, FastAPI sync routes, SQLAlchemy 2.0, Alembic, Pydantic v2, `google-genai`, Jinja2 + HTMX).
**You may modify:** `app/core/**`, `app/llm/**`, `app/{main,config,db,jobs}.py`, `app/models/{__init__,base,platform}.py`, `alembic/**`, `app/web/templates/{base,error}.html`, `app/web/templates/{auth,dev}/**`, the M1 components (`flash`, `pagination`, `badge`, `empty_state`, `form_errors`), `app/web/static/**`, `app/web/filters.py`, `data/vocab/activity_fields.yaml`, root tooling files, `.github/**`, `AGENTS.md`, `CLAUDE.md`, `tests/unit/{core,llm}/**`, `scripts/delete_user.py`.
**Keep consistent:** `app/contracts/*` must match doc 03 exactly; tables must match doc 02. On any contradiction, stop and report it.
**Do not:** add Celery/Redis/LangChain/a JS build or public-hosting config; call Gemini outside `app/llm`; log prompts, tokens or user data; weaken auth to make tests pass.
**Verify first:** `google-genai` method/config names with a 10-line smoke script (DEV-07).
**Definition of done:** §11 passes in CI; `README.md` setup in ≤ 10 commands.
