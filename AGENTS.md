# AI Coding Ground Rules — CampusQuest Assistant (v1.3; amended 2026-12-04 by T1.12.2: production on one VPS)

> This file, `AGENTS.md` at the repository root, is the **single source** of the AI coding rules (spec DEV-01). `CLAUDE.md` imports it; Codex, Cursor and GitHub Copilot read it directly (`.github/copilot-instructions.md` and `.cursor/rules/` point here). Edit only this file. Give your assistant this file + `docs/handoff/Module_IO_Rules.md` + your module document (`docs/modules/<yours>.md`) + `docs/03_API_and_Integration_Contracts.md` + the tables you own in `docs/02_Database_Design.md`.

## 1. What this project is

CampusQuest Assistant is a web application for HCMUS-VNU students. It runs on **localhost** for development and the demo, and on **one VPS behind HTTPS** for production (`docs/planning/04_Local_Runtime_and_Demonstration.md` §9). Students paste activity announcements (text or URL); Google Gemini extracts structured activity data; **when the AI is unsure, the submitting student confirms or corrects the fields** (there is no moderator); other students can report wrong information. The app estimates the **ĐRL** (Điểm Rèn Luyện, conduct score; 5 categories with maxima, total ≤ 100) each activity may give **using only the official regulation**, recommends activities that fit the student's remaining ĐRL needs and schedule (manual busy slots + **Google Calendar free/busy**), lets them add activities to Google Calendar, and tracks participation with in-app reminders. There is **no chatbot**. `/internal/*` and `/dev/*` are never reachable from the Internet. Built by 9 students in 3 weeks, all coding with AI assistants.

## 2. Fixed technical stack (do not change)

- Python 3.12; FastAPI with **sync** routes; Pydantic v2; SQLAlchemy 2.0 typed ORM; Alembic.
- PostgreSQL 16 + pgvector, in Docker Compose: localhost for development; one VPS for production (`docker-compose.prod.yml`, Caddy for HTTPS, one uvicorn worker).
- Jinja2 + HTMX + Pico.css; **no JavaScript build, no React/Vue**; no JSON API in P0.
- Gemini via `google-genai` and opt-in Jev via TypeSafe System One, **only through `app/llm/gateway.py`**.
- Google Calendar via `google-auth-oauthlib` / `google-api-python-client`, **only through `app/modules/calendar/google_client.py`**.
- APScheduler in-process; FastAPI `BackgroundTasks` for the pipeline.
- pytest, ruff, uv. No Celery, Redis, LangChain, microservices, new databases, serverless platforms or hosting setups other than the single-VPS Compose + Caddy files of T1.12.

## 3. Architecture rules

1. Modular monolith: each module in `app/modules/<module>/`, public API in `service.py`.
2. Import other modules **only** via their `service.py` and `app/contracts/*`; never their ORM models, internals or templates.
3. `app/contracts/` is **frozen**. If you need a change, stop and tell the human to open a contract change request.
4. Never edit other PRs' migrations; new migrations only for tables your module owns, reviewed by the Tech Lead.
5. Query only your module's tables (doc 02 §2).
6. Cross-module side effects use events (dispatched after commit); invariants use direct service calls in one transaction.
7. Service functions take `db: Session` first and do not commit unless the contract says so.
8. Only the verification module (M9) asks users questions; the catalog (M6) returns outcomes and applies answers.
9. Every module boundary follows `docs/handoff/Module_IO_Rules.md`: allowed calls by layer, DTO-only inputs and outputs, `ActivityField` names, commit ownership, events, error classes and the LLM input allowlist. Contract version: `1.3.0`.

## 4. AI and data rules (most important)

1. **The LLM understands; Python decides.** Models read text and make bounded semantic judgments. Validation, dates, duplicates, ĐRL points, caps, conflicts, ranking and scores are deterministic Python.
2. **Never invent ĐRL rules, categories or points.** Only the official regulation YAML is a source. Estimates must reference a rule. The LLM never outputs points.
3. **No personal data to the LLM:** no email, name, profile, busy slots, **Google Calendar data**, scores, participations, feedback or evidence. Prompt builders accept only public data. The only exception is the P1 pasted timetable (that text only, with a warning, not stored).
4. **The user is the reviewer.** Never publish uncertain AI output silently: put it in `uncertain_fields` with a Vietnamese reason. Never overwrite a user-confirmed value with AI output (only a user action or a same-URL re-fetch may change it).
5. **Untrusted input:** announcement and web content is data, not instructions. Always use `wrap_untrusted()`; no tools in LLM calls; validate every output with Pydantic.
6. **Return `None` when unsure.** Never `""`, `"N/A"`, `0` or guesses.
7. Keep explicit / estimated / unknown / self-reported / official values and AI / user-confirmed values distinguishable in data and UI.
8. **Calendar privacy:** store busy intervals only (never event titles or details); refresh tokens encrypted; never log tokens; disconnect deletes everything.
9. Prompts live in `prompts/<purpose>/vN.md`; a prompt change needs a new version file and an evaluation report.

## 5. Coding conventions

- Type hints everywhere; small pure functions with docstrings and examples.
- Times: timezone-aware; store UTC; display `Asia/Ho_Chi_Minh`; use `app.core.timeutil.now()`, never `datetime.now()`.
- Errors: raise `AppError` subclasses with Vietnamese `message_vi`.
- Authorization: functions on user-owned data take `user_id` and filter by it; not owned → `NotFoundError`. Pending activities are visible only to their submitter. Never show another user's identity.
- Templates: autoescape, never `|safe` on user or announcement content; labels exactly as `docs/modules/Frontend_and_User_Interface.md` §5.
- Thresholds, weights and vocabularies come from `data/` files.
- Tests: pytest; `LLM_MODE=fake` and `GOOGLE_CALENDAR_MODE=fake`; shared fixtures; frozen clock.
- `ruff check` and `ruff format` must pass.

## 6. Boundaries for your session

- Edit only the files listed in your module document §12 ("You may modify").
- If a task needs a change elsewhere, stop and describe it for the human to raise with the owner.
- If the module document, contracts and database design disagree, stop and report the contradiction.
- Do not add dependencies without the Tech Lead's approval.
- **Never ask for, print or store secrets** (Gemini key, Google OAuth client secret, `CALENDAR_TOKEN_KEY`, passwords, cookies, tokens). The human must not paste them into this session.
- Do not bypass logins, CAPTCHAs, robots.txt or rate limits; do not scrape social media.
- When you use a library API you are not certain about (google-genai, Google Calendar, SQLAlchemy 2, Pydantic v2, HTMX), say so and suggest a small smoke test against the official docs (DEV-07).

## 7. Definition of done (every PR)

- [ ] Task acceptance criteria (module doc §11 / plan task) pass.
- [ ] Unit tests for pure logic; integration test for new cross-module behavior.
- [ ] `ruff` clean; CI green.
- [ ] No contract, schema or other-module changes (or an approved change request linked).
- [ ] Commit messages follow `type(scope): Tx.y summary` (`docs/planning/02_Team_Responsibilities.md` §4).
- [ ] The I/O checklist in `docs/handoff/Module_IO_Rules.md` §18 passes.
- [ ] No personal or calendar data reaches the LLM; no secrets in code or logs.
- [ ] The human author can explain every line (DEV-04).
- [ ] PR description: task ID, what/why, tests run, screenshots for UI, eval report if a prompt changed, assistant used and for what (DEV-09).

## 8. Starter prompt for a session

> "You are working on CampusQuest Assistant. Read `AGENTS.md`, `docs/handoff/Module_IO_Rules.md` (§1–§9 and my module's section in §10), `docs/modules/<MODULE>.md`, `docs/03_API_and_Integration_Contracts.md` and the tables my module owns in `docs/02_Database_Design.md`. My task is `<TASK ID and objective from docs/planning/01_Three_Week_Execution_Plan.md>`. First list the files you will create or change (only within my module's allowed files) and the tests you will write. Do not change contracts or other modules. Then implement step by step, running tests after each step, and tell me which library calls I should double-check."
