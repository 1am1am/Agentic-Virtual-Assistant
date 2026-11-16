# T1.2 contract notes for module owners (M2–M9)

| Item | Value |
|---|---|
| Written by | M1 (contract custodian), 2026-11-16 |
| About | The implementation of contracts `1.3.0` in `app/contracts/` (task T1.2) |
| Read | Only the section for your module and "Everyone" (about 5 minutes) |
| Rule | These notes do not change any contract. If something here looks wrong for your module, tell M1 before you code around it (`AGENTS.md` §3, doc 03 §10) |

## Everyone

- Import contract types from `app.contracts.<file>` (for example `from app.contracts.activity import ActivityDTO`). The file for each type is the one named in the heading of its section in doc 03 §3. Never import another module's models or internals.
- Every DTO and event is frozen and rejects unknown fields (`extra="forbid"`). To "change" a DTO use `model_copy(update=...)` or build a new one. Only `ActivityEdit`, `ConfirmationAnswer`, `ProfileUpdate` and `TransitionRequest` are mutable.
- Required fields without a default stay required: pass `None` explicitly (for example `CurrentUser(..., display_name=None)`).
- Use `model_dump(mode="json")` and `Model.model_validate(...)` for JSONB columns and fixtures (IO-42, IO-59). Enum values and `UUID`s become plain strings and back.
- Partial updates (`ActivityEdit`, `ProfileUpdate`): apply only `model.model_fields_set` (IO-29). An explicit `None` clears a value; a missing field keeps it. To serialize only what was set use `model_dump(mode="json", exclude_unset=True)`.
- Run the contract tests with `uv run pytest tests/contract -q`. If they fail after your change, you changed (or broke) a contract.
- Datetimes in the DTOs are plain `datetime`; the contract does not force timezone-awareness. Always pass aware UTC values (IO-31, IO-32).
- `app/contracts/calendar.py` has the same name as the standard library module `calendar`. Always import it as `app.contracts.calendar`.

## M2 — Extraction

- `ExtractionOutputLLM` and its parts have **no defaults**: every key must be present (use `null` or `[]`). They reject unknown keys.
- The contract does **not** enforce "at most 5 activities" or the `LocalDT` formats (`YYYY-MM-DD`, `XXXX-MM-DD`, with optional `THH:MM`). Both are your job after parsing: truncate and add `WarningCode.TOO_MANY_ACTIVITIES`; flag an unparseable date as `UncertaintyCode.DATE_UNPARSEABLE`.
- `activity.LLM_FIELD_KEYS` maps each `ActivityField` to the LLM keys. Use it, do not hard-code the mapping (`location` = `location_text`, `campus_hint`, `online_platform`; `start` = `overall_start`; `tags` = `activity_tags`; `status` = `is_cancellation_notice`).
- `NormalizedActivity.field_evidence` is `dict[ActivityField, str]` with verified excerpts only.
- M1 will make `to_gemini_schema()` handle these schemas (T1.6). If your fake LLM fixtures use extra keys they will be rejected.

## M3 — Quality and tests

- `tests/contract/test_contracts_basic.py` was added by M1 (an approved exception for T1.2; M3 owns the folder). It holds a snapshot of all 40 enums taken from doc 03 §2 and IO §12.1. Add your tests next to it.
- Still yours (IO §17): `test_signatures.py` (take the snapshot after this PR is merged), `test_layering.py`, `test_fixtures.py`, `test_vocab_sync.py`, `test_events.py`, `test_enum_checks.py`.
- Already true today, so `test_vocab_sync.py` can assert it: the six fields of `RankComponents` equal the six weight keys in `data/config/ranking.yaml`; the 17 keys of `data/vocab/activity_fields.yaml` equal the 17 `ActivityField` values.
- Fixtures (`tests/fixtures/contracts/<DTOName>/<case>.json`) should be written with `model_dump(mode="json")`; the DTO field lists are now final.

## M4 — Regulation and notifications

- `RegulationDTO.total_max` defaults to `100.0`. Features and category codes are plain strings checked against the regulation, not enums (IO-40).
- `NotificationPayload` has all ids you need (`link`, `task_id`, `session_id`, `revision_id`, `field`, `activity_end_at`, `changes`). You build `dedupe_key` from the type and the payload (CR-18).
- `RegulationActivated` has only `regulation_version_id`.

## M5 — Evaluation and scores

- `ParticipationSnapshot.official_points` is `None` by default, but **required when `status=confirmed`**. The DTO does not check this. `sync_participation_scores` must raise `ValidationError` (details per field) when it is missing.
- `ScoreEntryDTO.stage` is `None` for `self_reported` and `official`; `planned` or `attended` for `system_estimated`.
- `TaggerOutputLLM` has `features`, `organizer_level`, `evidence` only: the LLM never outputs points.
- `EvaluationDTO.evaluator_version` follows `rules-<semver>+drl_tagger/v<N>` (IO §12.3).

## M6 — Catalog

- The field maps now exist in `app/contracts/activity.py` (`FIELD_COLUMNS`, `LLM_FIELD_KEYS`, `SIGNIFICANT_FIELDS`, `DRL_RELEVANT_FIELDS`). You own their content from now on; a change goes through a contract change request.
- `FIELD_COLUMNS[ActivityField.SESSIONS]` is `("activity_sessions",)`: a **table**, not a column.
- `ActivityField.STATUS` is in `SIGNIFICANT_FIELDS`, but it must count only when the new value is `cancelled`. Check the value yourself when you compute `RevisionDTO.is_significant`; a cancellation is published as `ActivityCancelled`, not `ActivityChanged` (IO-26).
- `FieldChange` and `FieldConflict` values are `pydantic.JsonValue`: only JSON types (a `datetime` is rejected, so convert it to an ISO string first). You also fill `existing_display_vi` and `new_display_vi`.
- `ActivityDTO` extends `ActivitySummaryDTO`; `overall_basis` comes from the view `activity_drl_filter` and has no default (`None` if not evaluated).
- Events: `ActivityPublished`, `ActivityChanged`, `ActivityCancelled`, `ActivityMerged` are built without `occurred_at`; `publish()` sets it (see T1.4).

## M7 — Recommendation and calendar

- `ActivityCardExtras` is in `app/contracts/recommendation.py` (doc 03 §3.9). The comment in IO §12.2 that put it under `# activity.py` was wrong and is fixed.
- The weights in `data/config/ranking.yaml` must keep exactly the keys of `RankComponents` (`drl`, `preference`, `schedule`, `location`, `urgency`, `certainty`).
- `UserContextChanged.reason` is one of `profile`, `busy_slots`, `calendar`, `scores`, `target`, `participation`; anything else is rejected.
- `CalendarSyncResult.error_code` is a plain `str`.

## M8 — Profile, schedule, tracker

- The contract does **not** validate `BusySlotCreate`/`BusySlotDTO`: you must check `weekday` in 0–6, `start_time < end_time`, and that a weekly slot has `weekday` and times while a one-off slot has `start_at` and `end_at` (IO §8: `ValidationError` with per-field `details`).
- `ProfileUpdate` follows `model_fields_set` (see "Everyone").
- `TransitionRequest.official_points` carries `OfficialPoints(category_code, points)` for the `confirmed` transition; you pass them on in `ParticipationSnapshot`.
- **Open question (needs your decision):** `add_evidence_note(kind)` is `Literal["note", "link"]` in doc 03 §4.11 and IO §10.8, but IO §12.1 says it becomes `EvidenceKind`. Proposal: keep the `Literal` in P0 (files are P1). Logged in `docs/notes/decisions.md`.

## M9 — Ingestion and verification

- `ConfirmationAnswer` is mutable; `duplicate_choice` is `"same"` or `"different"` (or `None`), `field_choices` values are `"existing"` or `"new"`, and `is_activity` defaults to `True`.
- `VerificationPayload` fields all have defaults; fill only the ones for your task type. `cancellation` is a boolean flag, never a `FieldConflict(field=status)` (IO-26).
- `FetchResult.error_code` is a plain `str`, one of `UNSUPPORTED_SOURCE`, `FETCH_FAILED`, `BLOCKED_URL`.
- `ReportDecision.decision` is `"accept"` or `"keep"`; `FieldReportSummary.status` is `"open"` or `"kept"` (a `Literal`, not `FeedbackStatus`).
- `PipelineOutcome.activity_id` defaults to `None`.
