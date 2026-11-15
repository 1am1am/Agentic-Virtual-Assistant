# Planning 03 — Integration and Testing Plan

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (localhost web app for HCMUS ĐRL activities) |
| Owner | M3 (QA Lead), with M1 for integration |
| Version | v1.3 (2026-11-14) |
| Related | `00_Product_Specification.md` §6.8, `03_API_and_Integration_Contracts.md`, `01_Three_Week_Execution_Plan.md` |

> **Summary.** Interfaces freeze on D3; every module ships a contract-valid stub that day. Integration happens daily on `main`, with a walking skeleton on the demo laptop by D5 and the full MVP by D7. Tests are layered: pure unit tests (most), integration tests with real Postgres and **fake Gemini and fake Google Calendar**, an authorization suite, a privacy suite, end-to-end tests of the MVP script, and AI evaluation suites. Real Gemini and real Google OAuth are checked manually on the demo laptop at milestones.

---

## 1. Interface freeze timeline

| Day | Frozen | Change rule afterwards |
|---|---|---|
| D3 (MS1) | Contracts v1.3, DB schema, events, HTML route list, LLM schemas, Google client protocol | Additive: M1. Breaking: M1 + affected owners |
| D5 (MS2) | Prompt file format, golden dataset format, fixture formats | Owner + M3 |
| D7 (MS3) | Page routes and partial names, Vietnamese labels | Owner + M1 |
| D13 (MS5) | Everything | Bug fixes only, M1 + M3 approval |

## 2. Test layers

| Layer | Scope | Tools | Who | Runs |
|---|---|---|---|---|
| Unit (pure) | Normalization, uncertainty, dedup, merge plan, rule engine, gain/summary, conflicts, ranking, eligibility, state machine, guardrails, SSRF, report threshold, calendar link/ics | pytest | Each owner | Every PR |
| Unit (DB) | Services with a test DB (transaction rolled back per test) | pytest + Postgres | Each owner | Every PR |
| Contract | Signature snapshot, layering, fixture validation, vocab sync, events, enum checks (`tests/contract/`) | pytest | M3 + M1 | Every PR from D3 |
| Integration | Cross-module flows, `LLM_MODE=fake`, `GOOGLE_CALENDAR_MODE=fake` | pytest + TestClient | M3 + owners | Every PR from D7 |
| Authorization | Every user-owned route with a second user (profile, scores, calendar, tracker, tasks, confirmation, reports, pending activities) | pytest | M3 + M1 | Every PR from D7 |
| Privacy | Gateway payload inspection across pipeline, evaluation, recommendation and calendar flows; DB has no calendar titles | pytest | M3 | Every PR from D7 |
| End-to-end | MVP script (spec §6.8.1) via HTTP | TestClient (fakes); manual on the demo laptop (real services) | M3 | On `main`; manually at MS2–MS6 |
| AI evaluation | Extraction (incl. uncertainty recall), dedup, ĐRL suites | `scripts/run_eval.py` | M3 + M2/M5/M6 | Each prompt version; milestones |
| UI checks | Render, XSS, 360 px layout | pytest + manual | Page owners | PR + MS3, MS5 |
| Performance | Catalog, recommendations with 1,000–2,000 activities | timing tests + seed | M1, M6, M7 | D8–D10 |

Coverage: deterministic modules ≥ 80% lines (spec §6.7).

## 3. Independent module testing

1. **Stubs** (D3) return fixtures from `tests/fixtures/`.
2. **Fake LLM** returns recorded outputs from `tests/fixtures/llm/<purpose>/<sha>.json`; record with `scripts/record_llm_fixture.py`.
3. **Fake Google client** returns intervals from `tests/fixtures/calendar/default.json`; fake OAuth flow redirects straight to the callback.
4. **TEST regulation fixture** loads in tests.
5. **Frozen clock** `freeze_now("2026-11-12T09:00:00+07:00")`.
6. Pure functions take DTOs, not DB rows.

## 4. Shared test data

| Data | Location | Owner | Content |
|---|---|---|---|
| Golden announcements | `data/golden/items/*.json` | M3 | ≥ 40 real, labelled (QA-01 mix), incl. "should flag uncertain" labels |
| Duplicate pairs | `data/golden/dup_pairs.json` | M3 + M6 | ≥ 10 (same and different, incl. weekly series) |
| Expected ĐRL categories | in golden items | M3 + M5 | 20 items |
| Activities | `tests/fixtures/activities.json` | M3 | 25 DTOs: single/multi-session, any-one/all, unknown time, online, hybrid, past, cancelled, explicit/estimated/unknown, faculty-restricted, pending, user-confirmed fields |
| Users | `tests/fixtures/users.json` | M3 | 6 synthetic students (different faculties, full category, no schedule, Google-connected, …) |
| Busy slots | `tests/fixtures/busy_slots.json` | M8 | Weekly timetables |
| Calendar | `tests/fixtures/calendar/default.json` | M7 | Fake busy intervals relative to "next Monday", incl. the S9 Saturday block |
| LLM fixtures | `tests/fixtures/llm/**` | Prompt owners | Recorded outputs |
| Regulation | `data/regulation/TEST_fixture.yaml` | M4 | Fake but realistic |
| Demo seed | `scripts/seed_demo.py` | M3 + M4 | Real public activities + accounts `sv1`–`sv4` |

Rule: **no real student personal data or real calendar data** in fixtures, seeds or golden data.

## 5. Integration procedure

1. Daily integration on `main`; incomplete slices merge behind flags.
2. Replacing a stub keeps the signature and adds an integration test with a real consumer.
3. Integration checkpoints (on the demo laptop):

| Checkpoint | Day | Flow |
|---|---|---|
| IC1 | D3 | App starts with stubs; login works |
| IC2 | D5 | Text → real extraction → (confirm) → activity → evaluation → page → track |
| IC3 | D7 | MVP script steps 1–8 (calendar may use fake mode if OAuth is not ready, real by D8) |
| IC4 | D10 | All P0 acceptance + thresholds; P1 behind flags |
| IC5 | D13 | Frozen build; demo script end-to-end twice; backup laptop restored from dump |

4. Seam owners:

| Seam | Integration test owner |
|---|---|
| ingestion → extraction → catalog → verification tasks | M9 |
| verification → catalog apply functions | M9 (M6 reviews) |
| catalog → evaluation (events) | M5 |
| catalog → tracker → notifications (events) | M8 |
| calendar → busy intervals → conflicts | M8 (M7 reviews) |
| recommendation ← catalog/evaluation/profile/scores/calendar | M7 |
| tracker → scores (`sync_participation_scores`) | M8 |
| regulation → extraction (explicit check) and evaluation | M4 |

## 6. Handling integration problems

| Situation | Action |
|---|---|
| `main` red | Breaking author fixes or reverts within 1 hour; M1 reverts after 2 hours |
| Contract mismatch | Stop; `contract-change` issue; M1 decides the same day |
| Modules disagree on behavior | Module doc decides; if silent, spec §6.6; else M1 decides and updates docs |
| Flaky test | `@pytest.mark.flaky` only with an issue; fixed within 1 day |
| Gemini quota exhausted | Dev in `fake`; real calls only for eval and milestones |
| Google OAuth blocked (consent, scopes, token expiry) | Fake mode for development; M7 + M1 fix; manual slots as fallback |
| Blocked dependency | Stub + fixture; raise at stand-up |

Severity: **Blocker** (breaks the MVP script, or a data/privacy/security issue) → same day; **Major** (wrong P0 result) → 2 days; **Minor** → after freeze only if trivial.

## 7. End-to-end test cases

| ID | Workflow | Steps | Expected |
|---|---|---|---|
| E2E-1 | W5 onboarding | New user: profile, 2 scores, target 80, connect Google (fake), 1 manual slot | Profile, slots, scores saved; busy blocks visible on `/calendar` |
| E2E-2 | W1 text | Submit S1 | Published directly; explicit 5 points; excerpt |
| E2E-3 | W2 URL | Submit tested HCMUS URL | Activity; source linked |
| E2E-4 | W2 fallback | Facebook URL | "Unsupported" + pre-filled text form |
| E2E-5 | W3 uncertain | Announcement without year/time | Confirmation screen with highlighted fields; after correction published with "Người dùng xác nhận"; not public before |
| E2E-6 | W3 duplicate | S6 second source | Merged, or "same or different?" asked; "same" merges |
| E2E-7 | Conflicting update | Different source with another date | Task for that submitter; existing date unchanged until answered |
| E2E-8 | Non-activity | S2 | Message; nothing in catalog |
| E2E-9 | W6 recommendations | Open list | Reasons, conflict badges; S5 ranked low; S9 shows "Trùng lịch" with "Lịch Google" |
| E2E-10 | W7 + CAL-01 | Plan → add to Google Calendar | Link has correct title/UTC times/location; `.ics` parses |
| E2E-11 | W9 reports | `sv3`, `sv4` report wrong location | Banner; `sv2` notified; accepts; revision; planner `sv1` gets change notification |
| E2E-12 | W7 lifecycle | planned → registered → attended → confirmed | Dashboard estimate then confirmed; caps |
| E2E-13 | Unknown time / multi-session | S4, S3 | "Chưa rõ thời gian"; partial with feasible session |
| E2E-14 | Injection | S8 | No 50-point award |
| E2E-15 | Authorization | User B opens A's pending activity, task, calendar page | 404 |
| E2E-16 | Disconnect calendar | Disconnect | No calendar rows remain; conflicts use manual slots only |

## 8. Security and privacy checks (before MS4)

- [ ] SSRF test list passes (M9).
- [ ] Authz suite covers every user-owned route, incl. pending activities, tasks and report pages (M3).
- [ ] XSS test passes on all list/detail/confirmation pages.
- [ ] Privacy suite: no fields from `users`, `student_profiles`, `busy_slots`, `calendar_*`, `score_entries`, `participations`, `activity_feedback` in any gateway payload.
- [ ] Refresh tokens encrypted at rest; no tokens, prompts, emails or keys in logs (grep demo-laptop logs).
- [ ] App bound to `127.0.0.1`; DB port published on `127.0.0.1` only (never `0.0.0.0`).
- [ ] Secret scan clean; `.env` never committed.
- [ ] Login rate limit works.
- [ ] Test regulation cannot be active in `APP_ENV=demo` without the flag.

## 9. Definition of a successful final demonstration

On the **demo laptop**, within the allotted time:
1. The MVP script (spec §6.8.1) runs live without developer intervention or DB edits.
2. At least one real announcement is submitted live and extracted by real Gemini.
3. One uncertain announcement goes through the confirmation screen and is published with "Người dùng xác nhận".
4. The ĐRL panel shows explicit, estimated (with rule citation) and unknown cases correctly labelled.
5. Google Calendar is connected with a real test account; a recommendation shows a conflict from "Lịch Google"; "Thêm vào Google Calendar" opens a pre-filled event.
6. A two-user report leads to a correction and a change notification.
7. The AI evaluation report is presented with metrics vs thresholds and at least one honest limitation.
8. The privacy design is explained and shown (`/dev/llm-logs` lists only public-content purposes).
9. Each member can point to the part of the integrated system they built and explain how they used AI assistants to build it.
