# T1.3 model notes for table owners (M2–M9)

| Item | Value |
|---|---|
| Written by | M1 (Tech Lead), 2026-11-17 |
| About | The ORM models in `app/models/` and the initial migration `alembic/versions/0001_initial.py` (task T1.3) |
| Read | "Everyone" and the section for your tables (about 5 minutes), then review your model file against `docs/02_Database_Design.md` §4 and §10 |
| Rule | These notes change no contract and no schema. If your table looks wrong, tell M1 **before** the PR is merged: afterwards a change is a new migration revision (doc 02 §7) |

## Everyone

- **Your model file is yours after the merge.** The file is `app/models/<module>.py` (the file named in your section below). Change it only together with a new migration revision `YYYYMMDD_<module>_<change>`, written by you and reviewed and merged by M1. Never edit `0001_initial.py`.
- **Import only your own models** (IO-02). There is no `relationship()` between modules; add one inside your module only if you need it. Other modules' data comes through their `service.py`.
- **Keys and clocks.** Primary keys are generated in Python (`uuid4`). `created_at` and similar columns use the database clock (`now()`), so pass nothing for them. `updated_at` is set by the ORM only (`onupdate`): a raw SQL `UPDATE` does not change it.
- **JSONB** columns are plain `jsonb` (`Mapped[Any]`). Write with `Model.model_dump(mode="json")` and read with `Model.model_validate(...)` (IO-42); the database does not validate the content.
- **Enum columns** are `text` with a `CHECK` generated from the `StrEnum`. When an enum changes you need a new migration revision that recreates the CHECK; `tests/unit/core/test_migration_0001.py` fails until the literals and the enums agree.
- **Names.** Constraint and index names follow one convention (doc 02 §1). If you add a constraint, give it a name in the same style; tests compare the names in the database with the declared ones.
- **Database tests** need `docker compose up -d db`. Run `uv run pytest tests/unit/core -q -rs`. A skipped test verified nothing; with the variable `CI` set they fail instead of skipping. Each test uses its own throwaway database, never your development data.
- **Reading errors.** `NOT NULL` violations carry no constraint name in Postgres: read `exc.orig.diag.column_name`. For other violations read `exc.orig.diag.constraint_name`.
- **How to review your tables (about 20 minutes).** Open your model file next to doc 02 §4 and §10. Check, per table: nullable or not, defaults, delete rules, indexes, extra CHECKs. Anything that surprises you goes in a comment on the PR, naming the column.

## M1 — `app/models/platform.py` (`users`, `llm_call_logs`, `llm_cache`)

- `users.email` has the CHECK `email = lower(email)`; the auth code must lowercase before the insert.
- `llm_call_logs`: `user_id` is allowed only for `purpose = 'timetable'` (CHECK) and is a foreign key with `ON DELETE SET NULL`, so `scripts/delete_user.py` needs no extra step. The log stays append-only apart from this database-side update.
- `llm_cache` rejects `purpose = 'timetable'` (CHECK).
- `app/db.py` has the session factory (`session_factory_for`, cached `get_session_factory`); `alembic/env.py` uses `Base.metadata`, `compare_type=True`, and a connection passed in `config.attributes["connection"]`.

## M2 — `app/models/extraction.py` (`extraction_runs`)

- `normalized_json` and `warnings` are `NOT NULL` with default `'[]'`; `output_json` and `latency_ms` are nullable, because a failed or invalid run has no validated output. Please confirm this matches how you record failed runs.
- `raw_announcement_id` is `ON DELETE CASCADE`. The table is append-only.

## M3 — tests (`tests/unit/core/conftest.py`)

- Fixtures you can reuse (names starting `pg_scratch_` and `pg_models_` are taken): `pg_server` (admin engine; skips locally, fails when `CI` is set), `pg_scratch_engine` (empty throwaway database), `pg_models_engine` (tables, extensions and the view built with `create_all`), `seed` and `seed_factory` (valid parent rows), `violation` (runs a statement that must fail and returns the Postgres diagnostics).
- **Hand-off:** build the service-test database from the migration (`alembic upgrade head`), not with `create_all`, so migrations are exercised. `tests/unit/core/test_migration_0001.py` shows how (a connection passed in `config.attributes`; a `Config()` built in code so that `logging.fileConfig` is not called).
- **Hand-off:** the check for `tests/contract/test_enum_checks.py` (IO §17) already exists in spirit: `test_every_enum_check_in_the_database_lists_exactly_the_current_enum_values` compares the CHECK lists in the migrated database with the models. Reuse or replace it.
- `tests/conftest.py` was not touched.
- Databases left by an interrupted run (`cq_t13_<12 hex>`) are dropped at the start of the next session; a database used by another session is never dropped.

## M4 — `app/models/regulation.py`, `app/models/notifications.py`

Tables: `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages` (P1), `notifications`.

- **Review:** in `regulation_versions` the columns `effective_from`, `effective_to`, `document_reference`, `approved_by` and `file_sha256` are nullable (doc 02 gave no `NOT NULL`). Tighten them if the loader always fills them.
- INV-1 is the partial unique index `uq_regulation_versions_one_active` (`status = 'active'`). INV-9 (test regulation in demo) stays in your loader.
- `drl_rules.specificity` is `NOT NULL` default 0; `conditions` is `NOT NULL` default `'{}'`. CHECKs added: `points_min >= 0`, `points_max >= 0`, `points_max >= points_min`.
- `regulation_passages`: `regulation_version_id` is `ON DELETE CASCADE` (doc 02 gave no rule); `rule_id` is `SET NULL`; `embedding` is nullable until computed; `text` is limited to 1,200 characters (CHECK).
- `notifications`: `dedupe_key` is unique (INV-7). Indexes: `(user_id, delivered_at DESC)` and `due_at` where `delivered_at IS NULL AND NOT cancelled` (the dispatcher query).

## M5 — `app/models/drl_eval.py` (`drl_evaluations`, `drl_award_options`, `score_entries`, `term_targets`, the view)

- INV-2 is the partial unique index `uq_drl_evaluations_one_current`. INV-3 is the CHECK `estimated_requires_rule`. Added CHECKs: points not negative and ordered ranges on `drl_award_options`; `points >= 0` and `points_max >= points` on `score_entries`.
- **Review:** `score_entries.stage` is allowed only when `source_type = 'system_estimated'` (CHECK; doc 02 said "set only for" without enforcing it).
- `uq_score_entries_system_estimated` on `(participation_id, award_option_id)` where `source_type = 'system_estimated'` makes `sync_participation_scores` idempotent. Rows with a NULL participation never collide.
- INV-5's "≤ category max" cannot be a CHECK (it depends on the regulation); the service enforces it.
- Points are `numeric(5,2)`: they come back as `Decimal`; convert to `float` rounded to 2 decimals at your repository boundary (IO-36). A value that does not fit raises a `DBAPIError`.
- Delete rules: `score_entries.term_id` and `regulation_version_id` are `RESTRICT`; `participation_id` is `CASCADE`; `award_option_id` is `SET NULL`. `term_targets.term_id` is `CASCADE` (doc 02 gave no rule).
- The view `activity_drl_filter` (columns `activity_id`, `overall_basis`, `category_code`, `basis`) is created by the migration and is not in `Base.metadata`. Your file keeps the SQL as `ACTIVITY_DRL_FILTER_VIEW_SQL`; M6 reads it through its own `Table`. If you change the view, change the SQL, the migration and M6's description together.

## M6 — `app/models/catalog.py` (`activities`, `activity_sessions`, `activity_source_links`, `activity_revisions`)

- `ACTIVITY_DRL_FILTER` in your file is a read-only `Table` of the view on a separate `MetaData`; query it with `select(ACTIVITY_DRL_FILTER)`. You import no M5 model.
- Indexes: HNSW on `embedding` with `vector_cosine_ops`, GIN on `tags`, GIN with `gin_trgm_ops` on `title`, and `(status, start_at)`, `(created_by, status)`, `canonical_url`. `activities.status` has no single-column index; the composite serves it.
- `embedding` must have exactly 768 floats (`EMBEDDING_DIMENSIONS`); anything else is rejected. Without numpy, pgvector returns lists; with numpy you may get arrays, so convert with `float(x)`.
- **Review:** `confidence_level` is `NOT NULL` without default (the DTO field is not optional); `missing_fields`, `warnings`, `uncertain_fields`, `field_evidence` and `field_sources` are `NOT NULL` with empty defaults; `activity_sessions.position` is `NOT NULL` without default (you set it from the list order).
- Delete rules: `created_by`, `confirmed_by`, `merged_into_id` and `activity_revisions.changed_by` are `SET NULL`; sessions, source links and revisions follow the activity (`CASCADE`).

## M7 — `app/models/calendar.py`, `app/models/recommendation.py`

Tables: `calendar_connections`, `calendar_busy_intervals`, `hidden_activities`.

- **Question for you:** `calendar_connections.encrypted_refresh_token` is `NOT NULL`. If you want to wipe the token when a connection becomes `revoked`, tell M1 now: the column would become nullable, and that is cheap before the merge and a breaking change after Day 7.
- `provider` has the CHECK in (`google`); `scopes` and `calendar_ids` default to empty arrays (the primary calendar is stored as `primary`).
- INV-13: the two calendar tables have exactly the documented columns (no title, description, attendee or location). A test asserts the exact column set on the model and on the migrated database; adding a column is a deliberate decision.
- `calendar_busy_intervals.user_id` is a foreign key to `calendar_connections(user_id)` with `CASCADE`: disconnecting deletes the intervals. INV-8: `start_at < end_at`.
- `hidden_activities` has the composite primary key `(user_id, activity_id)`, so hiding twice is idempotent. When two activities merge, you move these rows (event `ActivityMerged`).

## M8 — `app/models/profile.py`, `app/models/tracker.py`

Tables: `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence`.

- `terms`: all columns `NOT NULL`, `is_current` has no default (set it explicitly). `uq_terms_one_current` allows one current term. Added CHECK `start_date <= end_date`.
- `student_profiles`: the three arrays default to empty, `onboarding_completed` to false; there is only `updated_at`.
- `busy_slots` (INV-8): `weekday` 0–6; a weekly slot has `weekday` and both times and no `start_at`/`end_at`, a one-off slot the reverse; `start_time < end_time` (an overnight slot is rejected, as in your M08 §8).
- `participations`: UNIQUE `(user_id, activity_id)` (INV-4); `term_id` is `RESTRICT` (a term in use cannot be deleted); `evaluation_id_at_planning` is `SET NULL`; `status` has no default; `selected_session_ids` is `uuid[]`. **No index** on `activity_id` or `term_id` (doc 02 lists none); your `ActivityMerged` handler will scan, which is fine at this size. Tell M1 if you want one.
- **Open for you:** nothing in the database checks that `evidence.owner_id` equals the `user_id` of the participation. The tracker service must check it (AUTH-02), or we add a composite foreign key; say which you prefer.
- `evidence`: `text_or_url`, `storage_key`, `mime_type`, `size_bytes` and `sha256` are nullable; `size_bytes` is limited to 0–5,242,880 (5 MiB). The CHECK on `kind` holds all three values (`note`, `link`, `file`), so the open question on `add_evidence_note(kind)` (decisions.md) does not affect the database.

## M9 — `app/models/ingestion.py`, `app/models/verification.py`

Tables: `raw_announcements`, `verification_tasks`, `activity_feedback`.

- **INV-12 needs your sign-off.** The partial unique index `uq_verification_tasks_one_open` is on `(user_id, type, activity_id, coalesce(payload ->> 'report_field', ''))` where `status = 'open'`. Reason: your M09 §7 creates one `report_resolution` task per reported field, and the plain doc 02 index (one open task per user, type and activity) would reject the second. Other task types have no `report_field`, so they keep one open task per activity. The index depends on the JSON key `report_field` of `VerificationPayload`; a test pins it.
- **Case the database cannot fix:** if the same user re-submits an announcement that conflicts with a published activity while a `conflicting_update` task is still open, the second task collides with the index. Supersede or reuse the open task in your service. The same holds for a second `possible_duplicate` candidate on the same pending activity.
- `activity_feedback`: UNIQUE `(user_id, activity_id, field, kind)`; `field` accepts any `ActivityField` value or `all` (CHECK; your `report_fields.yaml` narrows it in the service); `suggested_value` is limited to 300 characters (CHECK); `status` defaults to `open`.
- `raw_announcements`: `outcome` is `NOT NULL` default `'[]'`; `fetch_status` and `status` have no default, so set them explicitly; `submitted_by` is `SET NULL`; indexes on `content_hash`, `url` and `(submitted_by, created_at DESC)`.
- `verification_tasks.expires_at`, `payload`, `status` and `type` are `NOT NULL`.
