# 01 — Architecture Overview

| Item | Value |
|---|---|
| Project | CampusQuest Assistant — localhost web app that helps HCMUS students find, evaluate and track activities that give **ĐRL** (Điểm Rèn Luyện, conduct score) |
| Document owner | M1 (Tech Lead) |
| Status | **v1.3** (2026-11-14) — matches `00_Product_Specification.md` v1.2; module boundaries follow `handoff/Module_IO_Rules.md` |
| Related | `02_Database_Design.md`, `03_API_and_Integration_Contracts.md`, `modules/*.md`, `planning/*.md` |

> **Summary.** One Python web application (modular monolith): FastAPI + Jinja2/HTMX pages, PostgreSQL + pgvector, Google Gemini for reading announcements, Google Calendar for free/busy times. It runs on **localhost** with Docker Compose. Nine modules live in one repository and talk only through typed service functions and a small event bus. The LLM only reads **public announcement text**. Personal data (profile, scores, calendar) is processed only by Python on the local machine. There is **no moderator role and no chatbot**: when the AI is unsure, the submitting user confirms.

---

## 1. Architecture principles

| # | Principle | Consequence |
|---|---|---|
| P1 | **Modular monolith** | One app, one database, one repository. Boundaries enforced by folders, contracts and review. |
| P2 | **Contracts first** | Shared types are Pydantic models in `app/contracts/`, frozen on Day 3. Modules never import other modules' ORM models or internals. |
| P3 | **The LLM understands; Python decides** | Gemini extracts facts and tags. Validation, duplicates, ĐRL points, conflicts, ranking and score math are deterministic Python. |
| P4 | **The user is the reviewer** | Uncertain AI output is never published silently: the submitter confirms it. Every field records whether its value came from the AI or a user. |
| P5 | **Privacy by construction** | Prompt builders accept only public data. Calendar data is busy intervals only (no titles), encrypted tokens, never sent to the LLM. |
| P6 | **One gateway per external AI/API** | Gemini only via `app/llm/gateway.py`; Google Calendar only via `app/modules/calendar/google_client.py`. Both have `fake` modes for tests and offline demos. |
| P7 | **Append-only history** | Raw announcements, extraction runs, revisions and evaluations are never updated in place. |
| P8 | **Fail soft** | If Gemini or Google is down, input is kept and browsing, tracking and recommendations (with manual busy slots) keep working. |
| P9 | **Configuration over code** | Prompts, vocabularies, regulation rules, thresholds and weights live in `prompts/` and `data/`. |
| P10 | **Small scale** | Localhost, one process, ≤ 20 local users, ≤ 2,000 activities. No Celery, Redis, microservices or public hosting. |

---

## 2. System context

```mermaid
flowchart LR
  S[Browser on the same laptop<br/>http://localhost:8000] --> APP
  subgraph LAPTOP[Team laptop - Docker Compose]
    subgraph APP[CampusQuest app container]
      WEB[FastAPI routes + Jinja2/HTMX]
      MODS[Modules]
      GW[LLM gateway]
      GC[Google Calendar client]
      JOBS[APScheduler jobs]
    end
    DB[(PostgreSQL 16 + pgvector)]
  end
  APP --> DB
  GW -->|public text only| GEM[Google Gemini API]
  GC -->|OAuth, free/busy only| GCAL[Google Calendar API]
  MODS -->|HTTP GET, SSRF-guarded| WWW[Public HCMUS / faculty pages]
  S -.add-to-calendar link.-> GWEB[calendar.google.com]
```

| External system | Used for | Data sent | Failure behavior |
|---|---|---|---|
| Gemini API | Extraction, ĐRL feature tagging, embeddings; P1: poster, timetable, change summary | Public announcement content only (P1 timetable: text the user pasted, with warning) | Retry ×2 → message; rest of app works; `replay` cache for demo |
| Google Calendar API | Free/busy query (+ calendar list if scope allowed) | OAuth token; time window; calendar IDs | Keep last import; "Cập nhật lịch" retry; manual slots still work |
| calendar.google.com (link) | "Thêm vào Google Calendar" opens a pre-filled event in the user's browser | Activity title/time/location in the URL, sent by the browser when the user clicks | No server dependency |
| Public web pages | URL submission | HTTP GET, generic User-Agent | Explanation + manual text form |

The app binds to `127.0.0.1:8000`; the database port is published only on `127.0.0.1` (host port `DB_PORT`, default 5432) so the host-run app can connect; it is never exposed to the network. Internet is needed only for Gemini, Google and URL fetching.

---

## 3. Component view

```mermaid
flowchart TB
  subgraph CORE[Platform - M1: app/core, app/llm, app/contracts]
    AUTH[auth, sessions, CSRF]
    EVT[event bus]
    LLM[LLM gateway, embeddings, cache, call log]
  end
  ING[ingestion - M9] --> EXT[extraction - M2]
  ING --> CAT[catalog - M6]
  ING --> VER[verification - M9]
  VER --> CAT
  EXT --> REG[drl.regulation - M4]
  CAT -- events --> EVT
  EVT --> EVA[drl.evaluation + scores - M5]
  EVT --> TRK[tracker - M8]
  EVA --> REG
  REC[recommendation - M7] --> CAT & EVA & PRO
  PRO[profile + schedule - M8] --> CALM[calendar - M7]
  TRK --> EVA & PRO & NOTI[notifications - M4]
  VER --> NOTI
  CALM --> GCAPI[(Google Calendar API)]
  EXT & CAT & EVA --> LLM
  QA[quality - M3] -. guardrails, evaluation .-> EXT
```

### 3.1 Component responsibilities

| Component | Package | Owner | Responsibilities | Does **not** do |
|---|---|---|---|---|
| Platform | `app/core`, `app/main.py`, `app/config.py`, `app/db.py`, `app/contracts` | M1 | App factory, settings, DB session, auth, CSRF, errors, event bus, time utils, base templates, contracts custodian, Docker/CI | Module business logic |
| LLM gateway | `app/llm` | M1 | Gemini structured output, embeddings, cache, retries, call log, `real/fake/replay` | Prompt content |
| Ingestion | `app/modules/ingestion` | M9 | Text/URL (P1 poster) submission, SSRF-safe fetch, pipeline orchestration, status page, re-fetch | Meaning of the text |
| Verification | `app/modules/verification` | M9 | Verification tasks, confirmation screen, user reports ("Báo sai thông tin"), task expiry | Storing activity fields (calls catalog) |
| Extraction | `app/modules/extraction` | M2 | Prompt, normalization, validation, confidence, `uncertain_fields`, `needs_user_confirmation` | Storing activities, duplicates, ĐRL points |
| Quality | `app/modules/quality`, `scripts/run_eval.py`, `data/golden`, `tests/` infra | M3 | Golden dataset, metrics, guardrails, shared fixtures, integration/E2E tests | Production features |
| Regulation | `app/modules/drl/regulation*` | M4 | Regulation YAML, loader, versions, alias mapping, explicit-points check, `/regulation` page; P1 passages | Scoring activities |
| Notifications | `app/modules/notifications` | M4 | Store, dedupe, deliver (every 15 min + start-up catch-up), bell, list page | Deciding *when* reminders are due (tracker does) |
| ĐRL evaluation & scores | `app/modules/drl/{evaluation,tagger,rules_engine,explicit,scores,gain}` | M5 | Tagger (LLM), rule engine, versioned evaluations, score ledger, summary, useful gain, dashboard | Ranking |
| Catalog | `app/modules/catalog` | M6 | Activities, sessions, sources, duplicate detection, merge policy, revisions, field sources, search, activity page shell | Asking users (verification does) |
| Recommendation | `app/modules/recommendation` | M7 | Eligibility, ranking, explanations, hide / not interested, home page | Conflict computation |
| Google Calendar | `app/modules/calendar` | M7 | OAuth connect/disconnect, free/busy import, busy intervals, add-to-calendar link + `.ics` | Conflict computation |
| Profile, schedule & tracker | `app/modules/profile`, `app/modules/tracker` | M8 | Profile, terms, manual busy slots, busy-interval merge, conflict detection, onboarding, participation lifecycle, reminder scheduling, change-notification handlers | Score math, delivery of notifications |

---

## 4. Main data flows

### 4.1 Announcement pipeline with user verification

```mermaid
sequenceDiagram
  participant U as Student (submitter)
  participant I as ingestion
  participant X as extraction
  participant C as catalog
  participant V as verification
  participant E as events
  participant D as drl.evaluation
  U->>I: POST text or URL
  I->>I: (URL) SSRF-safe fetch; save RawAnnouncement + hash [commit]
  I-->>U: status page (HTMX polls every 2 s)
  I->>X: extract(raw) [background task]
  X->>X: Gemini structured output → normalize → validate → uncertain_fields
  loop each NormalizedActivity
    I->>C: upsert_from_extraction(...)
    C->>C: embeddings + duplicate decision (same / possible / different)
    C-->>I: UpsertOutcome (published | pending_confirmation | merged + conflicts)
    I->>V: create tasks if confirmation needed (submitter only)
  end
  U->>V: opens confirmation screen, confirms / corrects / same-or-different
  V->>C: publish_activity / merge_into / apply_user_changes / reject_activity
  C->>E: ActivityPublished / ActivityChanged (after commit)
  E->>D: evaluate_activity (ĐRL)
```

### 4.2 Recommendations (no LLM on personal data)

`recommendation.get_recommendations` loads candidates (catalog), current evaluations and score summary (M5), profile and busy intervals (M8, which merges manual slots + Google busy intervals from M7's calendar + other planned activities), then runs the pure functions `check_eligibility`, `detect_conflict`, `compute_useful_gain` and `rank_score`.

### 4.3 Google Calendar

Connect: `/calendar/connect` → Google consent (read-only free/busy) → callback on `http://localhost:8000/calendar/oauth/callback` → refresh token encrypted (Fernet) → free/busy for now → +60 days → `calendar_busy_intervals` replaced. Re-sync on demand, and at app start-up when older than 24 h. Disconnect revokes the token and deletes all calendar rows. **Automatic sync (Plan 6, opt-in):** a second consent (`calendar.app.created`) creates the "CampusQuest" calendar; tracker handlers and student actions only write the *desired* state into `calendar_event_links` (`pending_upsert` / `pending_delete` / `synced` / `user_deleted`), and the `calendar_event_push` job (every 5 min, backoff up to 6 h, `push_failed` after 8 tries) is the only code that calls Google. Only `tracker/integrations.py` calls `calendar_service`; calendar imports nothing. **Add to calendar** needs no OAuth: a pre-filled `calendar.google.com` link and an `.ics` file.

### 4.4 Changes, reports and notifications

- Catalog writes a revision → `ActivityChanged(significant)` → tracker handler notifies users with `planned`/`registered` participations (via notifications service); evaluation re-runs if ĐRL-relevant.
- Reports: two distinct users report the same field → verification creates a `report_resolution` task for the submitter + `report_received` notification; accepting applies the value through catalog (revision, source `user`) → normal change flow.
- Reminders: tracker schedules future notifications (`due_at`); the notifications job delivers them every 15 minutes while the app runs and catches up once on start-up.

### 4.5 Participation and scores

After every participation transition, `tracker.transition` calls `drl.sync_participation_scores(snapshot)` in the same transaction; M5 makes the score ledger match the participation's current status (planned estimates, attended estimates, official result). A direct call, not an event, because score consistency matters (ADR-15).

---

## 5. Inter-module communication rules

1. **Service calls.** Public functions live in `app/modules/<module>/service.py` and are listed in doc 03 (the `drl` package has two entry files: `regulation.py` for M4 and `service.py` for M5). Other modules import only those and `app/contracts`.
2. **Events for side effects.** `publish(db, event)` queues on the session; dispatched **after commit**; handlers open their own session, are idempotent, log errors and never raise to the publisher.
3. **Direct calls for invariants** (participation + score entries; merge + revision; report acceptance + revision).
4. **No cross-module SQL.** A module queries only its tables (doc 02 §2). Exception: M6 may read the view `activity_drl_filter` (owned by M5).
5. **Stubs first.** By Day 3 every service function exists and returns contract-valid fixture data (`app/core/stubs.py: load_fixture`).
6. **Layers.** Calls go only downward through the layers of `handoff/Module_IO_Rules.md` §2; anything that must reach a higher layer is an event (e.g. `UserContextChanged` clears the recommendation cache) (ADR-14).

---

## 6. Technology choices

| Concern | Choice | Reason |
|---|---|---|
| Language | Python 3.12 | Team requirement |
| Web | FastAPI (sync routes) + `uvicorn` + Jinja2 + `python-multipart` (forms) + HTMX (vendored) + Pico.css | No JS build; Python developers own their pages |
| ORM / migrations | SQLAlchemy 2.0 + Alembic | Standard, typed |
| Database | PostgreSQL 16 + pgvector (`pgvector/pgvector:pg16` image); driver `psycopg` 3 (`postgresql+psycopg://`) and the `pgvector` Python package | Relational + JSONB + vectors in one store |
| Validation | Pydantic v2, pydantic-settings, `pyyaml` (files in `data/`) | One schema for LLM output, forms and tests |
| LLM | `google-genai`; `GEMINI_MODEL`, `GEMINI_EMBED_MODEL` (768 dims) | Required by the brief |
| Google Calendar | `google-auth-oauthlib`, `google-api-python-client`, `icalendar`, `cryptography` (Fernet) | Official libraries; free/busy only |
| Fetching | `httpx`, `trafilatura`, `beautifulsoup4`, `urllib.robotparser` | Main-content extraction |
| Matching / dates | `rapidfuzz`, `python-dateutil`, `zoneinfo` + `tzdata` | Fuzzy matching, time zones (also on Windows) |
| Jobs | APScheduler in the app process; FastAPI `BackgroundTasks` for the pipeline | No extra infrastructure |
| Security | `argon2-cffi`, `itsdangerous` signed cookies, CSRF tokens | Proportionate to localhost |
| Testing | `pytest`, `pytest-cov`, `TestClient`, `respx`, fake LLM, fake Google client | Deterministic, no quota |
| Tooling | `uv` (only M1 edits `pyproject.toml` and `uv.lock`), `ruff` (lint + format; Markdown is never formatted), pre-commit, `gitleaks` (secret scan), GitHub Actions | Consistent output from 9 AI assistants |
| Runtime | Docker Compose on localhost | Decision D-05 |

Rejected: Streamlit (weak auth/routing/jobs), React SPA (second language + build), Celery/Redis (unneeded), LangChain (unneeded abstraction), public hosting (out of scope in v1.2).

---

## 7. Repository layout

```
Agentic-Virtual-Assistant/
├── pyproject.toml, uv.lock, Makefile, Dockerfile, docker-compose.yml
├── .env.example                # every variable, no secrets
├── AGENTS.md                   # AI coding rules, single source; CLAUDE.md imports it
├── CHANGELOG.md, .gitattributes, .github/ (CI, CODEOWNERS, PR and issue templates)
├── alembic/                    # migrations (single head; M1 merges)
├── app/
│   ├── main.py  config.py  db.py  jobs.py
│   ├── contracts/              # enums, common, extraction, activity, verification, drl,
│   │                           #   profile, calendar, recommendation, tracker, notifications, events
│   ├── core/                   # auth, security, deps, events, errors, timeutil, crypto, urls, stubs, logging, middleware
│   ├── llm/                    # gateway, schema, embeddings, cache, fake, prompts, logging
│   ├── models/                 # SQLAlchemy ORM, one file per owning module
│   ├── modules/
│   │   ├── ingestion/          # service, pipeline, fetcher, ssrf, content, poster(P1), web
│   │   ├── verification/       # service, tasks, feedback, forms, jobs, handlers, web
│   │   ├── extraction/         # service, prompt, normalize, dates, validate, confidence, vocab
│   │   ├── catalog/            # service, dedup, merge, fields, search, summary, events, web
│   │   ├── drl/                # M4: regulation, regulation_loader | M5: service, evaluation, tagger,
│   │   │                       #   rules_engine, explicit, scores, gain, handlers, jobs | web (both)
│   │   ├── notifications/      # service, delivery, web
│   │   ├── recommendation/     # service, eligibility, ranking, explain, config, handlers, web
│   │   ├── calendar/           # service, google_client, oauth, links, ics, jobs, web
│   │   ├── profile/            # service, schedule, conflicts, onboarding, timetable(P1), web
│   │   ├── tracker/            # service, state_machine, reminders, handlers, evidence, web
│   │   └── quality/            # guardrails, metrics, golden
│   └── web/templates/, web/static/
├── prompts/<purpose>/vN.md     # extraction, drl_tagger, regulation_draft; P1: poster, timetable, change_summary
├── data/
│   ├── vocab/                  # activity_tags, campuses, faculties, report_fields
│   ├── regulation/             # TEST_fixture.yaml, hcmus_drl_<ver>.yaml
│   ├── config/                 # dedup, ranking, reminders, verification, ingestion
│   ├── golden/                 # items/*.json, dup_pairs.json, labelling_guide.md
│   └── demo/                   # demo inputs (public announcements only)
├── scripts/                    # load_regulation, draft_regulation, run_eval, seed_demo,
│                               #   warm_replay_cache, delete_user, backup/restore helpers
├── tests/ unit/ integration/ e2e/ contract/ fixtures/
├── reports/eval/
└── docs/                       # spec, architecture, contracts, database, modules, planning, handoff, notes
```

---

## 8. Cross-cutting concerns

| Concern | Design |
|---|---|
| Authentication | Email + password (Argon2). Signed `HttpOnly`, `SameSite=Lax` cookie (7 days). `Secure` flag off on plain-http localhost (`COOKIE_SECURE=false`). Always open the app as `http://localhost:8000` (not `127.0.0.1`) so cookies and the OAuth redirect use the same host. |
| Authorization | One role (student). `require_user` dependency. Every function on user-owned rows takes `user_id` and filters by it; wrong owner → `NotFoundError` (404). Pending activities visible only to their submitter. |
| CSRF | Token in session; hidden field in forms and `hx-headers` for HTMX; checked on POST. OAuth uses `state` + PKCE. |
| Time | `timestamptz` UTC; `app/core/timeutil.py` (`now()`, `to_local()`, `LOCAL_TZ = Asia/Ho_Chi_Minh`); tests inject a clock. |
| Errors | `AppError(code, message_vi, status, details)` subclasses; HTML error fragment or page; `X-Request-ID` on every response. |
| Logging | Plain logging to stdout. Never log passwords, cookies, OAuth tokens, API keys, prompts or busy intervals. |
| LLM observability | One `llm_call_logs` row per call (purpose, model, prompt version, hash, tokens, latency, status). Page `/dev/llm-logs` (flag `SHOW_LLM_LOG_PAGE`) shows it without content. |
| Configuration | `Settings` from `.env` (`app/config.py`; unknown variables are ignored): `APP_ENV`, `DATABASE_URL` (driver prefix `postgresql+psycopg://`), `DB_PORT` (read by Docker Compose only), `SECRET_KEY`, `GEMINI_*`, `LLM_MODE`, `GOOGLE_OAUTH_CLIENT_ID/SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, `CALENDAR_TOKEN_KEY`, `GOOGLE_CALENDAR_MODE`, `PUBLIC_BASE_URL`, `ALLOW_TEST_REGULATION`, feature flags. |
| Feature flags (P1, default off) | `FEATURE_POSTER`, `FEATURE_TIMETABLE_PARSE`, `FEATURE_EVIDENCE_UPLOAD`, `FEATURE_LLM_CHANGE_SUMMARY`, `FEATURE_REGULATION_PASSAGES`, `FEATURE_INTEREST_EMBEDDING`. `FEATURE_GOOGLE_CALENDAR` is on (P0) but hides the connect button if OAuth is not configured. |
| Background work | Pipeline via `BackgroundTasks`. APScheduler jobs: deliver notifications (every 15 min + at start-up), expire verification tasks (hourly + start-up), sync stale calendars (start-up), evaluation sweep (hourly). |
| Language | Vietnamese UI; English code and docs. |

---

## 9. Security and privacy

| Threat | Control | Owner |
|---|---|---|
| SSRF via URL submission | http(s) only, ports 80/443, DNS + private-range check on every hop, 3 redirects, 10 s, 2 MB | M9 |
| Prompt injection | Delimited content, no tools in calls, schema output, excerpt verification, injection test set | M2 + M3 |
| XSS | Autoescape; never `|safe` on user/announcement text; `rel="noopener noreferrer nofollow"` | All page owners |
| IDOR | Owner filter in every service; authz test suite | M1 + each owner |
| Personal data to LLM | Prompt builders accept public DTOs only; gateway payload inspection test | M1, M2, M5, M6, M3 |
| OAuth token theft | Fernet-encrypted refresh token (key in `.env`); access tokens kept in memory only; never logged | M7 |
| Calendar over-collection | Free/busy only; no titles stored; delete on disconnect | M7 |
| Secrets in Git | `.env` ignored; secret scan in pre-commit + CI | M1 |
| Brute-force login | 5 failures / 15 min per email | M1 |
| Spam / wrong data without moderators | Field source labels, user confirmation, reports with threshold 2, revisions | M6 + M9 |

| Data class | Examples | May go to LLM? |
|---|---|---|
| Public | Announcement text, activity fields, regulation text | Yes |
| Personal | Email, profile, busy slots, **calendar busy intervals and tokens**, scores, participations, feedback, notifications, evidence | **No** |
| User-volunteered (P1) | Pasted timetable text | Only that text, with a warning; not stored |
| Secret | Passwords, API keys, OAuth client secret, `SECRET_KEY`, `CALENDAR_TOKEN_KEY` | Never logged or sent |

---

## 10. Runtime view

```mermaid
flowchart LR
  DEV[Each member's laptop:<br/>docker compose db + uvicorn --reload] -->|PR| GH[GitHub: CI lint + tests]
  GH -->|merge to main| MAIN[main branch]
  MAIN -->|git pull + make up| DEMO[Demo laptop: docker compose app + db]
  MAIN -->|git pull + restore dump| BACKUP[Backup laptop]
```

One uvicorn worker runs the app and the scheduler. Details: `planning/04_Local_Runtime_and_Demonstration.md`.

---

## 11. Architecture decision log

| ADR | Decision | Status |
|---|---|---|
| ADR-01 | Modular monolith with service-function boundaries | Accepted |
| ADR-02 | Server-rendered Jinja2 + HTMX; **no JSON API in P0** (pages and partials only; tests call services and routes) | Accepted (v1.2) |
| ADR-03 | PostgreSQL + pgvector as the only datastore | Accepted |
| ADR-04 | Single LLM gateway with fake/replay modes | Accepted |
| ADR-05 | ĐRL estimation = LLM feature tagging + deterministic rules; LLM never outputs points | Accepted |
| ADR-06 | Events after commit for side effects; direct calls for invariants | Accepted |
| ADR-07 | One initial migration with all P0 tables on Day 3 (P1 tables included, unused) | Accepted |
| ADR-08 | LLM dates use `XXXX` for an unknown year; Python infers the year and marks the field uncertain | Accepted |
| ADR-09 | ĐRL feature vocabulary (regulation) separate from interest tags (extraction) | Accepted |
| ADR-10 | **Verification tasks** owned by M9; catalog never asks users itself — it returns outcomes and exposes apply/publish/merge functions | Accepted (v1.2) |
| ADR-11 | `report_count` (spec §6.5.4) is computed from `activity_feedback`, not stored on `activities`, to keep one owner per table | Accepted (v1.2) |
| ADR-12 | Google Calendar behind `google_client.py` with `GOOGLE_CALENDAR_MODE=real|fake`; Google busy intervals that match the checked activity's own sessions (±5 min) are ignored to avoid self-conflict | Accepted (v1.2) |
| ADR-13 | Localhost runtime: one process, app bound to 127.0.0.1, `pg_dump` backups, backup laptop | Accepted (v1.2) |
| ADR-14 | Layered module dependencies: calls go downward only; upward via events (`UserContextChanged` replaces `CalendarSynced` and direct cache invalidation) | Accepted (v1.3) |
| ADR-15 | One score-sync call `drl.sync_participation_scores(snapshot)` after every participation transition, instead of per-transition hooks | Accepted (v1.3) |
| ADR-16 | The notifications service builds `dedupe_key` from type + payload ids; callers never format keys | Accepted (v1.3) |
| ADR-17 | Docker runs PostgreSQL + pgvector for development; the web app runs on the host with `uvicorn --reload`. The full app runs in Docker only on the demo laptop | Accepted (v1.3) |
