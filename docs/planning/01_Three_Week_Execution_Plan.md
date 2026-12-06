# Planning 01 — Three-Week Execution Plan

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (web app for HCMUS ĐRL activities; localhost for development and the demo, one VPS for production) |
| Team | 9 members, **M1–M9** (names mapped in `02_Team_Responsibilities.md`); **all members code with AI assistants** |
| Calendar | 15 working days: **D1–D5 Week 1, D6–D10 Week 2, D11–D15 Week 3**. D1 = kickoff |
| Owner | M1 maintains this plan; changes agreed in stand-up |
| Version | v1.3.1 (2026-12-04): v1.3 (2026-11-14) plus T1.12 (production on one VPS) |

> **Summary.** Week 1 builds the shared foundation and a *walking skeleton* on the demo laptop by D5 (paste text → Gemini extraction → user confirms if unsure → activity → ĐRL evaluation → track). Week 2 completes all P0 features, including Google Calendar and user reports (MVP checkpoint **D7**), then hardens them while P1 starts behind flags. Week 3 finishes P1, freezes features on **D13**, and uses D14–D15 for fixes, rehearsals on the demo and backup laptops, and the demo.

---

## 1. Members and modules

| Member | Role | Module doc | Product AI features in the module | P0 load |
|---|---|---|---|---|
| **M1** | Tech Lead, integration | `modules/M01_Platform_and_LLM_Gateway.md` | LLM gateway, embeddings | High (W1) |
| **M2** | AI extraction, Report Editor | `modules/M02_AI_Extraction.md` | Detection + extraction | High |
| **M3** | QA Lead | `modules/M03_AI_Quality_and_Safety.md` | Golden dataset, guardrails | High |
| **M4** | Regulation owner, Demo Lead | `modules/M04_Regulation_and_Notifications.md` | Regulation drafting aid | Medium |
| **M5** | ĐRL engine & scores | `modules/M05_DRL_Evaluation_and_Scores.md` | ĐRL feature tagger | High |
| **M6** | Catalog & duplicates | `modules/M06_Activity_Catalog_and_Dedup.md` | Semantic dedup (embeddings) | High |
| **M7** | Recommendation & Google Calendar | `modules/M07_Recommendation_and_Google_Calendar.md` | — (P1 interest embeddings) | High |
| **M8** | Profile, schedule, tracker | `modules/M08_Profile_Schedule_and_Tracker.md` | — (P1 timetable parsing) | High |
| **M9** | Ingestion & user verification | `modules/M09_Ingestion_and_User_Verification.md` | — (P1 poster reading) | High |

Product AI features belong to modules, not to people: every member uses AI coding assistants under `AGENTS.md`, whether or not their module calls Gemini. All members: **5 real announcements** to M3 by D3, review ≥ 1 PR per day, attend stand-up.

### 1.1 Calendar

D1 is assumed to be **Monday 16/11/2026**. Confirm the kickoff date on D1 and shift every row if it differs (status in `docs/notes/decisions.md`).

| Week 1 | Date | Week 2 | Date | Week 3 | Date |
|---|---|---|---|---|---|
| D1 | Mon 16/11 | D6 | Mon 23/11 | D11 | Mon 30/11 |
| D2 | Tue 17/11 | D7 (MVP) | Tue 24/11 | D12 | Tue 01/12 |
| D3 (freeze) | Wed 18/11 | D8 | Wed 25/11 | D13 (feature freeze) | Wed 02/12 |
| D4 | Thu 19/11 | D9 | Thu 26/11 | D14 (rehearsal) | Thu 03/12 |
| D5 (skeleton) | Fri 20/11 | D10 | Fri 27/11 | D15 (demo) | Fri 04/12 |

---

## 2. Milestones

| ID | Day | Milestone | Exit criteria |
|---|---|---|---|
| **MS0** | D1 | Kickoff | Roles confirmed; repo created; everyone ran `make up` or logged a setup issue; Gemini model ID confirmed (D-01); rubric question sent (D-02, D-16); Google Cloud project started (M7) |
| **MS1** | D3 | Contracts frozen | Contracts v1.3 merged with all owners' approval; initial migration merged; every `service.py` stub returns contract-valid data; TEST regulation loads; official regulation received (D-08); ≥ 20 golden announcements; Google OAuth client works in a smoke script |
| **MS2** | D5 | Walking skeleton (demo laptop) | Register → paste text → real Gemini extraction → (if uncertain) confirmation screen → published activity → evaluation (TEST or official) → ĐRL panel → Track. ≥ 40 golden items labelled; first eval report |
| **MS3** | D7 | **MVP checkpoint** | Spec §6.8.1 steps 1–8 run on the demo laptop (thresholds may still be below target); official regulation active; Google Calendar connect works with a test account; CI green with integration + authz + privacy suites |
| **MS4** | D10 | P0 hardened, P1 in progress | All P0 acceptance (spec §6.8.3) passes; AI thresholds (§6.8.2) met or a documented gap with a fix plan; P1 merged behind flags |
| **MS5** | D13 | **Feature freeze** | No new features; demo data seeded; replay cache warmed; DB dump on both laptops; report draft complete |
| **MS6** | D14 | Dress rehearsal | Two timed rehearsals (demo laptop + one on the backup laptop); blockers fixed; Google tokens reconnected |
| **MS7** | D15 | Final demo | Demo delivered; repo tagged `v1.0`; final eval report and docs updated |

---

## 3. Week overview

| | Week 1 (D1–D5) foundation & skeleton | Week 2 (D6–D10) complete P0, start P1 | Week 3 (D11–D15) P1, freeze, demo |
|---|---|---|---|
| M1 | Repo, CI, Docker, contracts, migration, auth, gateway, events, base UI | Integration lead, performance and security checks, backup/restore | Release, demo-laptop setup with M4 |
| M2 | Prompt v1, normalization, validation, uncertainty | Prompt iterations to thresholds, hard cases | Fixes, report editing |
| M3 | Golden data + labels, harness, guardrails, fixtures | Integration/authz/privacy/E2E suites, dedup & ĐRL eval | Bug bash, final eval report |
| M4 | Document, YAML format, TEST fixture, loader, aliases | Official rules (M5 review), notifications service + pages | Demo lead, sign-off |
| M5 | Explicit parsing, rule engine, gain + summary math | Tagger, evaluation persistence/events, dashboard, hooks | Accuracy tuning, fixes |
| M6 | Catalog create/get/search, pages | Dedup, merge policy, revisions, apply functions | Tuning, P1 LLM change summary |
| M7 | Google Cloud project + smoke test, eligibility, ranking (pure), scenario suite | Calendar OAuth + sync, add-to-calendar, recommendation pages | P1 interest embeddings, fixes |
| M8 | Profile, slots, conflict engine | Onboarding, tracker, reminders, handlers, busy-interval merge with Google | P1 timetable parsing, evidence upload |
| M9 | Submission, URL fetcher + SSRF, pipeline, sources note | Confirmation screen, verification tasks, reports, expiry | P1 poster, fixes |

---

## 4. Critical path

```
D1–D3  M1 contracts + migration ──┐
D1–D3  M4 TEST fixture + document ─┼─► D3–D5 M2 extraction ─► D4–D6 M6 upsert ─► D5–D7 M9 confirmation ─► D7 MVP (MS3)
D1–D4  M1 gateway ────────────────┘                                   └─► D5–D7 M5 evaluation ─► D6–D7 M7 ranking
D1–D3  M7 Google Cloud project ─────────────────────► D6–D8 M7 calendar sync ─► D8 M8 merged busy intervals
D3–D6  M4 official rules + M5 review ───────────────► D6 official regulation active
```

Risks and buffers:
- **Contracts late** → everyone blocked. M1 does only contracts, migration and stubs on D2–D3; owners review within 4 hours.
- **Regulation late** → TEST fixture keeps everything moving; official encoding may slip to D8 (MVP shows the TEST banner) but must be done by MS4.
- **Google OAuth problems** (consent screen, scopes, test users) → fake calendar mode and manual slots keep the MVP working; M1 helps M7 on D6–D8.
- **Extraction quality low** → more fields flagged uncertain; the user confirms; M2 + M3 iterate D6–D10.

---

## 5. Task list

Each task has one primary owner. "Dep" = task IDs. MS = must be done by that milestone.

### M1 — Platform, local runtime & LLM gateway

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T1.1 | Foundation: repo, `pyproject`/`uv.lock`, ruff, pytest, pre-commit, secret scan, CI, Dockerfile, compose (ports on 127.0.0.1), Makefile, CODEOWNERS, PR template, README | — | `make up` → `/health` 200; CI green | D1–D2 | MS0/MS1 |
| T1.2 | Contracts v1.3 in `app/contracts/` exactly per doc 03 | T1.1 | All owners approved | D2–D3 | **MS1** |
| T1.3 | ORM models (owners review own tables) + `0001_initial` | T1.1 | Every table/constraint in doc 02 | D2–D3 | **MS1** |
| T1.4 | Stub framework + event bus | T1.2 | App starts; every route in doc 03 §8 renders stub data | D3 | **MS1** |
| T1.5 | Auth & security: register/login/logout, Argon2, cookies, CSRF, rate limit, localhost redirect, authz framework | T1.3 | AUTH-01/02 | D2–D4 | MS2 |
| T1.6 | LLM gateway: structured, embeddings, cache, logs, fake/replay, `to_gemini_schema`, `/dev/llm-logs` | T1.2 | M01 §11 gateway items; real smoke test | D2–D4 | MS2 |
| T1.7 | Base UI: `base.html`, components, filters, style guide | T1.1 | Others' pages render in the layout | D3–D4 | MS2 |
| T1.8 | Demo laptop setup (first time) with seed and TEST regulation | T1.3, T1.5 | Skeleton runs on the demo laptop | D5 | **MS2** |
| T1.9 | Integration lead: daily `main` check, contract changes, merge help, performance (catalog, recommendations) | MS2 | `main` never red > 2 h; numbers recorded | D6–D10 | MS3/MS4 |
| T1.10 | Security pass: SSRF review with M9, OAuth/token handling review with M7, authz coverage, logging content | MS3 | planning/03 §8 checklist | D9–D10 | MS4 |
| T1.11 | Backup/restore scripts, replay cache warming, `v1.0` tag, backup laptop | MS5 | Restore tested on the backup laptop | D11–D15 | MS5–MS7 |
| T1.12 | Production on one VPS (plan "Production on a VPS (T1.12)", 2026-12-03; roadmap `05_Production_Roadmap_Plan.md` v1.1): VPS + domain + HTTPS (Caddy), production settings guard, production compose, backups and restore drill, public-exposure hardening, runbook, optional crawler slot | T1.11, CR T1.12.2 approved | `https://<DOMAIN>` live with HTTPS; `/internal/*` and `/dev/*` not public; nightly backup and a tested restore; rollback drill < 5 min; tag `v1.0` | after D15: Fri 04/12 → **Tue 08/12/2026** | after MS7 |
| T1.15 | [Production account access and recovery](T1.15_Account_Security.md) | T1.5, Plan 3 RBAC | Verified signup, reset, session revocation and own-account settings | MVP | after MS7 |

### M2 — AI extraction

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T2.1 | Vocab drafts (campuses, faculties, tags) | — | Reviewed by M8 | D1–D2 | MS1 |
| T2.2 | Prompt v1 + LLM schema check with M1 | T1.2 | Valid JSON on 10 own samples | D1–D3 | MS1 |
| T2.3 | Dates/times (XXXX year inference, tz), sessions | T1.2 | Unit tests incl. New Year | D3–D4 | MS2 |
| T2.4 | Validation, confidence, **uncertain fields** with Vietnamese reasons | T2.3, T3.3 | Every warning/uncertainty code tested | D4–D5 | MS2 |
| T2.5 | `extract()` service + runs; explicit-claims check (M4) | T1.6, T9.3 | Skeleton flow on the demo laptop | D5 | **MS2** |
| T2.6 | Prompt iterations to thresholds (`RESULTS.md`), incl. uncertainty recall | T3.2 | §6.8.2 extraction thresholds | D6–D10 | MS4 |
| T2.7 | Hard cases: multi-activity, cancellations, past events, English | T2.6 | Tagged golden items pass | D8–D10 | MS4 |
| T2.8 | Report editor: collect chapters, assemble the course report | MS4 | Draft D13, final D15 | D11–D15 | MS5–MS7 |

### M3 — QA, AI quality & safety

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T3.1 | Golden dataset + labelling guide (incl. "should flag uncertain") | — | 20 by D3, 40 labelled by D5 | D1–D5 | MS1/MS2 |
| T3.2 | Evaluation harness (`run_eval.py --suite extraction`) | T3.1, T2.5 | One command → metrics table | D3–D5 | **MS2** |
| T3.3 | Guardrails + injection cases | T1.2 | Unit tests; used by M2 | D3–D4 | MS2 |
| T3.4 | Test infrastructure: conftest, DB fixtures, JSON fixtures, fake LLM/Google fixtures, login helpers, frozen clock | T1.4 | Owners use them | D3–D6 | MS3 |
| T3.5 | Integration, authz, **privacy**, E2E suites | T3.4 | In CI from D7 | D5–D7 | **MS3** |
| T3.6 | Dedup & ĐRL eval suites (≥ 10 pairs; 20 expected categories) | T6.3, T5.5 | Reports for M6, M5 | D6–D9 | MS4 |
| T3.7 | Bug bash & triage (two sessions) | MS4 | Blockers closed by D14 | D10–D14 | MS5/MS6 |
| T3.8 | Final evaluation report | MS5 | In the course report | D12–D14 | MS6 |
| T3.9 | P1: prompt registry check (QA-03) | T3.2 | CI fails on unevaluated prompt change | D11 | — |

### M4 — Regulation & notifications, Demo Lead

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T4.1 | Obtain the document; reference + term scope (D-14) | — | Document available by D3 | D1–D3 | **MS1** |
| T4.2 | YAML format, TEST fixture, loader, load script | T1.3 | Fixture loads and activates | D1–D3 | MS1 |
| T4.3 | Feature vocabulary with M5; `map_category_alias`; `check_explicit_claims` | T4.1 | ≥ 95% alias resolution on golden mentions | D3–D5 | MS2 |
| T4.4 | LLM-assisted draft (`draft_regulation.py`, `# VERIFY`) | T4.1, T1.6 | Draft covers all articles | D4–D5 | MS2 |
| T4.5 | Human verification (M4 + M5) and activation | T4.4 | DRL-01 acceptance | D5–D6 | MS3 |
| T4.6 | Notifications service, delivery job + start-up catch-up, bell, `/notifications` | T1.4 | Delivery tests with frozen clock | D6–D8 | MS3/MS4 |
| T4.7 | `/regulation` page, test banner | T4.2 | Rendered with citations | D7–D8 | MS4 |
| T4.8 | Demo script v1, demo data list, accounts `sv1`–`sv4` | MS3 | Script reviewed by the team | D8–D10 | MS4 |
| T4.9 | P1: passages + retrieval for "Vì sao?" | T4.5 | Top-3 correct for 10 queries | D10–D12 | — |
| T4.10 | Demo lead: seed with M3, rehearsals, backup video, final rule re-check | MS5 | Two timed rehearsals; checklist re-signed | D13–D15 | MS6/MS7 |

### M5 — ĐRL evaluation & scores

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T5.1 | Explicit normalization | T4.2, T4.3 | DRL-02 on TEST fixture | D2–D4 | MS2 |
| T5.2 | Rule engine (pure) | T4.2 | Specificity, groups, unknown tests | D3–D5 | MS2 |
| T5.3 | Score math (pure): gain, summary | T1.2 | S5 + caps | D3–D5 | MS2 |
| T5.4 | Evaluation persistence, handlers, sweep, versioning | T5.2, T6.1 | DRL-05 | D5–D6 | MS2/MS3 |
| T5.5 | Tagger + prompt | T4.3, T1.6 | Features ⊆ vocabulary | D5–D7 | MS3 |
| T5.6 | ĐRL panel (with M4) | T5.4 | DRL-04 | D6–D7 | MS3 |
| T5.7 | Score ledger, targets, dashboard, onboarding step-2 form | T5.3 | PRO-02, PRO-03, TRK-02 | D6–D8 | MS3/MS4 |
| T5.8 | `sync_participation_scores` (participation score sync) | T5.7, T8.4 | MVP step 8 | D7–D8 | MS4 |
| T5.9 | Review official rules with M4 (second reviewer) | T4.4 | Checklist signed | D5–D6 | MS3 |
| T5.10 | Accuracy tuning with M3 | T3.6 | ≥ 70% expected category present | D9–D11 | MS4/MS5 |

### M6 — Catalog, dedup & revisions

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T6.1 | Create/read: `upsert_from_extraction` (create path, published/pending), `get_activity` with visibility, `get_activities`, `list_recommendable_activities` | T1.2, T1.3 | Pipeline creates activities | D2–D4 | MS2 |
| T6.2 | Catalog + activity page shell with partial slots, field source labels | T1.7 | CAT-01 basic filters | D4–D6 | MS2/MS3 |
| T6.3 | Dedup: embeddings, blocking, `similarity`, `decide`, `dedup.yaml` | T1.6 | Unit tests; S6 | D4–D7 | MS3 |
| T6.4 | Merge plan with user-sourced protection, revisions, events | T6.3 | CAT-03; INV-11 tests | D5–D8 | MS3 |
| T6.5 | Apply functions: `create_manual_activity`, `publish_activity`, `merge_into`, `apply_user_changes`, `set_cancelled`, `reject_activity` | T6.4 | Used by M9 integration tests | D5–D7 | **MS3** |
| T6.6 | Category/basis filters via M5 view; revision partial | T5.4 | CAT-01 complete | D8–D9 | MS4 |
| T6.7 | Dedup tuning on M3 pairs | T3.6 | 0 false SAME, ≥ 80% recall | D9–D10 | MS4 |
| T6.8 | P1: LLM change summary (flag) | MS4 | Summary on revisions; template fallback | D11 | — |

### M7 — Recommendation & Google Calendar

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T7.1 | Google Cloud project (testing mode), consent screen, Web OAuth client, test users; credentials in the password manager | — | All members' accounts added | D1–D2 | MS0/MS1 |
| T7.2 | `smoke_google_calendar.py`: verify scopes, free/busy, revoke on localhost | T7.1 | Busy intervals printed for a test account | D2–D3 | **MS1** |
| T7.3 | Eligibility (pure) + scenario suite written before ranking | T1.2 | Reviewed by M5, M8 | D2–D4 | MS2 |
| T7.4 | Ranking + explanations (pure), `ranking.yaml` | T5.3, T8.2 (stubs OK) | Scenario suite passes with stubs | D3–D6 | MS3 |
| T7.5 | Recommendation service + pages, "Dành cho bạn", hide / not interested, cache | T7.4, T6.1, T8.1 | REC-03/04 | D5–D7 | **MS3** |
| T7.6 | Calendar: client (real + fake), OAuth + PKCE, encrypted token, sync, disconnect, `/calendar` page, start-up sync | T7.2, T1.5 | CAL-02 | D5–D8 | MS3/MS4 |
| T7.7 | Add-to-calendar link + `.ics` + tracker partial | T8.4 | CAL-01 | D8–D9 | MS4 |
| T7.8 | Performance (1,000 activities) | T7.5 | p95 ≤ 2 s | D9 | MS4 |
| T7.9 | P1: interest embeddings | MS4 | Scenario suite still passes | D10–D12 | — |

### M8 — Profile, schedule & tracker

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T8.1 | Profile, terms, manual slots, `/profile` | T1.3 | PRO-01, PRO-04 | D2–D4 | MS2 |
| T8.2 | Conflict engine (pure) + `get_busy_intervals` (manual + planned) | T1.2 | REC-02 (a)–(c), (e), S3, S4 | D3–D5 | MS2 |
| T8.3 | Onboarding wizard (step 3 slot for M7 button) | T8.1, T1.7 | < 3 min | D4–D6 | MS3 |
| T8.4 | Tracker state machine, `/tracker`, track button, evidence note/link | T6.1, T5.8 stub | TRK-01 | D5–D7 | **MS3** |
| T8.5 | Reminder scheduling + handlers (changed/cancelled/merged) | T4.6, T6.4 | TRK-03, TRK-04 | D7–D8 | MS4 |
| T8.6 | Google intervals in `get_busy_intervals` + self-conflict rule | T7.6 | REC-02 (d), S9 | D8 | MS4 |
| T8.7 | P1: timetable parsing | MS4 | 3 fixture timetables | D10–D12 | — |
| T8.8 | P1: evidence file upload | MS4 | Spec §6.6.12 rules | D12–D13 | — |

### M9 — Ingestion & user verification

| ID | Task & deliverables | Dep | Acceptance | Days | MS |
|---|---|---|---|---|---|
| T9.1 | Text submission + status page | T1.3, T1.7 | ING-01 (stubs) | D2–D4 | MS2 |
| T9.2 | URL fetcher + SSRF + unsupported list | T1.1 | ING-02; SSRF tests | D3–D5 | MS2 |
| T9.3 | Pipeline orchestration + outcome → task mapping | T2.5 stub, T6.1 | Skeleton flow | D4–D5 | **MS2** |
| T9.4 | Sources feasibility note (3 HCMUS URLs) | T9.2 | Used in MVP step 2 | D4–D5 | MS2 |
| T9.5 | Verification tasks + confirmation screen (uncertain fields, duplicate, not-activity) + manual form | T6.5 | CAT-04; MVP step 3–4 | D5–D7 | **MS3** |
| T9.6 | Conflicting-update screen, submitter edit, re-fetch | T6.5 | CAT-03 different-source row | D7–D8 | MS4 |
| T9.7 | Reports: feedback, threshold, resolution page, banner, notifications | T4.6, T6.5 | CAT-05; S7 | D7–D9 | MS4 |
| T9.8 | Expiry job, open-tasks partial + `/tasks` | T9.5 | 14-day expiry test | D9 | MS4 |
| T9.9 | P1: poster input | MS4 | 5 posters end-to-end | D10–D12 | — |

Everyone also writes their report chapter (D12–D14) and fixes bugs from the bug bash.

---

## 6. Coordination on unfinished interfaces

| Dependent task | Unfinished interface | Plan |
|---|---|---|
| All | Other modules' implementations | Stubs from T1.4 return fixtures; the contract never changes when a stub is replaced |
| T5.1, T5.2 | Official regulation | Build on `TEST_fixture.yaml`; switch on D6 |
| T7.4 | Gain (M5), conflicts (M8) | Pure functions with agreed signatures; local fakes until D5–D6 |
| T8.4 | Score hooks (M5) | No-op stubs; integration test D8 |
| T8.6, T7.6 | Real Google client | `FakeGoogleClient` from D5; real OAuth tested manually on D7 |
| T9.5–T9.7 | Catalog apply functions (M6) | Stubs D3; real D7 |
| T2.6, T6.7, T5.10 | Evaluation suites (M3) | Ready D5 (extraction), D7 (dedup), D8 (ĐRL) |

---

## 7. Daily rhythm

| When | Activity |
|---|---|
| Daily, 15 min | Stand-up: yesterday / today / blockers / contract-change requests (M1 notes blockers) |
| Daily, before 18:00 | Merge finished small PRs; never leave `main` red |
| D3, D5, D7, D10, D13 | Milestone review (45 min) **on the demo laptop**; go/no-go; re-plan |
| D5, D10 | Retrospective (20 min), including "what worked with our AI assistants" |

## 8. Scope control

- P1 order (only after MS3, only by members whose P0 passes): ING-04 poster → PRO-06 timetable → PRO-05 evidence upload → CAT-03 LLM summary → DRL-04 passages → REC-05 interest embeddings → QA-03 registry → DEV-09 assistant disclosure.
- P2 (MAP-01 map/distance, CAL-03 two-way sync, ING-03 monitoring, TRK-05 email, TRK-07, DRL-06, REC-06, PRO-07) is **not planned**.
- If the rubric requires a conversational assistant or public hosting (D-02 / open question 6), the team decides on D3 what P1 work to drop to make room.
- Anything not in spec §6.3 needs a team decision and replaces something of equal size.
- At MS4, any failing P0 item gets two members (owner + helper) before P1 continues.
