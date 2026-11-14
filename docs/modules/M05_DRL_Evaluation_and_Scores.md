# Module M05 — ĐRL Evaluation Engine & Score Ledger

| Item | Value |
|---|---|
| Owner | **M5** |
| Reviewer | M4 (rules), M7 (consumer of `compute_useful_gain`) |
| Requirements | DRL-02, DRL-03, DRL-04 (explanations), DRL-05, PRO-02, PRO-03, TRK-02 |
| Product AI features | ĐRL feature tagger (Gemini, public fields only) feeding a deterministic rule engine |
| Package | `app/modules/drl/{service,evaluation,tagger,rules_engine,explicit,scores,gain,handlers,jobs,web}.py`, `prompts/drl_tagger/`, templates `drl/dashboard.html`, `components/{drl_panel,score_form,target_form}.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL, Gemini; localhost) helps HCMUS students reach a ĐRL target (Điểm Rèn Luyện: 5 categories with maxima, total ≤ 100). Each activity shows what ĐRL it may give, labelled **explicit** (stated in the announcement), **estimated** (from official rules) or **unknown**, with confidence, explanation and citation. Each student's scores separate **confirmed**, **self-reported** and **estimated**. The LLM may label features; **it never produces points**.

## 1. Purpose
(1) Evaluate each published activity against the active regulation and store versioned evaluations. (2) Keep each student's score ledger and compute summaries. (3) Provide the pure `compute_useful_gain` for ranking.

## 2. Scope and responsibilities
- Tagger: `purpose="drl_tagger"` with public activity fields → `TaggerOutputLLM` (features ⊆ regulation features, organizer level, evidence).
- Explicit normalization: category via `map_category_alias`, points ("tối đa 5" → max 5), role, combination groups.
- Rule engine (pure), unknown fallback, versioned persistence, event handlers, hourly sweep for activities without a current evaluation.
- Score ledger (self-reported/official CRUD, estimates from `sync_participation_scores`, official results superseding estimates), targets, summary with caps, dashboard, score/target forms (also onboarding step 2), ĐRL panel partial (with M4).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| `ActivityDTO` (M6), active `RegulationDTO` (M4) | `EvaluationDTO` (+ rows) |
| Score forms; `sync_participation_scores(snapshot)` from M8 | `score_entries`, `term_targets`, `ScoreSummary` |
| `EvaluationDTO` + `ScoreSummary` | `UsefulGain` (pure) |

## 4. Data structures
Tables: `drl_evaluations`, `drl_award_options`, `score_entries`, `term_targets`, view `activity_drl_filter`. DTOs (doc 03 §3.6). `evaluator_version` = `rules-<semver>+tagger/<prompt version>`.

## 5. APIs and interfaces
Doc 03 §4.7 (public entry file `app/modules/drl/service.py`; job `drl/jobs.py: sweep_unevaluated`). Publishes `UserContextChanged(reason="scores" | "target")` after score or target changes. Handlers: `ActivityPublished → evaluate_activity`; `ActivityChanged(drl_relevant) → evaluate_activity(force=True)`; `RegulationActivated → re-evaluate published, not-ended`. Routes: `/dashboard`, `/partials/drl-panel/{id}`, `/partials/score-form`, `POST /scores`, `/scores/{id}`, `/scores/{id}/delete`, `/target`.

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| Regulation, aliases, TEST fixture | M4 | Day 2–3 | Load fixture YAML in tests |
| `get_activity` | M6 | Day 3 stub / Day 5 | `tests/fixtures/activities.json` |
| Gateway | M1 | Day 3 | Fake mode |
| `sync_participation_scores` called by tracker | M8 | Day 7 | Unit-test with snapshots directly |

## 7. Main processing flows
**Evaluate activity** (only `published` activities):
1. Skip if a current evaluation exists with the same regulation and evaluator version, activity `updated_at` ≤ evaluation time, and not `force`.
2. Tagger: title, summary, organizer, format, roles, tags, explicit claims (public) + allowed features → filtered features, organizer level, evidence.
3. Explicit options: category via alias (none → option without category, explicit, medium, "Thông báo có nêu điểm nhưng không rõ tiêu chí"); confidence high if mapped and fixed/range, medium if only an upper bound; "and" → separate groups, else same group.
4. Estimated options (`evaluate_with_rules`, pure) for categories without explicit options: `features_all ⊆ features`, `features_any ∩ features ≠ ∅` if given, role/format/organizer level match if given; max specificity, tie → lower `points_min`; confidence medium if ≥ 2 conditions matched and the activity is high-confidence or user-confirmed, else low. Cross-category options form one alternative group (D-09) unless the rule says `additive_with`.
5. None → one `unknown` option: "Chưa đủ thông tin để ước tính ĐRL theo quy định hiện hành."
6. Explicit points above a category max → keep the stated value, add "Điểm nêu trong thông báo vượt mức tối đa của tiêu chí", caps apply in projections.
7. Persist; previous `is_current=false` in the same transaction.

**Explanations (Vietnamese):** explicit "Thông báo ghi rõ: “{excerpt}”."; estimated "Ước tính theo {citation}: {rule.description}. Dựa trên đặc điểm: {features_vi}. Đây là ước tính, chưa được xác nhận chính thức."; unknown as above. Values the user confirmed are not treated differently in math, but the panel notes "Thông tin hoạt động đã được người dùng xác nhận" when `field_sources[explicit_drl] == user`.

**Score summary (spec §6.6.8):** confirmed = Σ official (non-superseded); current = confirmed where any official exists in the category, else self-reported; expected = current + `stage=attended` estimates (min/max); potential = expected + `stage=planned` estimates; each capped at `max_points`, totals at 100; gap = max(0, target − expected_min).

**Useful gain (pure, spec §6.6.7):** per group the option maximizing useful min (role match first); `useful_c = min(points_min or 0.5×points_max, max(0, max_c − potential_c))`; sum additive groups; cap by `100 − potential_total`; list full categories; `uncertain` unless explicit fixed points.

**Score sync (`sync_participation_scores(snapshot)`, idempotent, ADR-15):** planned/registered → `stage=planned` estimates from the evaluation at planning (or the current one) for the snapshot role; attended → `stage=attended` estimates; confirmed → supersede estimates and add `official` entries from `official_points` (required); not_awarded → supersede estimates, no official entry; interested/withdrawn/missed → delete estimates.

## 8. Error handling and edge cases
- Tagger fails → explicit claims + `tag_feature_fallback`; confidence capped at low; sweep retries.
- No active regulation → no evaluation; panel "Chưa có quy định ĐRL được kích hoạt".
- Category codes differ across versions → entries keep code + version; orphans shown in "Khác".
- Self-reported above max → 422. Repeated `sync_participation_scores` calls → idempotent (unique index).

## 9. Testing requirements
- Pure unit tests (≥ 90% of `rules_engine`, `explicit`, `gain`, summary): S1, S5, caps, multiple rules, additive vs alternative, roles, unknown.
- DB invariant: no estimated option without a rule.
- DRL-05 versioning test.
- Tagger with fake LLM; real accuracy on 20 golden items with M3: ≥ 70% contain the expected category [R].

## 10. Files / components
`app/modules/drl/{service,evaluation,tagger,rules_engine,explicit,scores,gain,handlers,jobs,web}.py`, `app/models/drl_eval.py`, `prompts/drl_tagger/v1.md`, templates `drl/dashboard.html`, `components/{drl_panel,score_form,target_form}.html`, `tests/unit/drl/*`, `tests/integration/test_evaluation_flow.py`.

## 11. Acceptance criteria
DRL-02/03/04/05, PRO-02/03, TRK-02 rows (spec §6.8.3); S1, S5 pass; dashboard labels "Ước tính" / "Đã xác nhận" / "Tự khai"; evaluation with tagger ≤ 8 s p90.

## 12. AI coding assistant handoff
**Your task:** implement the evaluation engine, tagger and score ledger above.
**You may modify:** files in §10 and their tests.
**You must not modify:** regulation loader/files (M4), contracts, schema, other modules. Read the regulation only via `get_active_regulation` / `get_regulation`.
**Hard rules:** the LLM never outputs points; every estimate references a rule; estimates never labelled official; caps always applied; tagger prompt gets public fields only.
**Definition of done:** §11 passes; pure functions have docstring examples.
