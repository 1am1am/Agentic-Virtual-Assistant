# 02 — Database Design

| Item | Value |
|---|---|
| Project | CampusQuest Assistant (ĐRL activity assistant for HCMUS students, localhost) |
| Document owner | M1 (Tech Lead); each table has a module owner (§2) |
| Database | PostgreSQL 16 with `vector`, `pgcrypto`, `pg_trgm` extensions |
| ORM / migrations | SQLAlchemy 2.x (pinned 2.1.8; typed `Mapped[...]`), Alembic |
| Status | **v1.3** (2026-11-14). Migration `0001` creates the original tables (including P1 tables). Later migrations `0002`–`0008` add roles, account security, moderation, postponement, Discord support and the Plan 4B Facebook ingest (`raw_media`, queue columns). `0011` adds the change-email columns (§4.1, §4.5). v1.3 adds `raw_announcements.extraction_prompt_version`, `score_entries.stage` and `overall_basis` in the view `activity_drl_filter`. T1.3 (2026-11-17) implemented the models and migration `0001`; the decisions taken where this document was silent are in §10 |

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
| Constraint names | One naming convention (`app/models/base.py`): `pk_<table>`, `fk_<table>_<columns>_<target>`, `uq_<table>_<columns>`, `ix_<table>_<columns>`, `ck_<table>_<name>`; a generated name over 63 characters is shortened with a hash suffix |
| Foreign keys | Every foreign key states its `ON DELETE` rule; where this document gave none, §10 lists the rule chosen |
| `updated_at` | Set by the ORM (`onupdate`), without a trigger: a raw SQL `UPDATE` does not change it |

---

## 2. Table ownership

| Owner | Tables |
|---|---|
| M1 Platform | `users`, `auth_sessions`, `auth_challenges`, `auth_rate_limits`, `llm_call_logs`, `llm_cache` |
| M9 Ingestion & verification | `raw_announcements`, `raw_media`, `verification_tasks`, `activity_feedback` |
| M2 Extraction | `extraction_runs` |
| M6 Catalog | `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions` |
| M4 Regulation & notifications | `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages` (P1), `notifications` |
| M5 Evaluation & scores | `drl_evaluations`, `drl_award_options`, `score_entries`, `term_targets`, view `activity_drl_filter` |
| M7 Recommendation & calendar | `hidden_activities`, `calendar_connections`, `calendar_busy_intervals`, `calendar_event_links` |
| M8 Profile, schedule, tracker | `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence` |
| Discord MVP | `discord_feed_entries`, `discord_oauth_requests`, `discord_links`, `discord_dm_jobs` |

---

## 3. Entity-relationship diagram

```mermaid
erDiagram
  users ||--o| student_profiles : has
  users ||--o{ busy_slots : has
  users ||--o| calendar_connections : connects
  calendar_connections ||--o{ calendar_busy_intervals : imports
  calendar_connections ||--o{ calendar_event_links : writes
  users ||--o{ score_entries : owns
  users ||--o{ term_targets : sets
  users ||--o{ participations : tracks
  users ||--o{ notifications : receives
  users ||--o{ auth_sessions : has
  users ||--o{ auth_challenges : owns
  users ||--o| discord_links : links
  users ||--o| discord_oauth_requests : authorizes
  discord_links ||--o{ discord_dm_jobs : queues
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
| email | text | not null, unique, lowercase (CHECK `email = lower(email)`) |
| password_hash | text | not null (Argon2) |
| display_name | text | null |
| is_active | boolean | default true |
| failed_login_count | int | default 0 |
| locked_until | timestamptz | null |
| role | text | `user` (default) or `admin`, checked by 0002 |
| email_verified_at | timestamptz | null until mailbox verification |
| password_changed_at | timestamptz | null on legacy rows until the password is set |
| email_change_notices | boolean | not null, default true; opt-out of change emails (0011) |
| created_at, updated_at | timestamptz | |

**auth_sessions**

`digest` is a SHA-256 primary key for a random handle. `user_id` references users with
ON DELETE CASCADE. `role` records the role at login and `expires_at` is indexed.

**auth_challenges**

`digest` is a SHA-256 primary key. `purpose` distinguishes signup, password reset
and verification. Signup stores the canonical email until expiry. Other purposes
reference the owning user with ON DELETE CASCADE. One current proof per purpose and
target. `expires_at` is indexed.

**auth_rate_limits**

`bucket` is a keyed digest, `hits` is a positive count and `expires_at` is indexed.
The application periodically purges expired authentication state.

**llm_call_logs** (append-only)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| purpose | text | `extraction`, `drl_tagger`, `embedding`, `regulation_draft`; P1: `poster`, `timetable`, `change_summary` |
| model_id | text | not null |
| prompt_version | text | null for embeddings |
| input_hash | text | SHA-256 of purpose + model + prompt version + normalized request (system text, user text, converted schema, temperature): the same value as the cache key of the call. For an embedding request: of the cache keys of its texts |
| cache_hit | boolean | not null |
| input_tokens, output_tokens | int | null |
| latency_ms | int | |
| status | text | CHECK in (`ok`,`invalid_output`,`error`,`timeout`,`rate_limited`) |
| error | text | null; only the exception class and HTTP code (e.g. `ClientError (429)`), at most 200 characters; never a provider message or prompt text |
| user_id | uuid | null; set **only** for `timetable` (P1 rate limiting): CHECK `user_id IS NULL OR purpose = 'timetable'`; FK users SET NULL (the log row stays when the user is deleted) |
| created_at | timestamptz | index |

**llm_cache**

| Column | Type | Notes |
|---|---|---|
| cache_key | text | PK = SHA-256(purpose + model + prompt_version + normalized input), joined with the separator `\x1f`. The normalized input covers system text, user text, the converted schema and the temperature (NFC, `\n` line endings, stripped). Embeddings: one row per text; the input is task + 768 dims + text |
| purpose, model_id, prompt_version | text | |
| response_json | jsonb | the validated output as JSON: an object (structured output), a JSON string (text) or an array of 768 floats (embedding) |
| created_at | timestamptz | |

`timetable` is never cached (CHECK `purpose <> 'timetable'`). The first write of a key wins (`ON CONFLICT DO NOTHING`); a row is never updated. Cache and log writes are best effort: a database error is logged (exception class only) and the LLM call continues (T1.6).

### 4.2 Ingestion & verification (M9)

**raw_announcements** (append-only except `status`, `outcome`, `extraction_prompt_version`; for pushed rows (`source` set) also `claimed_at`, `attempts`, and `raw_text`/`content_hash` written once by the queue: Plan 4B CR)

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
| source | text | null; CHECK in (`facebook`): post pushed by the crawler (Plan 4B) |
| source_post_id | text | null; set exactly when `source` is set (CHECK) |
| source_page_id | text | null; independent-source key for moderation (Plan 4A) |
| claimed_at | timestamptz | null; set while a `process-ingest-queue` run holds the row |
| attempts | int | not null default 0, CHECK ≥ 0; queue claims so far |

Indexes: `(content_hash)`, `(submitted_by, created_at desc)`, `(url)`; unique `uq_raw_announcements_source_post (source, source_post_id) WHERE source IS NOT NULL`; `ix_raw_announcements_source_queue (status, created_at) WHERE source IS NOT NULL AND status IN ('received','processing')`.

**raw_media** (Plan 4B; time-limited exception to IO-57: rows are deleted when their raw announcement leaves the queue)

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| raw_announcement_id | uuid | FK raw_announcements CASCADE |
| position | int | 0–3 (CHECK), unique with `raw_announcement_id` |
| mime | text | CHECK in (`image/jpeg`,`image/png`,`image/webp`) |
| sha256 | text | SHA-256 announced by the crawler and checked on receipt |
| data | bytea | the image, ≤ 4 MiB per post in total |
| created_at | timestamptz | |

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

Partial unique index `uq_verification_tasks_one_open` (`WHERE status = 'open'`) on `(user_id, type, activity_id, coalesce(payload ->> 'report_field', ''))`: one `open` task per user, type and activity, except that a `report_resolution` task exists once per reported field (M09 §7 creates one per field). The index depends on the JSON key `report_field` of `VerificationPayload`; a test pins it. Index `(user_id, status)`.

**activity_feedback**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK users CASCADE |
| activity_id | uuid | FK activities CASCADE, index |
| kind | text | CHECK in (`wrong`,`correct`) |
| field | text | `ActivityField` value listed in `data/vocab/report_fields.yaml`; `all` for `correct` feedback. CHECK: any `ActivityField` value or `all` (the narrower list is enforced by M9) |
| suggested_value | text | null; CHECK ≤ 300 chars |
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
| status | text | CHECK in (`draft`,`pending_confirmation`,`pending_review`,`published`,`rejected`,`cancelled`); index |
| schedule_postponed | boolean | default false; true when activity is postponed awaiting a new schedule (old `start_at`/`end_at`/`sessions` kept for reference) |
| reject_reason | text | null: `not_activity`, `expired`, `merged`, `admin_rejected` |
| merged_into_id | uuid | FK activities SET NULL, null |
| confidence_level | text | CHECK in (`high`,`medium`,`low`) |
| missing_fields | text[] | |
| warnings | jsonb | list of `FieldWarning` |
| uncertain_fields | jsonb | list of `UncertainField` (open ones only; cleared on confirmation) |
| year_inferred | boolean | default false |
| field_evidence | jsonb | `{field: verbatim excerpt}` |
| field_sources | jsonb | `{ActivityField: "ai" \| "user"}` |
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
| reason | text | CHECK in (`merge`,`refetch`,`user_confirmation`,`conflict_resolution`,`report_correction`,`submitter_edit`,`cancellation`,`admin_moderation`) |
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
| type | text | CHECK in (`reminder_deadline`,`reminder_start`,`activity_changed`,`time_unknown`,`verification_needed`,`report_received`,`moderation_decision`) |
| title_vi, message_vi | text | not null |
| payload | jsonb | `NotificationPayload` |
| dedupe_key | text | unique; built by the notifications service from type + payload ids (v1.3) |
| due_at | timestamptz | when it should appear |
| delivered_at | timestamptz | null until delivered |
| read_at | timestamptz | null |
| cancelled | boolean | default false |
| email_attempts | int | not null, default 0; send attempts of the change email (0011) |
| email_next_at | timestamptz | null; no new attempt before this time (0011) |
| email_sent_at | timestamptz | null; the mail relay accepted the message (0011) |
| email_done_at | timestamptz | null = still to decide; set = never looked at again (0011) |
| created_at | timestamptz | |

Indexes: `(user_id, delivered_at desc)`, `(due_at) WHERE delivered_at IS NULL AND NOT cancelled`, `(delivered_at) WHERE type = 'activity_changed' AND email_done_at IS NULL AND NOT cancelled` (0011).

The `email_*` columns are used only for `activity_changed` rows. `email_done_at` without `email_sent_at` means the email was skipped or given up.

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

The four columns (`activity_id`, `overall_basis`, `category_code`, `basis`) are the contract with M6 (IO-04). The view is not part of `Base.metadata` (autogenerate and `create_all` ignore it). M5's `app/models/drl_eval.py` holds the SQL (`ACTIVITY_DRL_FILTER_VIEW_SQL`); M6's `app/models/catalog.py` describes it as its own read-only `Table` (`ACTIVITY_DRL_FILTER`), so M6 imports no M5 model (IO-02). Migration `0001` creates the view.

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
| event_sync_enabled | boolean | NOT NULL, default false (Plan 6: auto-sync of tracked activities) |
| app_calendar_id | varchar(255) | null; id of the CampusQuest calendar the app created |
| event_sync_error | varchar(64) | null; short code only |
| event_sync_pushed_at | timestamptz | null; last successful push |
| reminder_rules | jsonb | null = default reminders (Plan 7); up to 5 rules `{"kind":"before","minutes":n}` or `{"kind":"at","days_before":n,"time":"HH:MM"}` |

**calendar_busy_intervals**

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK calendar_connections(user_id) CASCADE, index |
| calendar_id | text | |
| start_at, end_at | timestamptz | CHECK start < end |
| imported_at | timestamptz | |

No titles, descriptions, attendees or locations are ever stored. Each sync deletes and re-inserts the user's intervals in one transaction.

**calendar_event_links** (Plan 6): one row = one event the app writes to the student's CampusQuest calendar (user x activity x session).

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| user_id | uuid | FK calendar_connections(user_id) CASCADE, index |
| activity_id | uuid | no FK (M6's table), index |
| session_key | varchar(36) | `str(session_id)` or `-` |
| google_event_id | varchar(64) | deterministic id, base32hex of sha256 |
| body | jsonb | null; the wanted event body built by the app; null when `pending_delete` |
| content_hash, pushed_hash | varchar(64) | null; hash of `body` / hash last pushed |
| state | varchar(16) | `pending_upsert`, `pending_delete`, `synced`, `user_deleted` |
| restore | boolean | NOT NULL, default false |
| attempts | integer | NOT NULL, default 0 |
| next_attempt_at | timestamptz | null = push now |
| last_error | varchar(32) | null; short code only |
| updated_at | timestamptz | |

UNIQUE `uq_calendar_event_link (user_id, activity_id, session_key)`; index `ix_calendar_event_links_pending (state, next_attempt_at)`. Only ids and the app-built event body are stored, never an event of the student's own (INV-13).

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
| weekday | smallint | 0=Mon…6=Sun (weekly); CHECK 0–6 |
| start_time, end_time | time | weekly; CHECK start < end |
| start_at, end_at | timestamptz | one-off; CHECK start < end |
| label | text | null |
| source | text | CHECK in (`manual`,`timetable_import`) |

Added CHECK `kind_fields`: a weekly slot has `weekday`, `start_time` and `end_time` and no `start_at`/`end_at`; a one-off slot is the reverse. A weekly slot may not run past midnight (M08 §8): `start_time < end_time`.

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

**evidence**: `id`, `participation_id` (FK CASCADE), `owner_id` (FK CASCADE), `kind` (`note`,`link`,`file`), `text_or_url`, `storage_key` (P1), `mime_type`, `size_bytes` (CHECK 0 to 5 MiB = 5,242,880 bytes), `sha256`, `created_at`.

### 4.9 Discord MVP

**discord_feed_entries**: One row per activity, guild and channel. Stores the card message ID, last rendered fingerprint, work generation, lease, retry status and create nonce. The activity ID is a reference without a database FK so the worker can withdraw a card after Catalog removes its source record.

**discord_oauth_requests**: One expiring request per user. Stores the digest of the one-time state or confirmation reference, a session binding digest and the verified Discord ID once identified. The user FK cascades on deletion. OAuth access and refresh tokens remain transient.

**discord_links**: CampusQuest user and Discord identity each have an independent global uniqueness constraint. The stored app and guild scope delivery and lookup. Stores the connection time, independent consent timestamps, latest test result and scan cursor. The user FK cascades on deletion.

**discord_dm_jobs**: One job per link and source key. Stores a notification reference or test request key, kind, expiry, retry state and lease. The dispatcher rebuilds content at send time. The link FK cascades on deletion. The M4 source must still exist and be delivered to the linked user for a personal notice to be sent.

`auth_rate_limits` in §4.1 is independent of `users`: opaque bucket keys have no user FK.

| Table | Columns | Keys, checks and indexes |
|---|---|---|
| `discord_feed_entries` | `id`, `guild_id`, `channel_id`, `activity_id`, `state`, `due_at`, `changed_at`, `attempts`, `first_create_at`, `lease_until`, `claim`, `generation`, `nonce`, `message_id`, `fingerprint`, `outcome` | PK `id`; unique index `uq_discord_feed_target_activity` on guild/channel/activity; `ix_discord_feed_due` on guild/channel/state/due time; state CHECK `queued`, `posted`, `needs_review`, `unavailable`. No activity FK. |
| `discord_oauth_requests` | `digest`, `user_id`, `session_digest`, `expires_at`, `verified_discord_id` | PK `digest`; unique user FK with CASCADE; `ix_discord_oauth_requests_expires_at` on expiry. |
| `discord_links` | `id`, `user_id`, `discord_user_id`, `app_id`, `guild_id`, `linked_at`, `changes_since`, `reminders_since`, `test_requested_at`, `test_result`, `test_result_at`, `scan_delivered_at`, `scan_notification_id`, `scanned_at` | PK `id`; independent global UNIQUE constraints on `user_id` and `discord_user_id`; user FK with CASCADE; `ix_discord_links_scan` on app/guild/scan time. |
| `discord_dm_jobs` | `id`, `link_id`, `source_key`, `kind`, `notification_id`, `state`, `outcome`, `due_at`, `expires_at`, `attempts`, `first_send_at`, `claim`, `lease_until` | PK `id`; link FK with CASCADE; UNIQUE on link/source key; kind CHECK `test`, `changes`, `reminders`; state CHECK `queued`, `sent`, `stopped`; `ix_discord_dm_jobs_due` on state/due time. No notification FK. |

---

## 5. Key invariants

| ID | Invariant | Enforcement |
|---|---|---|
| INV-1 | One active regulation version | Partial unique index |
| INV-2 | One current evaluation per activity | Partial unique index |
| INV-3 | No estimated award without a rule | CHECK |
| INV-4 | One participation per user per activity | UNIQUE |
| INV-5 | Points ≥ 0; self-reported/official ≤ category max | CHECK (`points >= 0`, ranges ordered) + M5 service (the maximum depends on another table, so it cannot be a CHECK) |
| INV-6 | Append-only tables not updated except listed flags | Review + repositories without update methods. The one database-side update: `ON DELETE SET NULL` of `llm_call_logs.user_id` |
| INV-7 | No duplicate notifications | UNIQUE `dedupe_key` |
| INV-8 | Valid busy ranges | CHECK |
| INV-9 | A test regulation cannot be active when `APP_ENV=demo` unless `ALLOW_TEST_REGULATION=true` | Loader (M4) + UI banner |
| INV-10 | A `pending_confirmation` activity is visible only to `created_by`; a `pending_review` activity is visible only to `created_by` and `admin` | M6 service + authz test |
| INV-11 | A `user`-sourced field is changed only by a user action or a same-URL re-fetch | M6 merge policy + unit tests |
| INV-12 | One open verification task per (user, type, activity), per reported field for `report_resolution` (§4.2); one feedback per (user, activity, field, kind) | Partial unique index with `coalesce(payload ->> 'report_field', '')` / UNIQUE |
| INV-13 | No calendar event titles or details of the user's own Google events in the database; Plan 6 stores only ids of events the app created in its own calendar (`calendar_event_links`, `calendar_connections.app_calendar_id`) | Schema has no title column for imported events; `test_calendar_autosync_journey.py` greps every text column |

---

## 6. Account deletion

`scripts/delete_user.py <email>` (run by the maintainer): revoke the Google token if connected, then `DELETE users` cascades to profile, busy slots, calendar connection and intervals, scores, targets, participations, evidence (files removed first), notifications, hidden activities, verification tasks, feedback, auth sessions, auth challenges, Discord OAuth requests and Discord links. Removing a Discord link in turn cascades to its DM jobs. `raw_announcements.submitted_by`, `activities.created_by`, `activities.confirmed_by`, `activity_revisions.changed_by` and `llm_call_logs.user_id` become NULL (public content and usage log kept, de-linked). Open report tasks of a deleted submitter fall back to the rule in M09 §7.

---

## 7. Migrations

| Rule | Detail |
|---|---|
| Initial | `0001` by M1 (T1.3): the original application tables (P1 included), the three extensions, indexes, CHECKs and the view. Written explicitly with literal names and CHECK lists; it does not import `app`. `downgrade` drops everything it created, the extensions included |
| Later | `0002` adds the user role, `0003` adds account security, `0004` adds moderation, `0005` adds the postponement flag, `0006` adds the Discord feed, `0007` adds Discord linking and DM delivery and `0011` adds the change-email opt-out and state. The table owner writes each migration and M1 reviews it. |
| Breaking | After Day 7 only with M1 + affected owners' approval |
| Local reset | `make db-reset` → drop, upgrade head, load TEST regulation, seed demo base |
| Enum or CHECK change | A new revision that drops and recreates the CHECK; never edit `0001`. `tests/unit/core/test_migration_0001.py` fails while an enum differs from the literals in the database |
| Database tests | Each test creates and drops its own throwaway database `cq_t13_<12 hex>` on the server of `DATABASE_URL` and never touches development data. Without a server they are skipped locally and fail when `CI` is set. Databases left by an interrupted run are dropped at the start of the next session |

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

---

## 10. Implementation notes (T1.3)

Written when the models (`app/models/`) and migration `0001` were implemented. Where this document was silent, the rules below were applied; owners review the tables they own (`docs/notes/t1-3-model-notes.md`).

### 10.1 Rules applied

| Topic | Rule |
|---|---|
| Nullability | A column is `NOT NULL` when this document says so, when it has a stated default, when it is a primary key, or when the matching DTO field in doc 03 is not optional. Every other column is nullable |
| Empty collections | List and `jsonb` columns that hold a collection are `NOT NULL` with an empty default (`'{}'::text[]`, `'{}'::uuid[]`, `'[]'::jsonb`, `'{}'::jsonb`), per IO-08 |
| Enum CHECKs | Generated from the `StrEnum` by one helper (`enum_check`). Also added where a column holds an enum but no CHECK was stated: `llm_call_logs.purpose`, `llm_cache.purpose`, `activities.reject_reason`, `participations.role`, `drl_award_options.role_condition`. `calendar_connections.provider` has no enum: CHECK in (`google`) |
| Array elements | No CHECK on the elements of vocabulary arrays (`tags`, `roles_offered`, `preferred_campus_codes`, `preferred_formats`, `interest_tags`); the services validate them (IO-41) |
| Keys and clocks | Primary keys are generated in Python (`uuid4`); `created_at` and similar use the database clock (`now()`) |
| Relationships | No `relationship()` between modules (IO-02); owners may add them inside their own module |
| Indexes | Only those listed in §4. `activities.status` has no single-column index: the composite `(status, start_at)` serves it |

### 10.2 Constraints added where this document was silent

| Table | Constraint | Meaning |
|---|---|---|
| `users` | `email_lowercase` | `email = lower(email)` |
| `llm_call_logs` | `user_id_only_timetable` | `user_id` only for `timetable` (privacy rule enforced) |
| `llm_cache` | `not_timetable` | `purpose <> 'timetable'` |
| `activity_feedback` | `suggested_value_max_300` | at most 300 characters |
| `regulation_passages` | `text_max_1200` | at most 1,200 characters |
| `drl_rules`, `drl_award_options` | `points_min_nonnegative`, `points_max_nonnegative`, `points_range` | `points_min >= 0`, `points_max >= 0`, `points_max >= points_min` |
| `score_entries` | `points_nonnegative`, `points_range`, `stage_only_system_estimated` | `points >= 0`; `points_max >= points`; `stage` only for `system_estimated` |
| `terms` | `date_range` | `start_date <= end_date` |
| `busy_slots` | `weekday_range`, `kind_fields` | weekday 0–6; the shape follows `kind` (§4.8) |
| `evidence` | `size_bytes_range` | 0 to 5,242,880 (5 MiB) |

### 10.3 Delete rules and columns chosen where this document was silent

| Item | Choice |
|---|---|
| `llm_call_logs.user_id` | FK users `ON DELETE SET NULL` |
| `regulation_passages.regulation_version_id` | FK `ON DELETE CASCADE` |
| `term_targets.term_id` | FK `ON DELETE CASCADE` (`score_entries.term_id` stays `RESTRICT`) |
| `llm_call_logs` | `purpose`, `model_id`, `input_hash`, `cache_hit`, `latency_ms`, `status` NOT NULL; `llm_cache.response_json` NOT NULL |
| `activities` | `confidence_level` NOT NULL, no default; `missing_fields`, `warnings`, `uncertain_fields`, `field_evidence`, `field_sources` NOT NULL with empty defaults; `activity_sessions.position` NOT NULL, no default; `activity_source_links.first_seen_at`, `last_seen_at` NOT NULL default `now()` |
| `raw_announcements`, `extraction_runs` | `raw_announcements.outcome`, `extraction_runs.normalized_json` and `.warnings` NOT NULL default `'[]'`; `extraction_runs.output_json` and `.latency_ms` nullable; `fetch_status` and `status` have no default (M9 sets them); only `activity_feedback.status` defaults to `open` |
| `regulation_versions` | `effective_from`, `effective_to`, `document_reference`, `approved_by`, `file_sha256` nullable (M4 may tighten); `drl_rules.specificity` NOT NULL default 0; `regulation_passages.embedding` nullable until computed |
| `drl_evaluations`, `drl_award_options` | `is_current` and `combination_group` NOT NULL, no default |
| `terms`, `student_profiles` | all `terms` columns NOT NULL, `is_current` without default; `student_profiles` arrays default empty, `onboarding_completed` default false, `updated_at` only (no `created_at`) |
| `participations`, `evidence` | `status` NOT NULL without default; `role` default `participant`; `status_history` NOT NULL default `[]`; no index beyond the UNIQUE; the evidence columns `text_or_url`, `storage_key`, `mime_type`, `size_bytes`, `sha256` are nullable (a note has no file, a file has no text) |
| `calendar_connections` | `provider`, `encrypted_refresh_token`, `status` NOT NULL; `scopes` and `calendar_ids` default empty; the intervals hang off `calendar_connections(user_id)` with CASCADE, so a disconnect deletes them |
