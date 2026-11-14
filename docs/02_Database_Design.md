# 02 — Database Design

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (ĐRL activity assistant for HCMUS students, localhost) |
| Document owner | M1 (Tech Lead); each table has a module owner (§2) |
| Database | PostgreSQL 16 with `vector`, `pgcrypto`, `pg_trgm` extensions |
| ORM / migrations | SQLAlchemy 2.0 (typed `Mapped[...]`), Alembic |
| Status | **v1.3** (2026-11-14). The initial migration on Day 3 creates **all tables below** (P1 tables included, unused until enabled). v1.3 adds `raw_announcements.extraction_prompt_version`, `score_entries.stage` and `overall_basis` in the view `activity_drl_filter` |

> **Summary.** Every table, column, constraint and index. ORM models live in `app/models/<module>.py`. A module writes (and normally reads) only its own tables; others use its service functions (doc 03). Timestamps are `timestamptz` in UTC. Primary keys are UUIDs generated in Python unless noted. v1.2 changes: no roles, no review queue, no chat, no monitoring sources, no audit log; new `verification_tasks`, `activity_feedback`, `calendar_connections`, `calendar_busy_intervals`; activities carry per-field value sources.

---

## 1. Conventions

| Rule | Detail |
|---|---|
| Naming | `snake_case`, plural tables, FK columns `<entity>_id` |
| PK | `id uuid primary key` (composite where stated) |
| Timestamps | `created_at timestamptz not null default now()`; `updated_at` on mutable rows |
| Enums | `text` + `CHECK (col IN (...))` generated from the `StrEnum` in `app/contracts/enums.py` |
| JSON | `jsonb`, validated by a Pydantic model before write |
| Arrays | `text[]` / `uuid[]` for small lists |
| Deletion | Real deletes with cascades; append-only tables never updated except listed flags |
| Append-only | `raw_announcements` (except `status`, `outcome`, `extraction_prompt_version`), `extraction_runs`, `activity_revisions`, `drl_evaluations` (except `is_current`), `drl_award_options`, `llm_call_logs` |
| Points | `numeric(5,2)` |
| Vectors | `vector(768)` with HNSW index (`vector_cosine_ops`) |

---

## 2. Table ownership

| Owner | Tables |
|---|---|
| M1 Platform | `users`, `llm_call_logs`, `llm_cache` |
| M9 Ingestion & verification | `raw_announcements`, `verification_tasks`, `activity_feedback` |
| M2 Extraction | `extraction_runs` |
| M6 Catalog | `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions` |
| M4 Regulation & notifications | `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages` (P1), `notifications` |
| M5 Evaluation & scores | `drl_evaluations`, `drl_award_options`, `score_entries`, `term_targets`, view `activity_drl_filter` |
| M7 Recommendation & calendar | `hidden_activities`, `calendar_connections`, `calendar_busy_intervals` |
| M8 Profile, schedule, tracker | `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence` |

---

## 3. Entity-relationship diagram

```mermaid
erDiagram
  users ||--o| student_profiles : has
  users ||--o{ busy_slots : has
  users ||--o| calendar_connections : connects
  calendar_connections ||--o{ calendar_busy_intervals : imports
  users ||--o{ score_entries : owns
  users ||--o{ term_targets : sets
  users ||--o{ participations : tracks
  users ||--o{ notifications : receives
  users ||--o{ hidden_activities : hides
  users ||--o{ raw_announcements : submits
  users ||--o{ verification_tasks : answers
  users ||--o{ activity_feedback : gives
  terms ||--o{ busy_slots : in
  terms ||--o{ score_entries : in
  raw_announcements ||--o{ extraction_runs : processed_by
  activities ||--o{ activity_sessions : has
  activities ||--o{ activity_source_links : supported_by
  raw_announcements ||--o{ activity_source_links : links
  activities ||--o{ activity_revisions : history
  activities ||--o{ verification_tasks : about
  activities ||--o{ activity_feedback : receives
  regulation_versions ||--o{ drl_categories : defines
  regulation_versions ||--o{ drl_rules : defines
  activities ||--o{ drl_evaluations : evaluated
  drl_evaluations ||--o{ drl_award_options : contains
  drl_rules ||--o{ drl_award_options : cited_by
  activities ||--o{ participations : tracked
  participations ||--o{ evidence : has
  participations ||--o{ score_entries : generates
  activities ||--o{ notifications : about
```

---

## 4. Tables

### 4.1 Platform (M1)

**users**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| email | text | not null, unique, lowercase |
| password_hash | text | not null (Argon2) |
| display_name | text | null |
| is_active | boolean | default true |
| failed_login_count | int | default 0 |
| locked_until | timestamptz | null |
| created_at, updated_at | timestamptz | |

No role column: every user is a student (spec §6.1).

**llm_call_logs** (append-only)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| purpose | text | `extraction`, `drl_tagger`, `embedding`, `regulation_draft`; P1: `poster`, `timetable`, `change_summary` |
| model_id | text | not null |
| prompt_version | text | null for embeddings |
| input_hash | text | SHA-256 of the full request |
| cache_hit | boolean | not null |
| input_tokens, output_tokens | int | null |
| latency_ms | int | |
| status | text | CHECK in (`ok`,`invalid_output`,`error`,`timeout`,`rate_limited`) |
| error | text | null; never prompt text |
| user_id | uuid | null; set **only** for `timetable` (P1 rate limiting) |
| created_at | timestamptz | index |

**llm_cache**

| Column | Type | Notes |
|---|---|---|
| cache_key | text | PK = SHA-256(purpose + model + prompt_version + normalized input) |
| purpose, model_id, prompt_version | text | |
| response_json | jsonb | parsed output |
| created_at | timestamptz | |

`timetable` is never cached.

### 4.2 Ingestion & verification (M9)

**raw_announcements** (append-only except `status`, `outcome`, `extraction_prompt_version`)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| input_type | text | CHECK in (`text`,`url`,`poster`) |
| submitted_by | uuid | FK users SET NULL |
| url | text | null; canonicalized |
| raw_text | text | normalized text; null if fetch failed |
| content_hash | text | SHA-256 of `raw_text`; index |
| reference_date | date | publish date if found, else submission date (local) |
| extraction_prompt_version | text | null; `ExtractionResult.prompt_version` of the last run, e.g. `extraction/v3` (v1.3) |
| fetch_status | text | CHECK in (`not_applicable`,`ok`,`failed`,`unsupported`,`blocked`) |
| fetch_error | text | null |
| status | text | CHECK in (`received`,`processing`,`done`,`failed`) |
| outcome | jsonb | list of `PipelineOutcome` |
| created_at | timestamptz | |

Indexes: `(content_hash)`, `(submitted_by, created_at desc)`, `(url)`.

**verification_tasks**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| type | text | CHECK in (`uncertain_fields`,`possible_duplicate`,`conflicting_update`,`report_resolution`) |
| user_id | uuid | FK users CASCADE — who must answer (the submitter) |
| activity_id | uuid | FK activities CASCADE, index |
| candidate_activity_id | uuid | FK activities CASCADE, null (possible duplicate) |
| raw_announcement_id | uuid | FK raw_announcements SET NULL, null |
| payload | jsonb | `VerificationPayload` (doc 03 §3.5) |
| status | text | CHECK in (`open`,`answered`,`expired`); index |
| answer | jsonb | null; what the user chose |
| created_at | timestamptz | |
| answered_at | timestamptz | null |
| expires_at | timestamptz | not null (created + 14 days, `data/config/verification.yaml`) |

Partial unique index: one `open` task per `(user_id, type, activity_id)`. Index `(user_id, status)`.

**activity_feedback**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK users CASCADE |
| activity_id | uuid | FK activities CASCADE, index |
| kind | text | CHECK in (`wrong`,`correct`) |
| field | text | `ActivityField` value listed in `data/vocab/report_fields.yaml`; `all` for `correct` feedback |
| suggested_value | text | null; ≤ 300 chars |
| status | text | CHECK in (`open`,`applied`,`kept`) default `open` |
| created_at | timestamptz | |
| UNIQUE | | (user_id, activity_id, field, kind) |

The submitter's own feedback on their activity is rejected by the service.

### 4.3 Extraction (M2)

**extraction_runs** (append-only)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| raw_announcement_id | uuid | FK CASCADE, index |
| model_id, prompt_version | text | e.g. `extraction/v3` |
| status | text | CHECK in (`ok`,`not_activity`,`invalid`,`failed`) |
| output_json | jsonb | validated `ExtractionOutputLLM` |
| normalized_json | jsonb | list of `NormalizedActivity` |
| warnings | jsonb | list of `FieldWarning` |
| latency_ms | int | |
| created_at | timestamptz | |

### 4.4 Catalog (M6)

**activities**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| title | text | not null |
| summary, organizer | text | null |
| format | text | null, CHECK in (`offline`,`online`,`hybrid`) |
| location_text, campus_code, online_platform | text | null |
| start_at | timestamptz | null |
| start_has_time | boolean | default false |
| end_at | timestamptz | null |
| attendance_requirement | text | default `unknown`, CHECK in (`all_sessions`,`any_one_session`,`specific_sessions`,`unknown`) |
| registration_url | text | null |
| registration_deadline | timestamptz | null |
| eligibility | jsonb | `EligibilityConstraints`, default `{}` |
| roles_offered | text[] | default `{}` |
| required_evidence | text | null |
| tags | text[] | interest tags, default `{}` |
| explicit_drl | jsonb | list of `ExplicitDRLClaim`, default `[]` |
| status | text | CHECK in (`draft`,`pending_confirmation`,`published`,`rejected`,`cancelled`); index |
| reject_reason | text | null: `not_activity`, `expired`, `merged` |
| merged_into_id | uuid | FK activities SET NULL, null |
| confidence_level | text | CHECK in (`high`,`medium`,`low`) |
| missing_fields | text[] | |
| warnings | jsonb | list of `FieldWarning` |
| uncertain_fields | jsonb | list of `UncertainField` (open ones only; cleared on confirmation) |
| year_inferred | boolean | default false |
| field_evidence | jsonb | `{field: verbatim excerpt}` |
| field_sources | jsonb | `{ActivityField: "ai" | "user"}` |
| confirmed_by | uuid | FK users SET NULL, null |
| confirmed_at | timestamptz | null |
| embedding | vector(768) | null; HNSW cosine index |
| canonical_url | text | null; index |
| created_by | uuid | FK users SET NULL (the submitter) |
| last_retrieved_at | timestamptz | null |
| created_at, updated_at | timestamptz | |

Indexes: `(status, start_at)`, `(created_by, status)`, `(canonical_url)`, GIN `tags`, HNSW `embedding`, trigram on `title`.

**activity_sessions**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| activity_id | uuid | FK CASCADE, index |
| label | text | null |
| start_at | timestamptz | null |
| start_has_time | boolean | default false |
| end_at | timestamptz | null |
| location_text, campus_code | text | null |
| position | int | order |

**activity_source_links**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| activity_id | uuid | FK CASCADE |
| raw_announcement_id | uuid | FK CASCADE |
| url | text | null |
| first_seen_at, last_seen_at | timestamptz | |
| UNIQUE | | (activity_id, raw_announcement_id) |

**activity_revisions** (append-only)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| activity_id | uuid | FK CASCADE, index |
| changes | jsonb | list of `{field, old, new}` |
| value_source | text | CHECK in (`ai`,`user`) |
| is_significant, drl_relevant | boolean | not null |
| change_summary | text | null (template in P0; LLM sentence in P1) |
| source_raw_announcement_id | uuid | FK SET NULL |
| changed_by | uuid | FK users SET NULL; null = system |
| reason | text | CHECK in (`merge`,`refetch`,`user_confirmation`,`conflict_resolution`,`report_correction`,`submitter_edit`,`cancellation`) |
| created_at | timestamptz | |

### 4.5 Regulation & notifications (M4)

**regulation_versions**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| code | text | unique, e.g. `HCMUS-DRL-2025`, `TEST-FIXTURE-0` |
| name | text | |
| is_test_fixture | boolean | not null |
| document_reference | text | decision number / date / file name |
| term_scope | text | CHECK in (`semester`,`school_year`) |
| effective_from | date | |
| effective_to | date | null |
| status | text | CHECK in (`draft`,`active`,`archived`) |
| approved_by | text | the two reviewers |
| file_sha256 | text | |
| activated_at | timestamptz | null |
| created_at | timestamptz | |

Partial unique index: one `active` row.

**drl_categories**: `id`, `regulation_version_id` (FK CASCADE), `code` (UNIQUE per version), `name`, `max_points numeric(5,2)`, `aliases text[]`, `position`.

**drl_rules**: `id`, `regulation_version_id` (FK CASCADE), `category_id` (FK CASCADE), `code` (UNIQUE per version), `description`, `conditions jsonb` (`RuleConditions`), `points_min`, `points_max` (null = qualitative), `per_term_cap`, `citation` (not null), `source_text` (verbatim), `specificity int`.

**regulation_passages** (P1, DRL-04): `id`, `regulation_version_id`, `rule_id` (FK SET NULL), `heading`, `text` (≤ 1,200 chars), `embedding vector(768)` (HNSW).

**notifications**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK users CASCADE |
| activity_id | uuid | FK activities CASCADE, null |
| type | text | CHECK in (`reminder_deadline`,`reminder_start`,`activity_changed`,`time_unknown`,`verification_needed`,`report_received`) |
| title_vi, message_vi | text | not null |
| payload | jsonb | `NotificationPayload` |
| dedupe_key | text | unique; built by the notifications service from type + payload ids (v1.3) |
| due_at | timestamptz | when it should appear |
| delivered_at | timestamptz | null until delivered |
| read_at | timestamptz | null |
| cancelled | boolean | default false |
| created_at | timestamptz | |

Indexes: `(user_id, delivered_at desc)`, `(due_at) WHERE delivered_at IS NULL AND NOT cancelled`.

### 4.6 ĐRL evaluation & scores (M5)

**drl_evaluations** (append-only except `is_current`): `id`, `activity_id` (FK CASCADE, index), `regulation_version_id` (FK RESTRICT), `evaluator_version` (e.g. `rules-1.2+tagger/v2`), `drl_features text[]`, `organizer_level` (`university`,`faculty`,`class`,`external`,`unknown`), `overall_basis` (`explicit`,`estimated`,`mixed`,`unknown`), `is_current`, `created_at`. Partial unique: one current per activity.

**drl_award_options** (append-only)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| evaluation_id | uuid | FK CASCADE, index |
| category_id | uuid | FK RESTRICT, null for unknown |
| basis | text | CHECK in (`explicit`,`estimated`,`unknown`) |
| points_min, points_max | numeric(5,2) | null |
| role_condition | text | null |
| combination_group | int | same group = alternatives; different groups = additive |
| confidence | text | CHECK in (`high`,`medium`,`low`) |
| rule_id | uuid | FK RESTRICT, null |
| explanation | text | not null (Vietnamese) |
| evidence_excerpt | text | null |
| CHECK | | `basis <> 'estimated' OR rule_id IS NOT NULL` |

**score_entries**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK CASCADE, index |
| term_id | uuid | FK terms RESTRICT |
| category_code | text | |
| regulation_version_id | uuid | FK RESTRICT |
| source_type | text | CHECK in (`self_reported`,`system_estimated`,`official`) |
| points | numeric(5,2) | not null, CHECK ≥ 0 (estimated: minimum) |
| points_max | numeric(5,2) | null; estimated ranges only |
| participation_id | uuid | FK participations CASCADE, null |
| award_option_id | uuid | FK SET NULL, null |
| superseded | boolean | default false |
| stage | text | null; CHECK in (`planned`,`attended`); set only for `system_estimated` (v1.3) |
| note | text | null |
| created_at, updated_at | timestamptz | |

Index `(user_id, term_id, category_code)`; unique `(participation_id, award_option_id) WHERE source_type='system_estimated'` (idempotent `sync_participation_scores`).

**term_targets**: PK `(user_id, term_id)`, `target_total numeric(5,2)` default 80 CHECK 0–100, `per_category jsonb`, `updated_at`.

**View `activity_drl_filter`** (owned by M5; M6 may read it for catalog filters and the `overall_basis` badge):

```sql
CREATE VIEW activity_drl_filter AS
SELECT e.activity_id, e.overall_basis, c.code AS category_code, o.basis
FROM drl_evaluations e
JOIN drl_award_options o ON o.evaluation_id = e.id
LEFT JOIN drl_categories c ON c.id = o.category_id
WHERE e.is_current;
```

### 4.7 Recommendation & Google Calendar (M7)

**hidden_activities**: PK `(user_id, activity_id)`, both FK CASCADE, `created_at`.

**calendar_connections**

| Column | Type | Notes |
|---|---|---|
| user_id | uuid | PK, FK users CASCADE |
| provider | text | CHECK in (`google`) |
| encrypted_refresh_token | bytea | Fernet ciphertext; key `CALENDAR_TOKEN_KEY` |
| scopes | text[] | granted scopes |
| calendar_ids | text[] | selected calendars; the primary calendar stored as the literal `primary` |
| status | text | CHECK in (`active`,`expired`,`revoked`) |
| last_synced_at | timestamptz | null |
| last_error | text | null; short code only |
| connected_at, updated_at | timestamptz | |

**calendar_busy_intervals**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK calendar_connections(user_id) CASCADE, index |
| calendar_id | text | |
| start_at, end_at | timestamptz | CHECK start < end |
| imported_at | timestamptz | |

No titles, descriptions, attendees or locations are ever stored. Each sync deletes and re-inserts the user's intervals in one transaction.

### 4.8 Profile, schedule, tracker (M8)

**terms**: `id`, `code` (unique, e.g. `2026-2027-HK1`), `name`, `start_date`, `end_date`, `is_current` (partial unique true).

**student_profiles**: `user_id` (PK, FK CASCADE), `faculty_code`, `cohort`, `preferred_campus_codes text[]`, `preferred_formats text[]`, `interest_tags text[]`, `current_term_id` (FK SET NULL), `onboarding_completed boolean`, `updated_at`.

**busy_slots**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK CASCADE, index |
| term_id | uuid | FK CASCADE |
| kind | text | CHECK in (`weekly`,`one_off`) |
| weekday | smallint | 0=Mon…6=Sun (weekly) |
| start_time, end_time | time | weekly; CHECK start < end |
| start_at, end_at | timestamptz | one-off; CHECK start < end |
| label | text | null |
| source | text | CHECK in (`manual`,`timetable_import`) |

**participations**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK CASCADE |
| activity_id | uuid | FK CASCADE |
| term_id | uuid | FK RESTRICT |
| status | text | CHECK in (`interested`,`planned`,`registered`,`attended`,`confirmed`,`not_awarded`,`withdrawn`,`missed`) |
| role | text | default `participant` |
| selected_session_ids | uuid[] | default `{}` |
| evaluation_id_at_planning | uuid | FK drl_evaluations SET NULL |
| has_evidence | boolean | default false |
| status_history | jsonb | list of `{status, at}` |
| note | text | null |
| created_at, updated_at | timestamptz | |
| UNIQUE | | (user_id, activity_id) |

**evidence**: `id`, `participation_id` (FK CASCADE), `owner_id` (FK CASCADE), `kind` (`note`,`link`,`file`), `text_or_url`, `storage_key` (P1), `mime_type`, `size_bytes` (≤ 5 MB), `sha256`, `created_at`.

---

## 5. Key invariants

| ID | Invariant | Enforcement |
|---|---|---|
| INV-1 | One active regulation version | Partial unique index |
| INV-2 | One current evaluation per activity | Partial unique index |
| INV-3 | No estimated award without a rule | CHECK |
| INV-4 | One participation per user per activity | UNIQUE |
| INV-5 | Points ≥ 0; self-reported/official ≤ category max | CHECK + M5 service |
| INV-6 | Append-only tables not updated except listed flags | Review + repositories without update methods |
| INV-7 | No duplicate notifications | UNIQUE `dedupe_key` |
| INV-8 | Valid busy ranges | CHECK |
| INV-9 | A test regulation cannot be active when `APP_ENV=demo` unless `ALLOW_TEST_REGULATION=true` | Loader (M4) + UI banner |
| INV-10 | A `pending_confirmation` activity is visible only to `created_by` | M6 service + authz test |
| INV-11 | A `user`-sourced field is changed only by a user action or a same-URL re-fetch | M6 merge policy + unit tests |
| INV-12 | One open verification task per (user, type, activity); one feedback per (user, activity, field, kind) | Partial unique / UNIQUE |
| INV-13 | No calendar event titles or details in the database | Schema has no such columns; test |

---

## 6. Account deletion

`scripts/delete_user.py <email>` (run by the maintainer): revoke the Google token if connected, then `DELETE users` cascades to profile, busy slots, calendar connection and intervals, scores, targets, participations, evidence (files removed first), notifications, hidden activities, verification tasks and feedback. `raw_announcements.submitted_by`, `activities.created_by`, `activities.confirmed_by` and `activity_revisions.changed_by` become NULL (public content kept, de-linked). Open report tasks of a deleted submitter fall back to the rule in M09 §7.

---

## 7. Migrations

| Rule | Detail |
|---|---|
| Initial | Day 3 by M1: all tables, extensions, indexes, CHECKs, the view |
| Later | One revision per PR, `YYYYMMDD_<module>_<change>`; table owner writes, M1 reviews and merges |
| Breaking | After Day 7 only with M1 + affected owners' approval |
| Local reset | `make db-reset` → drop, upgrade head, load TEST regulation, seed demo base |

---

## 8. Seed and reference data

| File | Content | Used by |
|---|---|---|
| `data/vocab/campuses.yaml` | `nvc` (Nguyễn Văn Cừ), `linh_trung` (Linh Trung), `online`, `other` + aliases | M2, M8 |
| `data/vocab/faculties.yaml` | HCMUS faculty codes, names, aliases | M2, M7, M8 |
| `data/vocab/activity_tags.yaml` | Interest tags + Vietnamese labels | M2, M7, M8 |
| `data/vocab/report_fields.yaml` | `ActivityField` values users can report | M9 |
| `data/vocab/activity_fields.yaml` | Vietnamese label for every `ActivityField` (v1.3) | M1; all templates, M9 forms |
| `data/regulation/TEST_fixture.yaml` | Clearly fake regulation | M4 |
| `data/regulation/hcmus_drl_<ver>.yaml` | Official encoding | M4 after two-person review |
| `scripts/seed_demo.py` | Current term, demo accounts (`sv1`…`sv4`), ~30 real activities from the golden set | M3 + M4 |

---

## 9. Example queries

Duplicate candidates (M6): published activities + the same submitter's pending ones.

```sql
SELECT id, title, start_at, organizer, campus_code, canonical_url,
       1 - (embedding <=> :vec) AS cosine
FROM activities
WHERE (status = 'published' OR (status = 'pending_confirmation' AND created_by = :submitter))
  AND ( canonical_url = :url
     OR start_at BETWEEN :start - interval '7 days' AND :start + interval '7 days'
     OR (start_at IS NULL AND created_at > now() - interval '30 days') )
ORDER BY embedding <=> :vec
LIMIT 20;
```

Report threshold (M9):

```sql
SELECT field, count(DISTINCT user_id) AS n
FROM activity_feedback
WHERE activity_id = :id AND kind = 'wrong' AND status = 'open'
GROUP BY field HAVING count(DISTINCT user_id) >= 2;
```
