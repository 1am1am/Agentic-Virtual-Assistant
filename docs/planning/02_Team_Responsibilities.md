# Planning 02 — Team Responsibilities, Collaboration and Version Control

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (localhost web app for HCMUS ĐRL activities) |
| Owner | M1 (Tech Lead) |
| Version | v1.3 (2026-11-14) |
| Related | `01_Three_Week_Execution_Plan.md`, `modules/*.md`, `../../AGENTS.md` |

> **Summary.** Nine members (M1–M9), each owning one module; **all nine write code with AI coding assistants** under one set of rules (spec DEV-01…DEV-09). One GitHub repository, trunk-based development with short branches, CODEOWNERS reviews, contracts changed only through doc 03 §10.

---

## 1. Name mapping (fill in on D1)

Also replace the roles in `.github/CODEOWNERS` with each member's GitHub handle on D1.

| ID | Name | Role | Module | Backup for |
|---|---|---|---|---|
| M1 | | Tech Lead, integrator | Platform, local runtime, LLM gateway | M9 |
| M2 | | AI extraction, Report Editor | Extraction & validation | M3 |
| M3 | | QA Lead | Quality, safety, tests | M2 |
| M4 | | Regulation owner, Demo Lead | Regulation & notifications | M5 |
| M5 | | ĐRL engine | Evaluation & scores | M4 |
| M6 | | Catalog | Catalog, dedup, revisions | M9 |
| M7 | | Personalization | Recommendation & Google Calendar | M8 |
| M8 | | Schedule & tracker | Profile, schedule, conflicts, tracker | M7 |
| M9 | | Ingestion & verification | Ingestion, user verification, reports | M6 |

Assignment advice: **M1** — most comfortable with Python web backends and Git; **M2/M3** — enjoy prompt work and measuring; **M4** — the most careful reader of Vietnamese regulation text, and organized enough to run the demo; **M7** — comfortable with OAuth/HTTP APIs and algorithms; **M8** — likes algorithms and state machines; **M9** — comfortable with HTTP, security and form-heavy UI.

The backup reads the partner's module doc and reviews their PRs so work continues if someone is sick.

## 2. Cross-cutting roles

| Role | Member | Responsibilities |
|---|---|---|
| Tech Lead / Integrator | M1 | Architecture decisions, contracts custodian, migrations, `main` green, demo-laptop runtime |
| QA Lead | M3 | Test strategy, CI suites, eval reports, bug triage, go/no-go input |
| Regulation Owner | M4 | Only person who activates regulation versions (with M5 sign-off) |
| Demo Lead | M4 | Demo script, demo data and accounts, rehearsals, backup video |
| Google Cloud owner | M7 | OAuth project, test users, credentials in the password manager |
| Report Editor | M2 | Assembles the course report from module chapters |
| AI-assistant practice lead | M3 | Collects useful prompts/pitfalls from PRs into `docs/notes/ai_assistant_tips.md` |
| Stand-up facilitator | Rotates M1→M9 | Timebox; notes in `docs/notes/standups.md` |

## 3. RACI

R = responsible, A = accountable, C = consulted, I = informed.

| Activity | M1 | M2 | M3 | M4 | M5 | M6 | M7 | M8 | M9 |
|---|---|---|---|---|---|---|---|---|---|
| Contracts v1.3 | A/R | C | C | C | C | C | C | C | C |
| DB schema & migrations | A/R | C | I | C | C | C | C | C | C |
| Extraction quality & uncertainty | I | A/R | C | I | I | I | I | I | C |
| Golden dataset | I | C | A/R | C | C | C | C | C | C |
| Official regulation encoding | I | I | I | A/R | R (review) | I | I | I | I |
| Duplicate thresholds | I | I | C | I | I | A/R | I | I | C |
| Confirmation & report UX | C | C | C | I | I | C | I | I | A/R |
| Ranking weights | I | I | C | I | C | I | A/R | C | I |
| Google Calendar & OAuth | C | I | C | I | I | I | A/R | C | I |
| Privacy (no personal/calendar data to LLM) | A | R | R | R | R | R | R | R | R |
| Local runtime & backups | A/R | I | C | C | I | I | I | I | I |
| Demo | C | C | C | A/R | C | C | C | C | C |
| Course report | C | A/R | R | R | R | R | R | R | R |

## 4. Version control

| Topic | Rule |
|---|---|
| Hosting | One GitHub repository: `1am1am/Agentic-Virtual-Assistant`. `main` is protected: changes only through pull requests with ≥ 1 approval; force pushes and deletion blocked |
| Branching | Short branches `m<N>/<topic>` (e.g. `m9/confirm-screen`), ≤ 2 days old |
| Commits | Small. [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): Tx.y summary`, e.g. `feat(catalog): T6.3 add date compatibility score`. Types: `feat`, `fix`, `test`, `docs`, `refactor`, `chore`. Scope: the module package (`core`, `llm`, `contracts`, `extraction`, `quality`, `regulation`, `notifications`, `drl`, `catalog`, `calendar`, `recommendation`, `profile`, `tracker`, `ingestion`, `verification`, `web`) or `docs` / `repo` |
| PR size | ≤ 400 changed lines excluding fixtures |
| PR template | What/why, task ID, screenshots for UI, tests run, "Contracts changed? Y/N", "Prompt changed? Y/N (+ eval report)", "Personal or calendar data sent to LLM? must be N", "AI assistant used and for what" (DEV-09) |
| Reviews | ≥ 1 approval; CODEOWNERS: `app/contracts/` → M1 + affected owners; `alembic/` → M1; `app/llm/` → M1; `app/modules/calendar/` → M7 + M1; `prompts/extraction/` → M2 + M3; `data/regulation/` → M4 + M5 |
| Review SLA | 4 working hours; contracts PR on D3 within 2 hours |
| Merge | Squash after CI green; author merges |
| CI gates | ruff, pytest (unit + integration with Postgres), coverage, secret scan |
| Migrations | Only M1 merges migration PRs |
| Secrets | Never in Git; `.env.example` has names only; Gemini key, Google OAuth client secret and `CALENDAR_TOKEN_KEY` shared via a password manager |
| Tags | `ms2`, `mvp`, `v1.0` |
| Labels | `P0-blocker`, `bug`, `contract-change`, `regulation`, `oauth`, `task`, plus `module:<name>` for each module |
| Issue templates | `.github/ISSUE_TEMPLATE/`: Task, Contract change |

## 5. Code review checklist (in the PR template)

- [ ] Follows the module doc and doc 03 signatures; imports from other modules only via `service.py` / `contracts`.
- [ ] No Gemini SDK use outside `app/llm`; no Google API use outside `app/modules/calendar/google_client.py`.
- [ ] Prompt builders take only public data; no profile, schedule, calendar, score, email in prompts or logs.
- [ ] Every user-owned query filters by `user_id`; pending activities only for their submitter.
- [ ] User-sourced values are not overwritten by AI output.
- [ ] Times timezone-aware; UTC stored.
- [ ] Unknown values are `None`.
- [ ] Pure logic has unit tests; edge cases from the module doc covered.
- [ ] Templates autoescaped; labels per Frontend doc §5; no other users' identities shown.
- [ ] The author can explain every line (DEV-04); AI-suggested library calls checked against docs (DEV-07).
- [ ] No secrets, debug prints or commented-out blocks.

## 6. Communication

| Channel | Use |
|---|---|
| Team chat (threads per module) | Daily coordination |
| GitHub Issues + Project board (Backlog, Ready, In progress, Review, Done, Blocked) | Tasks T1.1…T9.9; labels `P0-blocker`, `bug`, `contract-change`, `regulation`, `oauth` |
| `docs/notes/` | Stand-ups, decisions, sources feasibility, demo script, AI-assistant tips |
| Milestone reviews | In person around the demo laptop |

Escalation: blocked > 4 working hours → tag M1; contract disagreement → M1 decides in stand-up; scope disagreement → team vote, Tech Lead breaks ties.

## 7. Working with AI coding assistants (summary of DEV-01…DEV-09)

1. Give the assistant: the ground rules (`AGENTS.md`), `docs/handoff/Module_IO_Rules.md`, your module doc, doc 03 and your tables from doc 02 (per-module list in `docs/Module_Workflow_Guide.md` §9).
2. It edits only the files listed in your module doc §12.
3. It never changes `app/contracts/`, migrations or other modules; you open a change request instead.
4. You review and run every generated line; you are accountable for what you merge and must be able to explain it.
5. Never paste the Gemini key, the Google OAuth secret, `.env`, real student data or real calendar data into an AI tool.
6. Verify unfamiliar APIs (google-genai, Google Calendar, SQLAlchemy 2, Pydantic v2, HTMX) against official docs with a small smoke test.
7. Write in the PR which assistant you used and for what (DEV-09).
