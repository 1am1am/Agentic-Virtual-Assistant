# Module M04 — ĐRL Regulation Knowledge Base & Notifications

| Item | Value |
|---|---|
| Owner | **M4 (Regulation Owner, Demo Lead)** |
| Reviewer | **M5** (mandatory second reviewer of every rule); M8 (notifications consumer) |
| Requirements | DRL-01, DRL-04 (citations; passages P1), part of DRL-05; TRK-03/TRK-04 delivery, W8 |
| Product AI features | LLM-assisted drafting of the regulation YAML (human-verified); P1: regulation passage retrieval (embeddings) |
| Packages | `app/modules/drl/{regulation,regulation_loader,retrieval}.py`, `data/regulation/`, `scripts/{load_regulation,draft_regulation,warm_replay_cache}.py`, `app/modules/notifications/`, templates `drl/regulation.html`, `notifications/*`, `components/bell.html` |

**Project context.** CampusQuest Assistant (Python, FastAPI, PostgreSQL + pgvector, Gemini; localhost) estimates how much ĐRL (Điểm Rèn Luyện: 5 categories with maxima, total ≤ 100) an activity may give. **The official regulation document is the only source of truth; never invent categories, points or rules.** This module turns the document into versioned, citable data. It also owns the in-app notification store and delivery, which other modules use. This pairing balances workload: careful manual rule verification is slow, while the notification service is small.

## 1. Purpose
(1) Encode the official regulation as a versioned rule set, load and activate it safely, map announcement wording to categories, check explicit points against maxima. (2) Store, deduplicate, deliver and show in-app notifications.

## 2. Scope and responsibilities
**Regulation**
- Obtain the official document by Day 3 (D-08); record reference and hash.
- YAML format + **TEST fixture** (`TEST_fixture.yaml`, categories named "TEST Category 1…5").
- `scripts/draft_regulation.py`: sends only the regulation text to Gemini to propose YAML; output is a draft with `# VERIFY` markers, never loaded automatically.
- Two-person verification (M4 + M5) of every category, maximum and rule; sign-off in `approved_by`.
- Loader/validator, activation by script (no admin UI), test-fixture guard.
- Feature vocabulary agreed with M5; `map_category_alias`, `check_explicit_claims`.
- `/regulation` page; test banner "Dữ liệu quy định thử nghiệm".
- P1: passages + `retrieve_rule_passages` for "Vì sao?" (flag `FEATURE_REGULATION_PASSAGES`).

**Notifications**
- `notify` (builds the `dedupe_key` from type + payload ids; duplicates ignored), `cancel_pending`, list/unread/mark read, delivery every minute and at start-up with current reminder expiry checks, bell partial (polls every 60 s), and paginated `/notifications` with links (activity, confirmation screen, report page, tracker).
- Change emails: an email copy of `activity_changed` notifications (significant changes, cancellations) for students who do not check the web inbox. The email tells the net result of the pending changes, not their history. Off by default; flag `CHANGE_EMAIL_SINCE`.

Out of scope: deciding reminder times and recipients (M8, M9), scoring (M5).

## 3. Inputs and outputs
| Input | Output |
|---|---|
| Official document | `data/regulation/hcmus_drl_<ver>.yaml`, `<ver>_source.md` |
| YAML file | `regulation_versions`, `drl_categories`, `drl_rules` (+ passages, P1) |
| `notify` calls from M8, M9 | `notifications` rows; bell count; list page |
| Unread `activity_changed` rows | plain-text Vietnamese email through `AUTH_SMTP_*` |

## 4. Data structures
YAML (validated by `RegulationFile`):
```yaml
code: "HCMUS-DRL-<year>"            # TEST: "TEST-FIXTURE-0"
name: "<official title>"
is_test_fixture: false
document_reference: "Quyết định số ... ngày ..."
term_scope: semester                 # or school_year (D-14)
effective_from: 2026-09-01
approved_by: "M4, M5 — 2026-11-16"
features: [volunteer_activity, academic_event_attendance, competition_participation, ...]   # from the document
categories:
  - {code: C1, name: "<official name>", max_points: 20, aliases: ["tiêu chí 1", "mục i"]}
rules:
  - code: C3.R2
    category: C3
    description: "Tham gia hoạt động tình nguyện do Trường/Khoa tổ chức"
    conditions: {features_any: [volunteer_activity], roles_any: [participant, volunteer], organizer_levels_any: [university, faculty]}
    points_min: 2
    points_max: 5
    per_term_cap: null
    citation: "Điều 6, khoản 2, điểm b"
    source_text: "<verbatim text>"
tag_feature_fallback: {volunteer: [volunteer_activity]}   # used by M5 when the tagger is down
```
**Values above are placeholders showing the format only.**

Tables: `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages` (P1), `notifications` (doc 02 §4.5). DTOs: `RegulationDTO`, `CategoryDTO`, `RuleDTO`, `RuleConditions`, `RulePassage`, `NotificationDTO`.

Change-email state on `notifications` (migration 0011): `email_attempts`, `email_next_at`, `email_sent_at`, `email_done_at`. Empty `email_done_at` = still to decide; with `email_sent_at` = sent; without it = skipped or given up. The opt-out is `users.email_change_notices` (M1, default true). Limits are in `data/config/notification_email.yaml`. The email text is built from `payload.changes` (old and new value of each field, written by the tracker); this module never reads the activity tables for it.

## 5. APIs and interfaces
Doc 03 §4.6. CLI: `python scripts/load_regulation.py <file> --activate --approved-by "M4,M5"`, `python scripts/draft_regulation.py <document.txt> > draft.yaml`. Routes: `/regulation`, `/notifications`, `/partials/bell`, `POST /notifications/{id}/read`, `POST /notifications/read-all`. Opt-out: `POST /account/email-notices` (M1).

Job entry file `app/modules/notifications/jobs.py`: `enabled(settings)` and `send_change_emails(now, *, settings, still_planned)`. `app/jobs.py` runs it every minute only when enabled, and supplies `still_planned` from the tracker, because this module may not call the tracker (IO rules §2.2).

## 6. Dependencies
| Needs | From | When | If late |
|---|---|---|---|
| Official document | Team / course | Day 3 | Everyone builds on the TEST fixture; red banner |
| Gateway (draft script; P1 embeddings) | M1 | Day 3 | Manual drafting |
| Feature needs | M5 | Day 3–4 | Agree an initial list |
| Callers of `notify` | M8, M9 | Day 6+ | Unit-test directly |

## 7. Main processing flows
**Load:** parse → validate (unique codes; rule categories exist; features used ⊆ `features`; `points_min ≤ points_max`; `max_points > 0`; Σ max = 100 else warning; citation and source text non-empty; aliases normalized) → refuse an active test fixture when `APP_ENV=demo` unless `ALLOW_TEST_REGULATION` → insert (`draft`) → compute `specificity` → (P1) chunk + embed passages → `--activate` → `activate_version`.

**Activate:** old active → `archived`, new → `active`, `activated_at`; after commit `RegulationActivated`; clear cache.

**Alias mapping (pure):** lowercase, NFC, strip punctuation, Roman I–V → digits, "tc" → "tiêu chí" → exact alias → fuzzy ≥ 90 → else `None`.

**`check_explicit_claims` (pure):** for each claim: unmapped category → `UncertainField(explicit_drl, "category_unmapped")`; `points_max` (or `points_min`) > category max → `points_over_category_max`.

**Notification delivery:** `UPDATE … SET delivered_at = now() WHERE delivered_at IS NULL AND NOT cancelled AND due_at <= now()`. At start-up (`startup=True`): first cancel undelivered reminders whose `payload.activity_end_at` is in the past (set by M8 when scheduling, so this module never queries activity tables), then deliver the rest once.

**Change emails (every minute, when enabled):**
1. Close pending rows already read on the web, delivered more than 24 hours ago, or delivered before `CHANGE_EMAIL_SINCE`.
2. Stop at the cap of 60 emails per rolling 24 hours (at most 20 per run).
3. Group pending rows by user and activity. A group is due 10 minutes after its oldest change; all its pending changes go in one email.
4. Work out the net result (`net_change.py`): per field the first old value and the last new value of the group; a field that ended where it started is dropped. If nothing is left, close the rows without mail (`email_done_at` set, `email_sent_at` empty). A cancellation in the group replaces the list: the email is only about the cancellation.
5. Check again: activity not ended, still `planned`/`registered`, account active, address verified, not opted out. Otherwise close.
6. Count the attempt and commit, then send, then record the result. A temporary failure is retried after 5 minutes, 3 attempts in all; a permanent one closes at once.

## 8. Error handling and edge cases
- Scanned PDF → manual transcription into `<ver>_source.md`.
- Qualitative rules → points `null` (M5 shows "?").
- Σ max ≠ 100 → load with warning; report to the team (document wins).
- Identical conditions in one category → validator warning; M5 takes higher specificity, then lower `points_min`.
- New version while evaluations exist → old evaluations untouched.
- `notify` whose built `dedupe_key` already exists → ignored (no error); a payload missing an id its type needs → `ValidationError`.
- Activity deleted → notifications cascade.
- A crash or lost connection after the relay accepted a change email can send it twice.
- The daily cap counts change emails only; account mail shares the same provider quota.
- One failing change email is logged by exception class and does not stop the others. Logs hold no addresses or message text.
- A canceller who also tracks the activity is notified, and can be emailed.
- A change that a later change undid (09:00 → 08:00, then 08:00 → 09:00) is not mailed; the rows are closed and do not count towards the daily cap. Values are compared as JSON with every aware datetime as the same UTC instant, so `+07:00` and `Z` are equal.
- A row without `payload.changes`, or with a payload that cannot be read, keeps its own text in the email (it is never dropped for that reason).
- Only date-like values (start, end, deadline) are written as "đổi từ X sang Y"; any other field says that it changed and points to the activity page.
- The Google Calendar hint is neutral, because a stored row does not say whether the student's event syncs itself.
- If the student read only some of the pending rows on the web, the email covers the unread ones, relative to what they had already seen.

## 9. Testing requirements
- Unit: YAML validation errors, alias mapping ("Tiêu chí III", "tc3", "mục 3"), `check_explicit_claims`, test-fixture guard.
- Integration: load TEST → activate → active; second version → event; old readable.
- Notifications with frozen clock: due vs not due; start-up catch-up delivers once; ended activity reminders cancelled; dedupe; mark read; ownership (404 for other users).
- Change emails: `tests/unit/notifications/test_change_email.py` (SQLite, fake relay), `tests/unit/notifications/test_net_change.py` (pure: net result and text), `tests/unit/core/test_change_email_pg.py` (PostgreSQL).
- Manual: rule review checklist (one row per rule, both reviewers tick).

## 10. Files / components
`app/modules/drl/{regulation,regulation_loader,retrieval}.py`, `app/models/regulation.py`, `scripts/{load_regulation,draft_regulation,warm_replay_cache}.py`, `prompts/regulation_draft/v1.md`, `data/regulation/{TEST_fixture.yaml,hcmus_drl_<ver>.yaml,<ver>_source.md}`, `app/modules/notifications/{service,delivery,web,jobs,mail,net_change}.py`, `data/config/notification_email.yaml`, `app/models/notifications.py`, templates `drl/regulation.html`, `notifications/list.html`, `components/bell.html`, tests.

## 11. Acceptance criteria
- TEST fixture loadable by Day 2; official YAML active by Day 6, signed off by M4 + M5 (DRL-01).
- `map_category_alias` resolves ≥ 95% of explicit category mentions in the golden set.
- Banner shown whenever a test fixture is active.
- TRK-03 delivery part: reminders at due time with a test clock; overdue delivered once on start; no duplicates.
- Change emails: an unread change is mailed once after 10 minutes, a read one never; pending changes of one activity share one email that shows the net change per field; changes that cancel out send nothing; nothing is sent while the flag is empty; at most 60 per 24 hours.
- (P1) correct article in top-3 for 10 hand-written queries.

## 12. AI coding assistant handoff
**Your task:** implement the regulation loader, alias mapping, explicit-claims check, `/regulation` page and the notifications service/pages; help draft (not finalize) the YAML.
**You may modify:** files in §10 and their tests; `data/regulation/**`.
**You must not modify:** `evaluation.py`, `scores.py`, `gain.py` (M5), reminder timing rules (M8), contracts, schema.
**Hard rule:** never write category names, maxima or points that are not in the official document. When an AI drafts YAML, every value carries `# VERIFY` until a human checks it. Never activate a test fixture for the demo.
**Definition of done:** §11 passes; review checklist attached to the PR that loads the official version.
