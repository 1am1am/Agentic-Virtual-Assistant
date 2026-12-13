# Changelog

Contract and documentation versions (`docs/03_API_and_Integration_Contracts.md` §10). Newest first.

## Unreleased — 2026-12-13 (change emails; contracts stay `1.3.2`)

Feature (off until `CHANGE_EMAIL_SINCE` is set)
- Students are emailed about significant changes and cancellations of activities they have planned or registered, if the web notification is still unread after 10 minutes. Pending changes of one activity share one email. At most 60 change emails per 24 hours; nothing older than 24 hours or than the switch-on time.
- Opt-out on the Account page (`POST /account/email-notices`), on by default. The privacy page describes the emails.

Code, configuration and schema
- Migration `0011`: `users.email_change_notices`; `notifications.email_attempts`, `email_next_at`, `email_sent_at`, `email_done_at` and a partial index.
- New: `app/modules/notifications/{jobs,mail}.py`, `data/config/notification_email.yaml`. `app/jobs.py` runs the job every minute when enabled.
- `app/core/account_mail.py`: `send_mail` returns sent, temporary or permanent; account mail uses it. `app/core/accounts.py`: `change_mail_address`.
- `tests/contract/signatures.txt`: two new lines. `.env.example` and `.env.production.example`: `CHANGE_EMAIL_SINCE`; the production template also gains the `AUTH_*` names.
- No contract or dependency change.

## 1.3.2 — 2026-11-30 (T1.13 `safe_next` list, CR-40; additive)

Contracts (`CONTRACTS_VERSION = "1.3.2"`; additive, approved by M1 alone: doc 03 §10 step 3; no DTO, enum, event, route, signature or database change)
- IO §14.3 and `core.urls.safe_next`: the list of accepted return paths gains `/dashboard`, `/tasks`, `/profile`, `/submit`, `/regulation`, `/notifications` and `/activities` (the list page), each the path itself or anything below it, and the prefixes `/submissions/`, `/confirm/` and `/reports/` (they need an id: the bare path stays rejected). `/onboarding`, `/calendar`, `/tracker`, `/recommendations` and `/` are unchanged; `/activities/` is now covered by the `/activities` rule.
- Every rejection rule is unchanged: `//host`, absolute URLs, backslashes, control characters, `.` and `..` segments, `%2e`, `%2f`, `%5c`.
- Effect: a guest who opens one of these pages is sent to the login with `next` and returns to the same page (query string kept) after login or register. Callers (M7, M8, M9) need no change; `app/modules/profile/web.py` can drop its local `_safe_next` (follow-up for M8).

Code and tests (no dependency, migration or other-module change)
- `app/core/urls.py`: segment prefixes and plain prefixes as two tuples; `safe_next` docstring and doctests.
- `tests/unit/core/test_urls.py`: every new path in four shapes, the prefixes with an id, the bare prefixes rejected, 17 hostile variants of each new path. `test_auth_routes.py`, `test_deps.py` and `test_contracts_basic.py`: cases that pinned the old list or version are updated. `tests/integration/test_auth_flow.py`: a deep link to `/dashboard?x=1` survives the login; dangerous `next` values go home.

Documentation
- `Module_IO_Rules.md` (status, §14.3, version strings, §16 CR-40), doc 03 §10 (current version), `docs/notes/decisions.md` (open item closed, two follow-ups: M8 local `_safe_next`, UI PoC test U01).

## Unreleased — 2026-11-21 (T1.6 LLM gateway; contracts stay `1.3.0`)

LLM gateway (`app/llm/`; no contract, dependency, migration or other-module change)
- The only door to Gemini: `generate_structured`, `generate_text` (P1) and `embed_texts` in `gateway.py`, with `schema.py` (`to_gemini_schema`, `LLMResult`, `PromptTemplate`, `Part`), `prompts.py` (`load_prompt`, `render_user`, `PromptError`), `cache.py`, `logging.py`, `quota.py`, `embeddings.py`, `fake.py` and `_sdk.py` (imports `google-genai` without its `SyntaxWarning`).
- `to_gemini_schema()` inlines `$ref`, turns `X | None` into `nullable`, drops `title`, `additionalProperties` and `default`, and raises `ValueError` for what Gemini cannot express (found with the real smoke call: the raw Pydantic schema is rejected).
- Modes: `real` (cache, then Gemini), `fake` (rules or recorded fixtures, no cache, same Pydantic validation) and `replay` (cache only; a miss raises `LLMUnavailableError`). A cache hit is served without a key; a miss without key or model raises `LLMUnavailableError`.
- Cache key = SHA-256 of purpose, model, prompt version and the normalized request (system, user, converted schema, temperature); `timetable` is never cached. Embeddings are cached per text.
- Retries: two transport retries on 429, 5xx, 408, timeouts and network errors (1 s, 4 s; classified by exception class name, no `httpx` import); one corrective retry with the validation error locations (never the rejected values); other errors fail at once. Every "no answer" is `LLMUnavailableError`, an invalid answer after the retry is `LLMOutputInvalidError`.
- Token bucket (`LLM_MAX_CALLS_PER_MINUTE`): one token per API request; waits up to 10 s, then `LLMUnavailableError` and a `rate_limited` log row.
- One content-free `llm_call_logs` row per call, written with the cache rows in the gateway's own session and committed independently of the caller (IO-47); `error` holds the exception class and HTTP code only. Payload observers (`capture_payloads`) see every prompt before the cache lookup, for M3's privacy test.
- Embeddings: batches of at most 100, vectors L2-normalized (the API returns vectors of length about 0.59), shape checked.

Platform
- `app/config.py`: `gemini_api_key` (`SecretStr`), `gemini_model`, `gemini_embed_model`, `llm_max_calls_per_minute`, `show_llm_log_page`; model IDs have no default and live in `.env`.
- `GET /dev/llm-logs` (`app/core/dev_routes.py`, `dev/llm_logs.html`): registered behind `require_user`, 404 unless `SHOW_LLM_LOG_PAGE=true`, never selects the hash or user id. `GET /health` gains `llm: ok | misconfigured | fake | replay` (a missing key never gives 503).
- `scripts/llm_smoke.py`: real-API end-to-end check, not run in CI.
- `tests/contract/signatures.txt` lists the public gateway functions; helpers stay private.

Tests
- `tests/unit/llm/` (schema, prompts, cache, logging, fake, quota, embeddings, gateway with a scripted client, smoke script), `tests/unit/core/test_llm_stores_pg.py` and `test_health.py`, `tests/integration/test_llm_logs_page.py`; PostgreSQL tests use a throwaway database as in T1.3.

Documentation
- New `docs/notes/t1-6-gateway-notes.md` (including the fixtures M3 adds); docs 02, 03, IO rules, `M01` and `decisions.md` updated; doc 03 §8 `/health` shows `llm`.

## Unreleased — 2026-11-19 (T1.5 authentication and security; contracts stay `1.3.0`)

Platform (`app/core/`, `app/main.py`, `app/web/templates/`; no contract, dependency, migration or other-module change)
- Auth: register, login, logout (`auth_routes.py`). Argon2id hashes, re-hashed after a login when the parameters change. One signed cookie (itsdangerous, 7 days, HttpOnly, SameSite=Lax, `Secure` = `COOKIE_SECURE`) holds the CSRF token and the user id; login and logout start a new session. `SECRET_KEY` must have at least 16 characters (checked on first use).
- Lockout: 5 consecutive wrong passwords lock the account 15 minutes (`failed_login_count`, `locked_until`), `RateLimitedError` (429); the counter is committed before the error is raised; unknown email, wrong password and deactivated account give the same message.
- After login and register the user goes to `safe_next(next, "/")` (option B of IO §14.3); HTMX gets `HX-Redirect`.
- CSRF: an app-level dependency checks every POST, PUT, PATCH and DELETE (header `X-CSRF-Token` or field `csrf_token`); no valid session → login redirect, wrong or missing token → `ValidationError` 422.
- `require_user` (own short read session) rejects missing, expired, forged, deleted and deactivated users; `get_db` commits on success and rolls back on error.
- Middleware and errors: `X-Request-ID` on every response (always generated), `127.0.0.1` → `localhost` (307, `/health` exempt), one place for error pages and HTMX fragments (`error.html`), validation errors never echo input, `/docs`, `/redoc` and `/openapi.json` are off.
- Logging: stdout, request ID on every line, redaction of passwords, cookies, tokens, OAuth query parameters, hashes and keys in messages and tracebacks.
- New `app/core/templating.py` (shared Jinja2 environment with `csrf_token` in every context). The auth and error templates are minimal and standalone until T1.7.

Tests
- `tests/unit/core/`: `test_security`, `test_logging`, `test_middleware`, `test_deps`, `test_auth_routes` (real PostgreSQL).
- `tests/integration/`: `conftest.py` (throwaway database `cq_t15_<hex>`, `login_as`), `test_auth_flow`, `test_authz` (framework with a self-test, plus a sweep that fails when a route is neither public nor behind `require_user`).

Documentation
- `Module_IO_Rules.md` (§10.1, IO-16 table, CR-22, IO-65, §17) and `M01` (§7, §9, §10): login redirect is option B, IO-65 enforcement and tests, new file. `docs/notes/decisions.md`: T1.5 decisions and open items. M7 is informed: the home route is unchanged.

## Unreleased — 2026-11-17 (T1.3 ORM models and initial migration; contracts stay `1.3.0`)

Database (`app/models/`, `alembic/versions/0001_initial.py`; no contract, dependency or other-module change)
- All 13 model files implemented (28 tables of doc 02, P1 tables included); headers say `Status: implemented (T1.3)`. One `Base` with a naming convention for primary keys, foreign keys, uniques, indexes and CHECKs; helpers `enum_check` / `values_check` build every enum CHECK from the `StrEnum` classes; UUID and timestamp mixins; no `relationship()` between modules.
- Migration `0001`: the three extensions, all tables, indexes (HNSW, GIN, trigram, partial and descending), the view `activity_drl_filter`. Written as explicit `op.*` calls with literal names and literal CHECK lists; it does not import `app`. `downgrade` removes everything it created, the extensions included.
- INV-1, INV-2, INV-3, INV-4, INV-5 (CHECK part), INV-7, INV-8, INV-12 and INV-13 are enforced by the database and tested on both a `create_all` and a migrated database.
- INV-12: the unique index of `verification_tasks` includes `coalesce(payload ->> 'report_field', '')`, so one `report_resolution` task per reported field can be open (M09 §7). Needs M9's sign-off.
- Added where doc 02 was silent (doc 02 §10): CHECKs for lowercase email, `llm_*` privacy rules, point ranges, score `stage`, term dates, busy-slot shape, evidence size, text lengths; delete rules `llm_call_logs.user_id SET NULL`, `regulation_passages.regulation_version_id CASCADE`, `term_targets.term_id CASCADE`; `NOT NULL` for every column whose DTO field is not optional.
- `app/db.py`: `session_factory_for(engine)` and a cached `get_session_factory()`; `get_engine` and `ping_db` unchanged. `alembic/env.py`: `target_metadata`, `compare_type=True`, a connection may be passed in `config.attributes["connection"]`, `fileConfig(..., disable_existing_loggers=False)`. `alembic.ini` and `app/config.py` unchanged.

Tests (`tests/unit/core/`, 253 tests; the database tests need `docker compose up -d db`)
- Structure tests per model file (columns, types, nullability, names, delete rules, index DDL) and real-database tests for every invariant above, the delete rules, vector and trigram queries, and the account deletion of doc 02 §6.
- `test_migration_0001.py`: upgrade on an empty database, the table list equals doc 02 §4, the migrated schema equals the one built from the models (columns, constraints, indexes, view), `alembic check` finds no drift, the CHECK literals equal the enums, downgrade and re-upgrade, offline SQL mode.
- Every database test uses its own throwaway database (`cq_t13_<hex>`), skipped locally without a server and failing when `CI` is set; databases left by an interrupted run are dropped at the start of the next session.

Documentation
- Doc 02: header (SQLAlchemy 2.x, pinned 2.1.8), §1 (names, foreign keys, `updated_at`), §4.1, §4.2, §4.6, §4.8, §5 (INV-5, INV-6, INV-12), §6, §7, new §10 (implementation notes); an unescaped `|` in the `field_sources` row of the `activities` table is escaped. `docs/notes/decisions.md` updated; new `docs/notes/t1-3-model-notes.md` with a section per table owner.

## Unreleased — 2026-11-16 (T1.2 Contracts implemented; contracts stay `1.3.0`)

Contracts (`app/contracts/`, `CONTRACTS_VERSION = "1.3.0"`, no version bump: the text of docs 03 and IO is brought in line with the code before any module imports it)
- All 13 modules implemented per docs/03 §2-§3 and §5: 40 enums, every DTO, the six events; headers say `Status: implemented (T1.2)`.
- New `common.FrozenModel` (`ConfigDict(frozen=True, extra="forbid")`): every frozen DTO and `DomainEvent` derive from it. `ActivityEdit`, `ConfirmationAnswer`, `ProfileUpdate` and `TransitionRequest` are not frozen and keep `extra="forbid"`. `Page` is written `class Page[T](FrozenModel)` (PEP 695, ruff UP046).
- `activity.py` defines read-only `FIELD_COLUMNS`, `LLM_FIELD_KEYS`, `SIGNIFICANT_FIELDS` and `DRL_RELEVANT_FIELDS` from the IO §4 table. `FIELD_COLUMNS[sessions]` is the table `activity_sessions`; `status` is significant only when the new value is `cancelled` (M6 checks the value).
- `DomainEvent.occurred_at` is `datetime | None = None`; `publish()` fills it with `model_copy` (docs 03 §5, IO §7.1 corrected).
- `ActivityCardExtras` lives in `recommendation.py` (doc 03 §3.9); the comment in IO §12.2 is corrected.
- `RegulationDTO.total_max` default is `100.0`.
- Limits that are not enforced by the LLM schemas (at most 5 activities, `LocalDT` patterns) stay with M2.
- `ParticipationSnapshot.official_points` is required when `status=confirmed`; M5 enforces it, not the DTO.

Tests
- `tests/contract/test_contracts_basic.py` (91 tests): imports, enum snapshot from the docs, frozen/forbid policy, field maps, `activity_fields.yaml` keys, JSON round trip of 29 key DTOs.

Documentation
- Doc 03 (status, §2 field maps, §3.1 `FrozenModel`, §3.6, §5, `publish`), IO rules (§4, §7.1, §10.1, §12.1, §12.2, §16 CR-32 to CR-34), `M01_Platform_and_LLM_Gateway.md` (§7, §8, §9), `docs/notes/decisions.md`, new `docs/notes/t1-2-contract-notes.md` with notes for M2-M9.

## Unreleased — 2026-11-15 (T1.1 Foundation; contracts stay `1.3.0`)

Tooling and runtime
- `pyproject.toml` + `uv.lock` (full stack of `docs/01` §6; only M1 edits them), ruff, pytest and coverage config, `.python-version`.
- `Makefile` (`dev`, `up`, `down`, `test`, `lint`, `db-reset`, `backup`, `restore`), `Dockerfile`, `docker-compose.yml` (database on `127.0.0.1:${DB_PORT:-5432}`, app on `127.0.0.1:8000`), `.dockerignore`.
- CI (`Lint`, `Tests` with Postgres + pgvector, `Secret scan`), pre-commit (ruff, gitleaks), `.gitleaks.toml`, `.gitleaksignore`.
- Minimal `app/config.py`, `app/db.py`, `app/main.py` (`GET /health`), `alembic.ini` and `alembic/env.py`; unit tests in `tests/unit/core/`.
- `.env.example`: `DATABASE_URL` uses `postgresql+psycopg://`; new `DB_PORT`.

Documentation
- Database port wording fixed (`docs/01` §3, `planning/03` §8, `planning/04` §2); technology and configuration tables updated; setup notes in `Module_Workflow_Guide.md` §8; decisions logged in `docs/notes/decisions.md`; PR template asks about dependency changes.

## 1.3.0 — 2026-11-14

Documentation
- Moved the documentation from `rules/` to `docs/`; superseded proposals are in `docs/archive/`.
- `AGENTS.md` is the single source of the AI coding rules; `CLAUDE.md` imports it; `.github/copilot-instructions.md` and `.cursor/rules/` point to it.
- Adopted the module I/O rules (`docs/handoff/Module_IO_Rules.md`) and merged them into doc 01/02/03, the module docs, the Frontend doc and planning.
- `docs/Module_Workflow_Guide.md`: per-module "what the AI must read" table, Windows setup, Git rules.
- Planning: calendar for D1–D15 (D1 assumed Mon 16/11/2026), Conventional Commits, labels, issue templates, Windows-friendly setup without `make`, contract test layer.
- New `docs/notes/decisions.md` for open decisions.

Contracts (`CONTRACTS_VERSION = "1.3.0"`)
- New enums: `ExtractionStatus`, `LLMPurpose`, `LLMCallStatus`, `FeedbackStatus`, `RegulationStatus`, `TermScope`, `BusySlotKind`, `BusySlotSource`, `EvidenceKind`, `IntervalKind`, `ScoreStage`, `UncertaintyCode`, `WarningCode`.
- New DTOs: `CurrentUser`, `ConflictSource`, `PointRange`, `Suggestion`, `FetchResult`, `DedupFeatures`, `ParticipationSnapshot`, `RankComponents`, `ActivityCardExtras`, `StatusHistoryEntry`, `NotificationPayload`.
- Field references use `ActivityField` everywhere; `FieldWarning.message` → `message_vi`; `Interval.kind`; typed payloads replace `dict`, `Any` and tuples.
- `drl.sync_participation_scores(snapshot)` replaces `on_participation_attended`, `on_participation_unattended` and `record_official_result`; new job `sweep_unevaluated`.
- `notify` takes a typed `payload`; the notifications service builds `dedupe_key`.
- New functions: `extraction.current_prompt_version`, `catalog.link_source`, `catalog.find_by_canonical_url`, `catalog.dedup_features`, `verification.list_reported_activity_ids`, `profile.resolve_term`, `core.urls.canonicalize_url` / `activity_url` / `safe_next`, `core.stubs.load_fixture`.
- Event `UserContextChanged` replaces `CalendarSynced` and the public `invalidate_user_cache`; catalog events carry `actor_user_id`; `ActivityChanged` carries `changes`.
- New error code `INVALID_STATE`; exception class per code.

Database
- `raw_announcements.extraction_prompt_version`, `score_entries.stage`, `overall_basis` in the view `activity_drl_filter`.

## 1.2.0 — 2026-11-13

- Localhost instead of hosting; Google Calendar (busy-time import + add-to-calendar); user verification instead of moderators; chatbot removed (`docs/README.md`).
