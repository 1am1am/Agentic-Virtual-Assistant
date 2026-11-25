# Decisions and open items

| Item | Value |
|---|---|
| Owner | M1 (Tech Lead); updated in stand-up |
| Last update | 2026-11-25 |

Spec decisions are in `docs/00_Product_Specification.md` §6.9.3. This file tracks what is still **open** or **assumed**, and the GitHub setup status.

## Open decisions

| ID | Question | Owner | Needed by | Status |
|---|---|---|---|---|
| D-01 | Gemini model ID, embedding model ID, quota and data terms | M1 | D1 | Partly decided: T1.6 ran with `models/gemini-3.5-flash-lite` and `models/gemini-embedding-001` (set in `.env`, never in code); quota and data terms still open |
| D-02 | Does the course accept a non-conversational assistant (no chatbot) and a localhost demo? | Team | D3 | Open |
| D-08 | Official HCMUS ĐRL regulation document received | M4 | D3 | Open |
| D-14 | ĐRL period: semester or school year (from the regulation) | M4 | D3 | Open |
| D-16 | Course rubric and deliverables shared | Team | Week 1 | Open |
| — | Kickoff date: D1 assumed **Mon 16/11/2026** (`docs/planning/01` §1.1) | M1 | D1 | Assumed; confirm |
| — | Branch protection is not available (repository is private on GitHub Free, and the owner is not M1). Until the owner `1am1am` makes the repository public or upgrades the plan, the rule is manual: merge to `main` only through a PR with ≥ 1 approval and `Lint`, `Tests`, `Secret scan` all green; no force-push | Team / repo owner | D1 | Open (manual rule applies) |
| — | Name mapping M1–M9 (`docs/planning/02` §1) and GitHub handles in `.github/CODEOWNERS` | Team | D1 | Open |
| — | `add_evidence_note(kind)`: doc 03 §4.11 and IO §10.8 say `Literal["note", "link"]`, but IO §12.1 says it switches to `EvidenceKind` (`note`, `link`, `file`). Proposal: keep `Literal["note", "link"]` in P0 (files are P1) and switch to `EvidenceKind` together with the file upload | M8 + M1 | Before T8 evidence work | Open |
| — | T1.6: `version` in the front matter of `prompts/drl_tagger/v1.md` (M5), `prompts/change_summary/v1.md` (M6) and `prompts/regulation_draft/v1.md` (M4) must be `<purpose>/v1` (IO §15, doc 03 §6); today they say `v1` and `load_prompt` raises `PromptError`. Fix in a front-matter-only change (no new prompt version needed) | M4, M5, M6 | Before their first `load_prompt` call | Open |
| — | T1.6: M3 adds the conftest fixtures `capture_gateway_payloads`, `fake_llm` and `llm_memory_stores` (code in `docs/notes/t1-6-gateway-notes.md` §5) and sets `LLM_MODE=fake` for the test session | M3 | Before T3 privacy suite | Open |
| — | T1.6: `HttpOptions(timeout=30_000)` assumes milliseconds (SDK field); a probe with `timeout=1` failed at once with `ConnectTimeout`. Confirm by timing the failure if a timeout ever looks wrong. `types.Part.from_bytes` / `Part.from_text` (P1 poster) are covered by a mock test only | M1, M9 | Before P1 poster | Open |
| — | T1.6: `replay` needs a cache warmed with the same model ID, prompt version, system and user text, schema and temperature; re-warm after any of them changes | M1 + M3 | T1.11 | Open |
| — | T1.3 review: every table owner (M2, M4, M5, M6, M7, M8, M9) reviews their model file against doc 02 §4 and §10 (`docs/notes/t1-3-model-notes.md`) | M2, M4–M9 | Before the T1.3 PR is merged (MS1, D3) | Open |
| — | INV-12: the unique index of `verification_tasks` includes `coalesce(payload ->> 'report_field', '')` so that one `report_resolution` task per field can be open (M09 §7). Does M9 agree? | M9 | Before the T1.3 PR is merged | Open (M1 proposal) |
| — | A same-user re-submission that conflicts with a published activity while a `conflicting_update` task is open, and a second `possible_duplicate` candidate for one pending activity, collide with the INV-12 index; M9 must supersede or reuse the open task | M9 | Before T9 confirmation work | Open |
| — | `calendar_connections.encrypted_refresh_token` is `NOT NULL`. Should it be wiped (and so nullable) when a connection becomes `revoked`? | M7 | Before the T1.3 PR is merged | Open |
| — | Nothing in the database checks that `evidence.owner_id` equals the participation's `user_id`: service check (AUTH-02) or a composite foreign key? | M8 | Before T8 evidence work | Open |
| — | `participations.activity_id` and `term_id` have no index (doc 02 lists none); add one if the `ActivityMerged` handler or queries are slow | M8 | Before MS3 | Open |
| — | M3 builds the service-test database from `alembic upgrade head`, not `create_all`, and may reuse the enum-literal test for `test_enum_checks.py` | M3 | Before T3 fixtures | Open |
| — | Wording "SQLAlchemy 2.0" in `AGENTS.md` §2 and `docs/01` §6 versus the pinned 2.1.8; doc 02 now says "2.x (pinned 2.1.8)". Align both at their next edit | M1 | After T1.3 | Open |
| — | CSRF failures raise `ValidationError` (422) because IO §8.1 has no CSRF code. Keep, or request a `CSRF_FAILED` (403) code by contract change? M1 proposal: keep | M1 | Before MS4 | Open (M1 proposal) |
| — | `safe_next` list (IO §14.3) has no `/dashboard`, `/tasks`, `/profile`, `/submit`, `/regulation`, `/notifications` or `/activities` (list page): a deep link to them loses `next` and lands on `/` after login. Extend the list by contract change? | M1 + M7 | Before MS3 | Open |
| — | T1.7: flash messages across a redirect need storage (the session cookie holds only the CSRF token and the user id). Today a route can pass `flash_messages` for the response it renders; a message that survives a redirect needs a session or cookie change | M1 | Before MS4 | Open |
| — | T1.7: labels proposed by M1 (Frontend doc §5, "Labels added by T1.7": "Hỗn hợp", status labels, user menu, footer, pagination words, flash prefixes, network errors, auth pages) need the team's approval and, once approved, a place in the §5 table | M1 + page owners | Before MS3 | Open (M1 proposal) |
| — | T1.7: the `/_styleguide` route of Frontend doc §2 is not in doc 03 §8; adding it needs a contract change. M1 proposal: drop it, the guide is `docs/notes/t1-7-style-guide.md` | M1 | Before MS4 | Open (M1 proposal) |
| — | T1.7: `drl.regulation.get_active_regulation` (doc 03 §4.4) is not delivered yet, so the footer shows "Chưa có quy định ĐRL đang áp dụng" and no TEST banner. `RegulationDTO` has no version field: the footer shows `name` and `code` | M4 | Before MS3 | Open |
| — | T1.7: `catalog/*.html` print status and basis badges inline and no page links `catalog.css`; use `components/badge.html` and `{% block head %}` | M6 | Before MS3 | Open |
| — | T1.7: `/dev/llm-logs` shows raw UTC timestamps because `test_llm_logs_page` reads the cells; switch to `vn_datetime` together with that test | M1 | After MS3 | Open |
| — | T1.7: add the files `htmx.min.js` 2.0.11 and `pico.min.css` 2.1.1 to `app/web/static/vendor/` and write their SHA-256 into `vendor/README.md`; run the manual 360 px check (user menu on a phone, navigation scroll, forms) and attach the screenshots | M1 | T1.8 (D5), before MS3 | Open |
| — | T1.4: every module router is included with `dependencies=[Depends(require_user)]`; `tests/integration/test_authz.py` fails otherwise. Tests that list routes must use `app.openapi()` (FastAPI keeps included routers lazy, so `app.routes` shows only a few) | M1 + route owners | T1.4 | Open |
| — | `get_db` commits after `yield`; newer FastAPI may run that code after the response is sent, so a redirect could race the commit. Auth routes commit explicitly. Verify against the FastAPI docs and add a smoke test before other modules rely on it | M1 | Before MS2 | Open |
| — | Login needs `SECRET_KEY` of at least 16 characters (checked on first use; `/health` stays unchanged). `.env.example` and `README.md` must say how to generate one, and how to put `htmx.min.js` and `pico.min.css` into `app/web/static/vendor/` (T1.7) | M1 | T1.8 (D5) | Open |

## Decided

| Date | Decision |
|---|---|
| 2026-11-25 | T1.7 CI fix: `app/web/templates/tracker/item.html` called `vn_datetime(p.activity.start_has_time)` and `vn_datetime(s.start_has_time)`; the bool landed in `end` (signature: `vn_datetime(start, end, has_time=…, year_inferred=…)`) and `test_tracker_flow_conflict_partial_and_xss` failed with `AttributeError`. M8 accepted the fix and M1 made it in M8's file (one-off scope exception, same PR): both calls now use `vn_datetime(has_time=…)`. The filter signature is unchanged; the style guide §4 says to call `vn_datetime` with keywords |
| 2026-11-25 | T1.7 CI fix: `app/web/filters.py` was missing `weekday_label` (imported by `app/modules/profile/web.py` and used by `profile/busy_slots.html`, `profile/timetable.html`) and `vn_time` (used by `profile/busy_preview.html`); the import error stopped test collection of `tests/e2e`, `tests/integration` and `tests/unit/core`. Both added (9 filters). `weekday_label(n)`: 0 = Monday … 6 = Sunday (IO-35), `None` → `""`, other values returned as text. `vn_time(dt)`: aware UTC → local `HH:MM`, `None` → `""`. New guard `tests/unit/core/test_template_filters_registered.py` parses every template and fails on an unregistered filter or Jinja test |
| 2026-11-25 | T1.7: scope exceptions used once: `app/main.py` (filters, `regulation_footer` global), `app/core/templating.py` (`layout_context`, default global), `app/web/templates/{auth,dev}/**` (moved onto `base.html`; they were already in M01 §12), `tests/unit/core/{test_filters,test_base_templates,test_templating,test_components,test_auth_pages}.py` |
| 2026-11-25 | T1.7: htmx 2.0.11 and Pico 2.1.1 are the pinned versions (the npm `latest` of htmx is 2.0.11; 4.x is only the npm `next` tag and is not used). Files are local under `/static/vendor/`, never a CDN |
| 2026-11-25 | T1.7: HTMX is configured in `<meta name="htmx-config">` of `base.html`: 4xx/5xx responses are swapped with `error: true` (422 form errors and error fragments are visible), `allowScriptTags` is false. `static/js/app.js` only reports a lost connection or a timeout (texts from `data-*` attributes, inserted with `textContent`). Pico is forced to its light theme |
| 2026-11-25 | T1.7: `base.html` has no `<main>` (pages bring their own, as `catalog/*.html` already do). Blocks: `title`, `head`, `content`, `scripts`, `fragment`. `error.html` renders only the `fragment` block for HTMX requests |
| 2026-11-25 | T1.7: `app/core/templating.py` adds `is_authenticated` (the session names a user; the login check stays `require_user`) and `current_path` to every template; context processors override a route's own keys, so routes must not pass those names. `regulation_footer` is a Jinja global (default `None`, replaced in `create_app`) |
| 2026-11-25 | T1.7: `regulation_footer()` in `app/main.py` opens its own short session, calls `drl.regulation.get_active_regulation` through `getattr` until M4 delivers it, never raises and logs only the exception class. Error pages skip it (`show_regulation_footer=false`) so they render with the database down. The TEST banner text is "Dữ liệu quy định thử nghiệm" (M04) |
| 2026-11-25 | T1.7: filters return plain `str` (autoescape still applies); `None` gives `""` except `points` ("Chưa rõ"); an unknown code is returned as it is; `points` uses a decimal comma and at most 2 decimals; `category_name(code, names)` takes the names from the caller because category names live in the regulation, not in `data/vocab`; no filter reads the clock |
| 2026-11-25 | T1.7: badge macros always print a fixed Vietnamese label, never the passed value (unknown → "Chưa rõ"); `status_badge` covers `ActivityStatus` and `ScoreSource`; `pagination` keeps other query parameters, clamps the page and accepts only an internal base path; `empty_state` shows its button only for an internal href |
| 2026-11-25 | T1.7: the auth and log pages keep the markup that PostgreSQL tests read: the login error stays `<p role="alert">`, the log cells stay plain `<td>`. On the register page the summary (`form_errors`) is the only alert; inline messages are linked with `aria-describedby` |
| 2026-11-21 | T1.6: gateway modes — `real`: cache then Gemini; `fake`: `FakeLLM` rules then recorded fixtures, validated, the cache is not used; `replay`: cache only, a miss raises `LLMUnavailableError`. A cache hit is served even without a key; a miss without key or model raises `LLMUnavailableError` and the app still starts |
| 2026-11-21 | T1.6: cache key = SHA-256(purpose, model, prompt version, normalized input) joined with `\x1f`; the normalized input covers system text, user text, the converted schema and the temperature; `input_hash` in the log is the same value; fake fixtures are named by the digest of the normalized input without the model; embeddings are cached per text (task + 768 dims + text) |
| 2026-11-21 | T1.6: cache and log stores are best effort (database errors are logged with the exception class only and the call goes on), use their own session and commit independently (IO-47); `error` in the log is the exception class plus HTTP code, never a message; output tokens include "thinking" tokens |
| 2026-11-21 | T1.6: retries ×2 (1 s, 4 s) on 429, 5xx, 408, timeouts and connection errors; other 4xx and unexpected errors are not retried; every failure to get an answer is `LLMUnavailableError`; invalid output gets one corrective retry (error locations and messages only) then `LLMOutputInvalidError`. Network errors are recognised by class name because the SDK raised `httpx2` errors |
| 2026-11-21 | T1.6: quota — `LLM_MAX_CALLS_PER_MINUTE` token bucket, one token per Gemini request including retries; waits up to 10 s, then `LLMUnavailableError` and a `rate_limited` log row (IO-53 has no other class) |
| 2026-11-21 | T1.6: smoke test result (google-genai 3.3.0) — `response_schema` accepts the converted dict; the raw Pydantic schema is rejected for `additionalProperties`; `response_json_schema` also works but doc 03 §6 stays on `response_schema`; `to_gemini_schema` drops `title`, `additionalProperties` and `default`; embeddings need `output_dimensionality=768` and arrive with norm ≈ 0.59, so the gateway normalizes them |
| 2026-11-21 | T1.6: `GET /health` gains `llm` (`ok`, `misconfigured`, `fake`, `replay`); a missing key never makes `/health` 503; doc 03 §8 updated (additive, no contract version change). `GET /dev/llm-logs` is always registered behind `require_user` and answers 404 unless `SHOW_LLM_LOG_PAGE=true` (default false); it shows no content, hash or user id |
| 2026-11-21 | T1.6: `Part(mime_type, data)` is defined in `app/llm/schema.py` (doc 03 §6 used `Part` without defining it); `render_user` is a function in `prompts.py`; `PromptError(ValueError)` is the error for a bad prompt file (a developer error, not an `AppError`) |
| 2026-11-21 | T1.6: model IDs have no default in `Settings`; `/health` reports `misconfigured` in `real` mode when key, model or embed model is empty |
| 2026-11-21 | T1.6: tests use run-time placeholders for API keys (`"fake-" * 4`) because gitleaks `generic-api-key` flags any quoted key-like literal; no `.gitleaksignore` entry. Tests in `tests/unit/llm/` drop the LLM environment variables (`Settings(_env_file=None)` still reads real ones) |
| 2026-11-21 | T1.6: scope exceptions used once: `app/llm/quota.py`, `app/core/dev_routes.py`, `scripts/llm_smoke.py`, `tests/unit/core/{test_llm_stores_pg,test_health}.py`, `tests/integration/test_llm_logs_page.py` (no new `AuthzCase`: the route has no per-user data and the IO-65 sweep covers it) |
| 2026-11-14 | Module I/O rules v1.3 adopted (`docs/handoff/Module_IO_Rules.md`); contracts `1.3.0` |
| 2026-11-14 | Documentation lives in `docs/`; `AGENTS.md` is the single source of the AI rules |
| 2026-11-14 | Docker runs only the database in development; the app runs on the host (ADR-17) |
| 2026-11-14 | Conventional Commits `type(scope): Tx.y summary` |
| 2026-11-19 | T1.5: login and register redirect to `safe_next(next, "/")` (option B; resolves IO-16 versus IO §14.3); HTMX gets `HX-Redirect`; IO-16 still holds (core never imports profile; the home route decides about onboarding) |
| 2026-11-19 | T1.5: one signed cookie (itsdangerous, 7 days, HttpOnly, SameSite=Lax) holds the CSRF token and the user id; anonymous visitors get one too; login and logout start a new session; the cookie is stateless, so a stolen one works until it expires and a new `SECRET_KEY` logs everybody out |
| 2026-11-19 | T1.5: CSRF is an app-level dependency (header `X-CSRF-Token` or field `csrf_token`); no valid session → login redirect; wrong or missing token → `ValidationError` 422 |
| 2026-11-19 | T1.5: `require_user` opens its own short read session (the contract signature has no `db`) and rejects deleted and deactivated users at once; `/docs`, `/redoc`, `/openapi.json` are off (no JSON API in P0) |
| 2026-11-19 | T1.5: lockout is 5 consecutive failures for 15 minutes, stored in `users`, committed before `RateLimitedError` is raised; unknown email, wrong password and deactivated account give the same message; accepted for localhost: a 429 and the "email already registered" error reveal that an email has an account |
| 2026-11-19 | T1.5: request IDs are always generated (an incoming one is ignored); `127.0.0.1` → `localhost` with a 307, `/health` exempt; the log formatter redacts secrets in messages and tracebacks, including OAuth `?code=`/`?state=` |
| 2026-11-19 | T1.5: scope exceptions used once: `app/main.py`, `app/core/templating.py`, `app/web/templates/error.html`, `tests/integration/{conftest,test_auth_flow,test_authz}.py` (throwaway database `cq_t15_<hex>`) |
| 2026-11-17 | T1.3: one `Base` with a naming convention; primary keys are generated in Python (`uuid4`); timestamps use the database clock; `updated_at` is set by the ORM only (`onupdate`, no trigger); no `relationship()` between modules |
| 2026-11-17 | T1.3: a column is `NOT NULL` when doc 02 says so, when it has a stated default, when it is a key, or when the doc 03 DTO field is not optional; collection columns are `NOT NULL` with empty defaults (IO-08). Details in doc 02 §10 |
| 2026-11-17 | T1.3: enum CHECKs are generated from the `StrEnum` classes (`enum_check`); also added for `llm_call_logs.purpose`, `llm_cache.purpose`, `activities.reject_reason`, `participations.role`, `drl_award_options.role_condition`; `provider` is `IN ('google')`; `activity_feedback.field` is any `ActivityField` value or `all`; no CHECK on vocabulary array elements |
| 2026-11-17 | T1.3: CHECKs added beyond doc 02 and delete rules chosen where it was silent (doc 02 §10.2 and §10.3); `evidence.size_bytes` limit is 5 MiB (5,242,880) |
| 2026-11-17 | T1.3: INV-12 index is `(user_id, type, activity_id, coalesce(payload ->> 'report_field', ''))` where `status = 'open'` (M1 proposal, option 1; the alternatives were a real `report_field` column or one task per activity listing all fields) |
| 2026-11-17 | T1.3: M6 reads the view `activity_drl_filter` through its own read-only `Table` (`ACTIVITY_DRL_FILTER` in `catalog.py`); the view is not in `Base.metadata`; M5 keeps the SQL (`ACTIVITY_DRL_FILTER_VIEW_SQL`); the four columns are a contract (doc 02 §4.6) |
| 2026-11-17 | T1.3: `llm_call_logs.user_id` is `ON DELETE SET NULL` (the one database-side update of an append-only table, INV-6) |
| 2026-11-17 | T1.3: migration `0001` is written explicitly with literal names and CHECK lists and does not import `app`; a later enum change is a new revision. `downgrade` drops the three extensions as well (the earlier proposal to leave them was dropped, to match "drop everything this revision created") |
| 2026-11-17 | T1.3: database tests create and drop their own throwaway database (`cq_t13_<hex>`), skip locally without a server and fail when `CI` is set; stale databases of an interrupted run are dropped at the start of the next session; migration tests build `Config()` in code so `logging.fileConfig` does not reset the logging of other tests |
| 2026-11-17 | T1.3: scope exception used once: M1 wrote all `app/models/*.py`, `alembic/env.py`, `alembic/versions/0001_initial.py`, the `app/db.py` session factory and `tests/unit/core/*`; the owners own their model file from the merge on |
| 2026-11-16 | T1.2: `ActivityCardExtras` is in `recommendation.py` (doc 03 §3.9 wins over the comment in IO §12.2) |
| 2026-11-16 | T1.2: `DomainEvent.occurred_at` is `datetime \| None = None`; `publish()` fills it with `model_copy` |
| 2026-11-16 | T1.2: `FIELD_COLUMNS[sessions] = ("activity_sessions",)`; `status` is in `SIGNIFICANT_FIELDS` and M6 also checks that the new value is `cancelled` |
| 2026-11-16 | T1.2: every frozen DTO derives from `common.FrozenModel`; `Page` uses PEP 695 generics |
| 2026-11-16 | T1.2: the LLM schemas do not enforce the limit of 5 activities or the `LocalDT` format (M2 truncates with `TOO_MANY_ACTIVITIES` and flags unparseable dates); `ParticipationSnapshot.official_points` is enforced by M5 |
| 2026-11-15 | T1.1: the whole technology stack of `docs/01` §6 is installed with `uv`; only M1 edits `pyproject.toml` and `uv.lock` (others ask M1 for a dependency) |
| 2026-11-15 | Postgres driver is `psycopg` 3: `DATABASE_URL` starts with `postgresql+psycopg://` (`Settings` rewrites a plain `postgresql://`); the `pgvector` Python package and `tzdata` are added |
| 2026-11-15 | The database port is published on `127.0.0.1` only, host port `DB_PORT` (default 5432); fixes the wording in `docs/01` §3, `planning/03` §8, `planning/04` §2 |
| 2026-11-15 | `ruff`: rules `E,F,I,UP,B,SIM`, line length 100, `E501` and `B008` ignored; `ruff format` never touches Markdown; pytest uses `--import-mode=importlib` |
| 2026-11-15 | Secret scan is `gitleaks` (pre-commit hook + CI full-history scan; `.gitleaks.toml`, `.gitleaksignore`); coverage is reported in CI without a threshold until M3 sets one |
| 2026-11-15 | `GET /health` returns 503 with `status: degraded`, `db: error` when the database is down; `make db-reset` refuses on `APP_ENV=demo` unless `FORCE=1`; minimal `alembic.ini` and `alembic/env.py` exist from T1.1 (T1.3 extends them) |
| 2026-11-22 | Contracts `1.3.1` (additive) for M6's request: `batch_activity_count`, cancel/postpone notice (`notice`), `NoticeTargetNotFoundError`, `notice_action` answers. Version `1.3.1`, not `1.4.0`. Notes for M2/M6/M9: `docs/notes/notice-contract-1-3-1-notes.md` |
| 2026-11-22 | `UpsertOutcome.notice_target_ids` added to 1.3.1 (CR-39) so M6 can pass several possible notice targets to M9; empty for every other outcome |
| 2026-11-22 | When the LLM's flag and `notice.kind` disagree, M2 uses `unclear` and adds `contradictory_values`: a contradictory signal never auto-cancels. `LLMActivity.notice` has a Python default (old outputs stay valid); `to_gemini_schema()` forces every property required |
| 2026-11-22 | `field_choices[STATUS]` stays accepted by `ConfirmationAnswer` (additive release) but is deprecated: M9 must read `notice_action` (IO-26). Reject the key in a later contract change if M9 confirms nothing uses it |

## GitHub setup (repository `1am1am/Agentic-Virtual-Assistant`)

Done in the repository files: PR template, issue templates (Task, Contract change), CODEOWNERS skeleton, `.gitattributes`, CI workflow (`.github/workflows/ci.yml`), pre-commit config (T1.1).

To do in the GitHub web UI by a repository admin:

| Step | Where | Setting |
|---|---|---|
| 1 | Settings → Branches → Add branch protection rule (or Rules → Rulesets) for `main` | Require a pull request before merging, 1 approval; block force pushes; block deletion. Add "Require status checks": `Lint`, `Tests`, `Secret scan` (select them after CI has run once on a PR). Turn on "Require review from Code Owners" once CODEOWNERS has real handles |
| 2 | Issues → Labels | Create `P0-blocker`, `bug`, `contract-change`, `regulation`, `oauth`, `task`, and `module:core`, `module:llm`, `module:contracts`, `module:extraction`, `module:quality`, `module:regulation`, `module:notifications`, `module:drl`, `module:catalog`, `module:calendar`, `module:recommendation`, `module:profile`, `module:tracker`, `module:ingestion`, `module:verification`, `module:web` |
| 3 | Projects → New project (Board) | Columns Backlog, Ready, In progress, Review, Done, Blocked; one issue per task T1.1…T9.9 |
| 4 | Settings → General → Pull Requests | Allow squash merging only; automatically delete head branches |

Note: on GitHub Free, branch protection for **private** repositories is not available; if the repository is private, use a public repository, GitHub Team/Pro, or agree to follow the rule manually.
