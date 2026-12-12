# Module Input/Output Rules — CampusQuest Assistant

| Item | Value |
|---|---|
| Audience | **The AI coding assistant of every team member (M1–M9)** and the humans who review its PRs |
| Status | **v1.3 — adopted** (2026-11-14); **1.3.1** (2026-11-22) adds CR-35 to CR-39, **1.3.2** (2026-11-30) adds CR-40 (§16). Doc 01, 02 and 03 include every change listed in §16 |
| Based on | `00_Product_Specification.md` v1.2, `01_Architecture_Overview.md` v1.2, `02_Database_Design.md` v1.2, `03_API_and_Integration_Contracts.md` v1.3, `AGENTS.md` |
| Owner | M1 (contract custodian); each module owner co-owns their section in §10 |
| Rule IDs | Every rule has an ID (`IO-xx`). Cite the ID in PR descriptions and review comments |

> **Summary.** Nine modules live in one Python app and talk only through typed service functions, domain events and scheduled jobs. This document fixes **what goes in and what comes out** of every module boundary: which module may call which, the shape of every value that crosses a boundary, who commits, who raises which error, which events exist, and what each module provides and consumes. If you follow it, your module will plug into the others without anyone changing their code.

---

## 0. How to use this document

### 0.1 Reading order for an AI assistant

1. `AGENTS.md` (`CLAUDE.md` imports it).
2. **This document**, at least §1–§9 and your own module's section in §10.
3. `docs/03_API_and_Integration_Contracts.md` (exact DTO fields and signatures).
4. Your tables in `docs/02_Database_Design.md`.
5. Your module document in `docs/modules/`.

### 0.2 Precedence when documents disagree

| Topic | Authority |
|---|---|
| Product behavior, business rules, thresholds | `00_Product_Specification.md` (§6.6, §6.8) |
| Components, principles P1–P10, ADRs | `01_Architecture_Overview.md` |
| Exact DTO fields and function signatures | `03_API_and_Integration_Contracts.md` v1.3 |
| I/O conventions, layering, transactions, events, error mapping | **This document** |
| Tables, columns, constraints | `02_Database_Design.md` v1.3 |
| Module-internal behavior | `modules/<your module>.md` |

If two sources still disagree after applying this table: **stop, do not guess, and describe the contradiction to the human** (ground rules §6).

### 0.3 The `[v1.3]` marker

Items marked **`[v1.3]`** changed from contract v1.2; §16 lists them. They are adopted: `CONTRACTS_VERSION` in `app/contracts/__init__.py` is `"1.3.2"` (1.3.1 and 1.3.2 are additive, §16 CR-35 to CR-40) and doc 01/02/03 contain them. Use them and never re-create the v1.2 shapes (`dict` payloads, `CalendarSynced`, per-transition score hooks, caller-built dedupe keys).

---

## 1. Core rules (summary)

| ID | Rule |
|---|---|
| IO-01 | A module exposes itself only through its **entry files**: `service.py` (public functions), `handlers.py` (event subscribers), `jobs.py` (scheduled and background work), `web.py` (routes). Everything else in the package is private. |
| IO-02 | Other modules import **only** another module's entry file `service.py` and `app/contracts/*`. Never ORM models, private files, templates or another module's `handlers.py` / `jobs.py`. |
| IO-03 | Every value crossing a module boundary is a **contract DTO**, an **enum** from `app/contracts/enums.py`, or a primitive (`UUID`, `datetime`, `date`, `time`, `str`, `int`, `float`, `bool`, `None`) or a `list` of those. No ORM objects, no `dict[str, Any]`, no `Any`, no tuples. |
| IO-04 | A module **reads and writes only its own tables** (doc 02 §2). Exceptions: M6 may read the view `activity_drl_filter`; M8 `profile` and M8 `tracker` are one owner and may read each other's tables. |
| IO-05 | Calls go **downward** in the layer table (§2). Upward communication uses **events** (§7). |
| IO-06 | Service functions take `db: Session` first and **do not commit** unless their contract says `commits`. The route or job owns the transaction. |
| IO-07 | A function acting for a user takes `user_id` (or `actor_user_id`) and touches only rows that user may see. Not visible → `NotFoundError`. |
| IO-08 | Unknown values are `None`. Empty collections are `[]`. Never `""`, `"N/A"`, `0` or a guess. |
| IO-09 | Every reference to an activity field across modules uses **`ActivityField`** (§4). |
| IO-10 | **No personal data reaches the LLM.** Only the inputs allowed in §11 may be passed to `app/llm/gateway.py`. |
| IO-11 | Every user-facing string is Vietnamese and lives in a field whose name ends in `_vi` (new fields) or is listed in §5.6 (existing fields). Code, logs and docs are English. |
| IO-12 | Every stub and every replaced stub returns contract-valid data (§13). Replacing a stub never changes its signature. |

---

## 2. Layering and allowed dependencies

### 2.1 Layers

A module may call any module in a **lower** layer. Same-layer calls are listed explicitly. Anything else is forbidden.

| Layer | Package (entry file) | Owner |
|---|---|---|
| L0 | `app/contracts`, `app/core`, `app/llm`, `app/config.py`, `app/db.py` | M1 |
| L1 | `app/modules/quality` (`guardrails.py`) | M3 |
| L1 | `app/modules/drl/regulation.py` (**regulation entry file**) | M4 |
| L1 | `app/modules/notifications` (`service.py`) | M4 |
| L2 | `app/modules/extraction` (`service.py`) | M2 |
| L2 | `app/modules/calendar` (`service.py`) | M7 |
| L3 | `app/modules/catalog` (`service.py`) | M6 |
| L4 | `app/modules/drl/service.py` (**evaluation & scores entry file**) | M5 |
| L4 | `app/modules/profile` (`service.py`) | M8 |
| L5 | `app/modules/tracker` (`service.py`) | M8 |
| L5 | `app/modules/ingestion` (`service.py`), `app/modules/verification` (`service.py`) | M9 |
| L6 | `app/modules/recommendation` (`service.py`) | M7 |
| L6 | `app/modules/discord` (`service.py`) | Discord MVP owner |
| Edge | every module's `web.py`; `app/main.py`; `app/jobs.py`; `scripts/`; `tests/` | — |

**IO-13** The `drl` package has **two** entry files: `regulation.py` (M4, L1) and `service.py` (M5, L4). M5's internal files may import `regulation.py`; M4's files must never import M5 files.

**IO-14** Edge code (`web.py`, `app/main.py`, `app/jobs.py`, `scripts/`, `tests/`) may call any module's `service.py`. A page may combine data from several modules, but business logic stays in services.

**IO-15** `app/core` and `app/llm` never import `app/modules/*`. `app/main.py` and `app/jobs.py` are the only places that register every module's routes, handlers and jobs.

### 2.2 Allowed service-to-service calls

| Caller | May call |
|---|---|
| M2 extraction | `llm`, `quality.guardrails`, `drl.regulation` |
| M7 calendar | `core` (crypto, time, events) |
| M6 catalog | `llm` (embeddings; P1 change summary), `quality.guardrails`, read-only view `activity_drl_filter` |
| M5 drl.service | `llm`, `quality.guardrails`, `drl.regulation`, `catalog` |
| M8 profile | `calendar`, `catalog`; reads M8 `participations` table directly (IO-04) |
| M8 tracker | `catalog`, `drl.service`, `notifications`, `profile`, `calendar` |
| M9 ingestion/verification | `extraction`, `catalog`, `notifications`, `quality.guardrails`, `llm` (P1 poster only) |
| M7 recommendation | `catalog`, `drl.service`, `drl.regulation`, `profile`, `tracker`, `calendar`, `verification` (`list_reported_activity_ids`) |
| Discord MVP | `catalog` (public search/read and recent revisions), `notifications` (owner-scoped delivered reads), `tracker` (current reminder expiry) |

**IO-16** These v1.2 calls are **removed** because they create cycles `[v1.3]`:

| Removed call | Replacement |
|---|---|
| catalog → `drl.get_current_evaluations` (for `overall_basis`) | catalog reads `overall_basis` from the view `activity_drl_filter` (column added, §16 CR-20) |
| any module → `recommendation.invalidate_user_cache` | publish `UserContextChanged` (§7) |
| drl.service → tracker (planned participations for *potential*) | tracker calls `drl.sync_participation_scores(snapshot)` after every transition; M5 stores planned estimates itself (§10.5) |
| core login → profile (`onboarding_completed`) | login redirects to `safe_next(next, "/")` (`/` unless the form carries a safe `next`, §14.3; T1.5); register redirects to `safe_next(next, "/onboarding")` (a new account is never onboarded; a constant, no import; bug bash #13); the home route (M7 `web.py`) redirects to `/onboarding` when `profile.onboarding_completed` is false |

**IO-17** No lazy imports inside function bodies to escape a cycle. If you need one, the design is wrong. Stop and report.

---

## 3. Function kinds and signatures

### 3.1 Kinds

Every public function in doc 03 carries exactly one kind label. Put the label on the first line of the docstring.

| Kind | Takes `db` | Commits | Opens own session | Network | Returns |
|---|---|---|---|---|---|
| `[service]` | yes, first | no | no | allowed (via gateway / Google client) | DTO, list of DTOs, `None` |
| `[service, commits]` | yes, first | **yes**, once, before returning | no | allowed | DTO |
| `[pure]` | no | — | no | **no** | DTO or primitive; deterministic |
| `[job]` | no | yes | yes | allowed | `int` = rows processed |
| `[background]` | no | yes | yes | allowed | `None` |
| `[script]` | yes | yes | — | allowed | as documented |
| `[dependency]` | FastAPI dependency | — | — | — | as documented |

**IO-18** `[pure]` functions take DTOs, never DB rows, never a `Session`, never read the clock (pass `now` in), never read files at call time (load config at import or pass it in). They have docstring examples and unit tests.

**IO-19** `[job]` and `[background]` functions take `now: datetime` when time matters, are idempotent, catch and log every exception per item, and never raise to the scheduler.

### 3.2 Parameter order and naming

```python
def fn(db: Session, user_id_or_actor_user_id: UUID, <target ids>, <input DTO>, *, <options>) -> <Output>
```

| ID | Rule |
|---|---|
| IO-20 | `user_id` = the owner whose rows are read or written. `actor_user_id` = the person performing an action on shared data (activities). `viewer_user_id` = the person who will see the result (visibility only). |
| IO-21 | Options with defaults are keyword-only (after `*`). |
| IO-22 | Lists of IDs are `list[UUID]`, never comma strings. |
| IO-23 | Return `X | None` only when "not found" is a normal outcome (e.g. `get_participation_for_activity`). Otherwise raise `NotFoundError`. |
| IO-24 | Pagination uses `Page[T]` with `page` starting at **1** (default `page_size` 20, as in `ActivitySearchQuery`). |

---

## 4. Canonical field names (`ActivityField`)

**IO-25** Whenever a module names an activity field (uncertain fields, warnings, missing fields, field evidence, field sources, revision changes, conflicts, feedback, report fields, golden labels, form errors), it uses the **`ActivityField` value** below. LLM keys and DB columns appear **only** inside the module that owns them (M2 for LLM keys, M6 for columns).

| `ActivityField` | LLM output key (M2 only) | `NormalizedActivity` / `ActivityDTO` attributes | DB columns (M6 only) | Significant | ĐRL-relevant |
|---|---|---|---|---|---|
| `title` | `title` | `title` | `activities.title` | | ✓ |
| `summary` | `summary` | `summary` | `summary` | | ✓ |
| `organizer` | `organizer` | `organizer` | `organizer` | | ✓ |
| `format` | `format` | `format` | `format` | ✓ | ✓ |
| `location` | `location_text`, `campus_hint`, `online_platform` | `location_text`, `campus_code`, `online_platform` | same | ✓ | |
| `start` | `overall_start` | `start_at`, `start_has_time` | `start_at`, `start_has_time` | ✓ | |
| `end` | `overall_end` | `end_at` | `end_at` | ✓ | |
| `sessions` | `sessions` | `sessions` | `activity_sessions` | ✓ | |
| `attendance_requirement` | `attendance_requirement` | `attendance_requirement` | same | | |
| `registration_deadline` | `registration_deadline` | `registration_deadline` | same | ✓ | |
| `registration_url` | `registration_url` | `registration_url` | same | ✓ | |
| `eligibility` | `eligibility` | `eligibility` | `eligibility` | | |
| `roles_offered` | `roles_offered` | `roles_offered` | same | | ✓ |
| `required_evidence` | `required_evidence` | `required_evidence` | same | | |
| `tags` | `activity_tags` | `tags` | `tags` | | ✓ |
| `explicit_drl` | `explicit_drl` | `explicit_drl` | `explicit_drl` | ✓ | ✓ |
| `status` | `is_cancellation_notice` | `status` | `status` | ✓ (→ `cancelled` only) | |

The "Significant" and "ĐRL-relevant" columns repeat doc 03 §3.4 and spec §6.6.5. M6 owns the mapping in `app/contracts/activity.py: FIELD_COLUMNS` (and `[v1.3]` `LLM_FIELD_KEYS`, `SIGNIFICANT_FIELDS`, `DRL_RELEVANT_FIELDS`). T1.2 (M1) built the first version from this table as read-only constants (`MappingProxyType`, `frozenset`). Two conventions: `sessions` maps to the table `activity_sessions`, and `status` is in `SIGNIFICANT_FIELDS` but counts only when the new value is `cancelled` (a `frozenset` cannot say that, so M6 checks the value). Changing these constants needs a contract change request.

**IO-26** `[v1.3]` `ActivityField.STATUS` is used **only** in revisions and feedback. A cancellation conflict is always expressed with the boolean flags `UpsertOutcome.cancellation_conflict` / `VerificationPayload.cancellation`, never as a `FieldConflict(field=status)`. `[1.3.1]` The same holds for answers: `ConfirmationAnswer.field_choices` never carries `ActivityField.STATUS`; a cancel/postpone notice is answered with `notice_action` and `notice_target_activity_id`, and `VerificationPayload.cancellation` is kept only as the compatibility flag of `notice_kind`.

**IO-27** Vietnamese labels for every `ActivityField` live in **one** file, `data/vocab/activity_fields.yaml` (owner M1) `[v1.3]`, used by the template filter `field_label` and by the report form. `data/vocab/report_fields.yaml` (M9) only selects **which** `ActivityField` values can be reported, and its keys must be a subset of `ActivityField`.

---

## 5. Data type rules

### 5.1 DTOs

| ID | Rule |
|---|---|
| IO-28 | DTOs are Pydantic v2 models with `ConfigDict(frozen=True, extra="forbid")`. The input DTOs that doc 03 marks "not frozen" (`ActivityEdit`, `ConfirmationAnswer`, `ProfileUpdate`, `TransitionRequest`) keep `extra="forbid"`. |
| IO-29 | For partial-update DTOs (`ActivityEdit`, `ProfileUpdate`), only fields in `model_fields_set` are applied. Setting a field explicitly to `None` clears it; leaving it out keeps it. |
| IO-30 | A DTO never carries secrets (password hashes, tokens, API keys) or another user's email or name. |

### 5.2 Time

| ID | Rule |
|---|---|
| IO-31 | Every `datetime` crossing a boundary is timezone-aware **UTC**. Convert to `Asia/Ho_Chi_Minh` only in templates (`vn_datetime` filter) and in the Google Calendar link builder. |
| IO-32 | Get the current time only from `app.core.timeutil.now()` (or a `now` parameter). Never `datetime.now()` / `datetime.utcnow()`. |
| IO-33 | A date-only start is stored as 00:00 local with `start_has_time=False`; a date-only end as 23:59 local (spec §6.6.3, M02 §7). |
| IO-34 | `Interval` is half-open `[start, end)`. Touching intervals do not overlap. |
| IO-35 | `weekday` is 0 = Monday … 6 = Sunday. `time` values are local wall-clock times. |

### 5.3 Numbers

| ID | Rule |
|---|---|
| IO-36 | ĐRL points are `Decimal` / `numeric(5,2)` in the DB and `float` rounded to 2 decimals in DTOs. Convert at the repository boundary of the owning module (M5). |
| IO-37 | Similarity scores and rank components are `float` in `[0, 1]`. |

### 5.4 Enums and fixed sets

| ID | Rule |
|---|---|
| IO-38 | Every fixed set of string values is a `StrEnum` in `app/contracts/enums.py`. DB `CHECK` constraints are generated from the enum. Never compare against a string literal when an enum exists. |
| IO-39 | `[v1.3]` New enums: `ExtractionStatus`, `LLMPurpose`, `LLMCallStatus`, `FeedbackStatus`, `RegulationStatus`, `TermScope`, `BusySlotKind`, `BusySlotSource`, `EvidenceKind`, `IntervalKind`, `ScoreStage`, `UncertaintyCode`, `WarningCode` (definitions in §12.1). |
| IO-40 | ĐRL **features** and **category codes** are plain `str` values declared in the active regulation YAML (ADR-09). They are validated against `RegulationDTO.features` / `RegulationDTO.categories`, not against an enum. |
| IO-41 | Campus and faculty codes are plain `str` validated against `data/vocab/campuses.yaml` / `faculties.yaml`. |

### 5.5 JSONB payloads

| ID | Rule |
|---|---|
| IO-42 | Every JSONB column is written with `Model.model_dump(mode="json")` and read with `Model.model_validate(...)`. The model is listed in doc 02 next to the column. |
| IO-43 | Values whose type depends on the field (`FieldConflict.existing/new`, `FieldChange.old/new`) are `pydantic.JsonValue` `[v1.3]`, and the producer (M6) also provides Vietnamese display strings so consumers never format them. |

### 5.6 User-facing strings

Existing v1.2 fields that hold Vietnamese text and keep their names: `message_vi`, `title_vi`, `reasons_vi`, `warnings_vi`, `error_message_vi`, `fetch_error_vi`, `error_vi`, `summary_vi`, `ConflictResult.message_vi`, `AwardOptionDTO.explanation`, `RevisionDTO.change_summary`, `detection_reason`, `ActivityDTO.summary`. `FieldWarning.message` is renamed `message_vi` `[v1.3]`.

---

## 6. Transactions, side effects and idempotency

| ID | Rule |
|---|---|
| IO-44 | The route (via `get_db`) or the job owns the transaction. Services that must persist before scheduling background work are marked `commits` (§10). |
| IO-45 | Direct calls are used where two writes must succeed or fail together (architecture §5 rule 3): participation transition + score sync; merge + revision; report acceptance + revision. They run in the caller's transaction. |
| IO-46 | `publish(db, event)` only queues the event. Events are dispatched **after commit** and dropped on rollback. |
| IO-47 | The LLM gateway writes `llm_call_logs` and `llm_cache` in **its own session and commits them independently** `[v1.3]`, so the log survives when the caller rolls back. |
| IO-48 | The pipeline (`process_raw_announcement`) processes each `NormalizedActivity` inside its own **SAVEPOINT** `[v1.3]`. A failure in one activity becomes a `PipelineOutcome(kind=failed)` for that activity only. `raw.status` is `done` if at least one activity was handled, otherwise `failed`. |
| IO-49 | Every handler and job is idempotent. Use the unique keys the schema already provides: one open task per `(user, type, activity)`; one feedback per `(user, activity, field, kind)`; one `system_estimated` entry per `(participation, award option)`; unique notification `dedupe_key`. |
| IO-50 | Raw input is committed **before** any LLM call (spec §6.7 reliability). |

---

## 7. Domain events

### 7.1 Definitions `[v1.3]`

```python
# app/contracts/events.py
class DomainEvent(FrozenModel):                         # FrozenModel = BaseModel + ConfigDict(frozen=True, extra="forbid")
    occurred_at: datetime | None = None                     # None until publish() sets it: model_copy(update={"occurred_at": now()})

class ActivityPublished(DomainEvent):
    activity_id: UUID; actor_user_id: UUID | None

class ActivityChanged(DomainEvent):
    activity_id: UUID; revision_id: UUID
    changed_fields: list[ActivityField]; changes: list[FieldChange]
    significant: bool; drl_relevant: bool
    summary_vi: str | None; actor_user_id: UUID | None      # None = system (AI merge / re-fetch)

class ActivityCancelled(DomainEvent):
    activity_id: UUID; revision_id: UUID; actor_user_id: UUID | None

class ActivityMerged(DomainEvent):
    from_activity_id: UUID; into_activity_id: UUID; actor_user_id: UUID

class RegulationActivated(DomainEvent):
    regulation_version_id: UUID

class UserContextChanged(DomainEvent):                      # replaces CalendarSynced and invalidate_user_cache
    user_id: UUID
    reason: Literal["profile", "busy_slots", "calendar", "scores", "target", "participation"]
```

### 7.2 Publishers and subscribers

| Event | Published by (function) | Subscribers and their action |
|---|---|---|
| `ActivityPublished` | M6: `publish_activity`; `upsert_from_extraction` and `create_manual_activity` when the result is `published` | M5 `evaluate_activity(activity_id)`. The Discord feed queues public card when activated |
| `ActivityChanged` | M6: any function that writes a revision with ≥ 1 change, **except** `set_cancelled` | M5 `evaluate_activity(force=True)` if `drl_relevant`; M8 notify `planned`/`registered` users except `actor_user_id` and reschedule reminders if `significant`. The Discord feed refreshes a mirrored card |
| `ActivityCancelled` | M6: `set_cancelled` | M8 notify `planned`/`registered` users (type `activity_changed`) and cancel their reminders. The Discord feed updates a mirrored card as cancelled |
| `ActivityMerged` | M6: `merge_into` | M8 move participations (keep the more advanced status); M7 move `hidden_activities` rows; M9 close open tasks of `from_activity_id`. The Discord feed refreshes visibility for the mirrored source card |
| `RegulationActivated` | M4: `activate_version` | M5 re-evaluate published, not-ended activities |
| `UserContextChanged` | M5 (score entries, target), M7 calendar (connect, sync, select calendars, disconnect), M8 (profile, busy slots, transitions) | M7 recommendation clears the user's cache (its own actions, such as hide, clear the cache directly) |

**IO-51** Handlers live in the subscriber's `handlers.py`, register in a `register()` function that `app/main.py` calls, open a new session, commit, are idempotent, log errors and never raise to the publisher (architecture §5 rule 2).

**IO-52** Never add an event, a field or a subscriber without a contract change request. Never use an event for something that must be consistent in the same transaction (IO-45).

---

## 8. Errors

### 8.1 Error classes `[v1.3]` (`app/core/errors.py`, owner M1)

All inherit `AppError(code: str, message_vi: str, status: int, details: dict[str, str] | None)`.

| Code | Class | HTTP | Raised by |
|---|---|---|---|
| `VALIDATION_ERROR` | `ValidationError` | 422 | any module; `details` keys are field names (`ActivityField` values for activity forms) |
| `NOT_FOUND` | `NotFoundError` | 404 | any module |
| `UNAUTHENTICATED` | `UnauthenticatedError` | 401 | M1 |
| `INVALID_TRANSITION` | `InvalidTransitionError` | 409 | M8 tracker |
| `INVALID_STATE` | `InvalidStateError` | 409 | M6 (e.g. publishing a non-pending activity) `[v1.3]` |
| `NOTICE_TARGET_NOT_FOUND` | `NoticeTargetNotFoundError` | 422 | M6 (a cancel/postpone notice with no target in the catalog); M9 catches it outside the SAVEPOINT `[1.3.1]` |
| `TASK_CLOSED` | `TaskClosedError` | 409 | M9 |
| `NOT_SUBMITTER` | `NotSubmitterError` | 403 | M9 |
| `DUPLICATE_FEEDBACK` | `DuplicateFeedbackError` | 409 | M9 |
| `UNSUPPORTED_SOURCE` | `UnsupportedSourceError` | 422 | M9 |
| `FETCH_FAILED` | `FetchFailedError` | 422 | M9 |
| `BLOCKED_URL` | `BlockedUrlError` | 422 | M9 |
| `TEXT_TOO_SHORT` / `TEXT_TOO_LONG` | `TextTooShortError` / `TextTooLongError` | 422 | M9 |
| `LLM_UNAVAILABLE` | `LLMUnavailableError` | 503 | M1 gateway |
| `LLM_INVALID_OUTPUT` | `LLMOutputInvalidError` | 502 | M1 gateway |
| `CALENDAR_NOT_CONFIGURED` | `CalendarNotConfiguredError` | 503 | M7 |
| `CALENDAR_AUTH_EXPIRED` | `CalendarAuthExpiredError` | 409 | M7 |
| `CALENDAR_UNAVAILABLE` | `CalendarUnavailableError` | 503 | M7 |
| `RATE_LIMITED` | `RateLimitedError` | 429 | M1 |
| `INTERNAL` | `AppError` | 500 | framework only |

### 8.2 Error rules

| ID | Rule |
|---|---|
| IO-53 | Raise only classes from §8.1. Do not invent new codes; request one through a contract change. |
| IO-54 | **404 vs 403.** If the caller must not even know the object exists (someone else's pending activity, task, report page, profile, calendar, participation, notification) → `NotFoundError`. If the object is visible but the action is reserved to its submitter (editing a published activity, answering a report) → `NotSubmitterError`. |
| IO-55 | A module that receives an error from a lower module either lets it propagate unchanged or catches it and returns a documented outcome (e.g. M2 turns `LLMUnavailableError` into `ExtractionResult(status=failed)`). It never re-raises it as a different class without a contract rule. |
| IO-56 | `message_vi` says what happened and what to do next. `details` never contains stack traces, tokens or another user's data. |

---

## 9. Ownership of permission checks

| Action | Who checks what |
|---|---|
| View a pending activity | M6 `get_activity(viewer_user_id=...)`: only `created_by` sees it, else `NotFoundError` |
| Confirm / publish / merge a pending activity | M9 checks the open task belongs to `user_id` and is `open` (`TaskClosedError`). M6 `publish_activity` / `merge_into` check that the pending activity's `created_by == actor_user_id` (`NotFoundError`) and that it is still pending (`InvalidStateError`) `[v1.3]` |
| Resolve a conflicting update | M9 checks the task's `user_id` (submitter of the **new** source); M6 `apply_user_changes` trusts its caller |
| Edit a published activity, resolve a report | M9 checks `created_by == user_id` (`NotSubmitterError`); M6 `apply_user_changes` trusts its caller |
| Submit feedback | M9 rejects the submitter and duplicates |
| Profile, busy slots, scores, targets, participations, notifications, calendar | The owning module filters by `user_id` in every query |

---

## 10. Module contracts

Notation: signatures are binding. `→` = return type. Lines marked **`[v1.3]`** are new or changed (see §16). "Consumes" lists the only other modules this module may call at run time.

### 10.1 M1 — Platform & LLM gateway (L0)

**Owns:** `users`, `llm_call_logs`, `llm_cache`. **Consumes:** nothing. **Events:** none.

```python
# app/core/deps.py
def get_db() -> Iterator[Session]                                   # [dependency] commit on success, rollback on error
def require_user(request: Request) -> CurrentUser                   # [dependency] HTML → redirect /login; HTMX → HX-Redirect  [v1.3 type]
# app/core/events.py
def publish(db: Session, event: DomainEvent) -> None                # [service] sets occurred_at; queued; dispatched after commit
def subscribe(event_type: type[E], handler: Callable[[E], None]) -> None
# app/core/timeutil.py
def now() -> datetime; def to_local(dt: datetime) -> datetime; LOCAL_TZ: ZoneInfo
# app/core/crypto.py
def encrypt_secret(plain: bytes) -> bytes; def decrypt_secret(token: bytes) -> bytes   # Fernet, CALENDAR_TOKEN_KEY
# app/core/urls.py  [v1.3]
def canonicalize_url(url: str) -> str                               # [pure] the ONLY URL canonicalizer (M6 and M9 use it)
def activity_url(activity_id: UUID) -> str                          # [pure] f"{PUBLIC_BASE_URL}/activities/{id}"
def safe_next(path: str | None, default: str) -> str                # [pure] internal paths only (§14.3)
# app/core/stubs.py  [v1.3]
def load_fixture(model: type[T], name: str) -> T                    # reads tests/fixtures/contracts/<Model>/<name>.json, validates
# app/llm/gateway.py
def generate_structured(*, purpose: LLMPurpose, prompt_version: str, system_instruction: str,
                        user_content: str | list[Part], schema: type[T], temperature: float = 0.1,
                        cacheable: bool = True, user_id: UUID | None = None) -> LLMResult[T]
def generate_text(*, purpose: LLMPurpose, prompt_version: str, system_instruction: str, user_content: str,
                  temperature: float = 0.3, cacheable: bool = True) -> LLMResult[str]            # P1
def embed_texts(texts: list[str], *, task: Literal["similarity", "retrieval_document", "retrieval_query"]) -> list[list[float]]
def load_prompt(purpose: LLMPurpose, version: str) -> PromptTemplate
```

| Rule | Detail |
|---|---|
| `canonicalize_url` behavior | lowercase scheme and host; drop default ports, fragment, `utm_*`, `fbclid`, `gclid`; sort remaining query parameters; drop a trailing `/` except for the root path |
| Gateway logging | own session, committed independently (IO-47); never stores prompt text or personal data |
| Gateway errors | `LLMUnavailableError` after retries on 429/5xx/timeout and for every other failure to get an answer (no key or model in `real` mode, quota refusal, `replay` miss, `fake` call without an answer, other 4xx); `LLMOutputInvalidError` after one corrective retry (T1.6) |
| Gateway modes | `real`: cache then Gemini; `fake`: `FakeLLM` rules then `tests/fixtures/llm/<purpose>/<sha>.json`, no cache; `replay`: cache only. Details: doc 03 §6 (T1.6) |
| Gateway test hooks (T1.6) | `app.llm.fake.FakeLLM.register(purpose, matcher, response)` / `.clear()`; `app.llm.logging.capture_payloads()` (backs `capture_gateway_payloads()`; observers see every prompt in every mode, exceptions propagate); `app.llm.gateway.install_memory_stores()` / `reset_gateway()` (in-memory cache and log, no database). Fixture code for M3: `docs/notes/t1-6-gateway-notes.md` §5 |
| Prompt files | front matter `version` must equal `<purpose>/vN` (§12.3); `load_prompt` raises `PromptError` otherwise. `render_user` accepts exactly the `{placeholders}` the file contains |
| `user_id` on gateway calls | only for `purpose=timetable` (P1 rate limiting); otherwise `None` |
| Login | redirect to `safe_next(next, "/")`: `/` unless a safe `next` is given (IO-16, §14.3; T1.5). HTMX gets `HX-Redirect`. The home route decides about onboarding |
| Register | redirect to `safe_next(next, "/onboarding")`: `/onboarding` unless a safe `next` is given (bug bash #13, 2026-11-26). HTMX gets `HX-Redirect` |

### 10.2 M2 — Extraction (L2)

**Owns:** `extraction_runs`. **Consumes:** `llm`, `quality.guardrails`, `drl.regulation`. **Events:** none.

```python
def extract(db, raw: RawAnnouncementDTO) -> ExtractionResult           # [service] stores ExtractionRun; public text only
def current_prompt_version() -> str                                     # [pure] e.g. "extraction/v3"  [v1.3]
def normalize(output: ExtractionOutputLLM, source_text: str, reference_date: date,
              regulation: RegulationDTO | None) -> list[NormalizedActivity]                     # [pure]
def parse_local_datetime(value: str, reference_date: date) -> tuple[datetime | None, bool, bool] # [pure] (dt, has_time, year_inferred)
def compute_confidence(a: NormalizedActivity) -> ConfidenceLevel                                  # [pure]
def uncertainty(a: NormalizedActivity) -> tuple[list[UncertainField], bool]                       # [pure]
```

| Input | Output |
|---|---|
| `RawAnnouncementDTO.raw_text`, `.reference_date`, `.url` only | `ExtractionResult(status: ExtractionStatus, prompt_version, activities, ...)` `[v1.3]` |
| Active `RegulationDTO` (for `check_explicit_claims`) | Each activity has `uncertain_fields`, `warnings`, `missing_fields`, `field_evidence` keyed by `ActivityField` `[v1.3]` |

Rules: never raises `LLM*Error` to the caller — returns `status=failed` (`LLMUnavailableError`) or `status=invalid` (`LLMOutputInvalidError`) with `error_message_vi`. At most 5 activities (more → `WarningCode.TOO_MANY_ACTIVITIES`). `needs_user_confirmation = confidence != high or uncertain_fields` (spec §6.6.3). No function accepts a user, profile, schedule or calendar object.

### 10.3 M3 — Quality & test infrastructure (L1)

**Owns:** no tables (`data/golden/`, `reports/eval/`, `tests/` infrastructure). **Consumes at run time:** nothing. Evaluation scripts may call `extraction`, `catalog` (pure dedup functions), `drl.service` (`evaluate_with_rules`).

```python
# app/modules/quality/guardrails.py
def prepare_untrusted_text(text: str, max_chars: int = 20000) -> str           # [pure]
def wrap_untrusted(text: str) -> str                                            # [pure]
def excerpt_in_source(excerpt: str, source_text: str, threshold: int = 90) -> bool   # [pure]
def contains_injected_value(output: dict, injected_markers: list[str]) -> bool        # tests only
# tests/conftest.py helpers
login_as(client, user) · freeze_now(iso: str) · capture_gateway_payloads() · fake_calendar(intervals: list[Interval])
```

Golden item format `[v1.3]`: expected activity attributes use **`NormalizedActivity` attribute names** (date and time may be split as `start_date` / `start_time` for labelling, converted by `golden.py`); `null_fields` uses `NormalizedActivity` attribute names; `should_flag_uncertain: list[ActivityField]`; `expected_category_codes: list[str]`. A JSON Schema `data/golden/item.schema.json` validates every item in CI.

### 10.4 M4 — Regulation (L1) & notifications (L1)

**Owns:** `regulation_versions`, `drl_categories`, `drl_rules`, `regulation_passages`, `notifications`. **Consumes:** `llm` (draft script, P1 passages). **Publishes:** `RegulationActivated`.

```python
# app/modules/drl/regulation.py
def get_active_regulation(db) -> RegulationDTO | None                                         # [service] cached per process
def get_regulation(db, regulation_version_id: UUID) -> RegulationDTO                          # [service]
def map_category_alias(regulation: RegulationDTO, text: str | None) -> str | None             # [pure]
def check_explicit_claims(regulation: RegulationDTO, claims: list[ExplicitDRLClaim]) -> list[UncertainField]   # [pure]
def load_regulation_file(db, path: Path, *, activate: bool, approved_by: str) -> UUID         # [script]
def activate_version(db, regulation_version_id: UUID) -> None                                 # [script] publishes RegulationActivated
def retrieve_rule_passages(db, query: str, k: int = 3) -> list[RulePassage]                   # [service] P1
# app/modules/notifications/service.py
def notify(db, user_id: UUID, type: NotificationType, activity_id: UUID | None, title_vi: str, message_vi: str,
           *, payload: NotificationPayload, due_at: datetime | None = None) -> None           # [service]  [v1.3: typed payload; M4 builds dedupe_key]
def reconcile_reminders(db, user_id: UUID, activity_id: UUID, desired: Sequence[ReminderSpec],
                        *, managed_types: Sequence[NotificationType] = TRACKER_REMINDER_TYPES) -> ReminderReconcileResult  # [service] atomic tracker reminder reconciliation (keep/restore/cancel/create, preserves delivered)
def cancel_pending(db, user_id: UUID, activity_id: UUID, types: list[NotificationType]) -> int # [service] undelivered only
def list_notifications(db, user_id: UUID, unread_only: bool = False, limit: int = 30) -> list[NotificationDTO]
def unread_count(db, user_id: UUID) -> int
def mark_read(db, user_id: UUID, notification_id: UUID) -> None
def mark_all_read(db, user_id: UUID) -> None
# app/modules/notifications/jobs.py
def deliver_due_notifications(now: datetime, *, startup: bool = False) -> int                # [job] every 15 min + start-up
```

Rules: notifications never query activity tables; everything they need to render or expire comes in `payload` (`activity_end_at` for start-up catch-up, `link` for the target page). M4 builds the `dedupe_key` from `type`, `activity_id`, `user_id`, `due_at` and the payload ids in the table below; a duplicate is a silent no-op; a payload missing an id its type needs raises `ValidationError`. Callers never format keys (ADR-16). The text (`title_vi`, `message_vi`) is written by the caller, using the templates in §14.4.

**Dedupe keys built by M4** `[v1.3]` (UUIDs in canonical string form; times as UTC `%Y%m%dT%H%MZ`). The caller fills the payload fields in the "Caller provides" column:

| `NotificationType` | Created by | Caller provides | Key built by M4 | `payload.link` |
|---|---|---|---|---|
| `reminder_deadline` | M8 | `activity_id`, `due_at`, `payload.activity_end_at` | `reminder_deadline:{user}:{activity}:{due_at}` | `/activities/{activity}` |
| `reminder_start` | M8 | `activity_id`, `due_at`, `payload.session_id` (None = whole activity), `payload.activity_end_at` | `reminder_start:{user}:{activity}:{session or "activity"}:{due_at}` | `/activities/{activity}` |
| `time_unknown` | M8 | `activity_id`, `due_at` | `time_unknown:{user}:{activity}` | `/activities/{activity}` |
| `activity_changed` | M8 (changed and cancelled) | `activity_id`, `payload.revision_id`, `payload.changes` | `activity_changed:{user}:{revision}` | `/activities/{activity}` |
| `verification_needed` | M9 | `activity_id`, `payload.task_id` | `verification_needed:{task}` | `/confirm/{activity}` |
| `report_received` | M9 | `activity_id`, `payload.task_id`, `payload.field` | `report_received:{user}:{activity}:{field}` | `/reports/{task}` |

### 10.5 M5 — ĐRL evaluation & scores (L4)

**Owns:** `drl_evaluations`, `drl_award_options`, `score_entries`, `term_targets`, view `activity_drl_filter`. **Consumes:** `llm`, `quality.guardrails`, `drl.regulation`, `catalog`. **Subscribes:** `ActivityPublished`, `ActivityChanged`, `RegulationActivated`. **Publishes:** `UserContextChanged(reason="scores" | "target")`.

```python
# app/modules/drl/service.py
def evaluate_activity(db, activity_id: UUID, *, force: bool = False) -> EvaluationDTO | None   # [service] None if no active regulation
def get_current_evaluation(db, activity_id: UUID) -> EvaluationDTO | None
def get_current_evaluations(db, activity_ids: list[UUID]) -> dict[UUID, EvaluationDTO]
def get_evaluation(db, evaluation_id: UUID) -> EvaluationDTO
def evaluate_with_rules(activity: ActivityDTO, features: list[str], organizer_level: OrganizerLevel,
                        regulation: RegulationDTO) -> list[AwardOptionDTO]                     # [pure]
def compute_useful_gain(evaluation: EvaluationDTO | None, summary: ScoreSummary,
                        role: ParticipantRole = ParticipantRole.PARTICIPANT) -> UsefulGain     # [pure]
def get_score_summary(db, user_id: UUID, term_id: UUID) -> ScoreSummary
def list_score_entries(db, user_id: UUID, term_id: UUID) -> list[ScoreEntryDTO]
def add_score_entry(db, user_id: UUID, term_id: UUID, category_code: str, points: float,
                    source_type: ScoreSource, note: str | None = None) -> ScoreEntryDTO        # self_reported / official only
def update_score_entry(db, user_id: UUID, entry_id: UUID, points: float, note: str | None) -> ScoreEntryDTO
def delete_score_entry(db, user_id: UUID, entry_id: UUID) -> None
def set_target(db, user_id: UUID, term_id: UUID, target_total: float, per_category: dict[str, float] | None = None) -> None
# score sync — called by M8 tracker after every transition, inside the tracker's transaction
def sync_participation_scores(db, snapshot: ParticipationSnapshot) -> None                  # [service] idempotent  [v1.3]
# app/modules/drl/jobs.py
def sweep_unevaluated(now: datetime) -> int                                                 # [job] hourly  [v1.3]
```

| `snapshot.status` | Resulting `score_entries` of this participation (ADR-15) |
|---|---|
| `interested`, `withdrawn`, `missed` | No estimates (existing ones deleted); no official entries |
| `planned`, `registered` | `system_estimated`, `stage=planned`, from `snapshot.evaluation_id` (or the current evaluation of `activity_id` when `None`), for `snapshot.role` |
| `attended` | `system_estimated`, `stage=attended`, same source |
| `confirmed` | Estimates marked `superseded`; `official` entries from `snapshot.official_points` (required, else `ValidationError`) |
| `not_awarded` | Estimates marked `superseded`; no official entries |

M8 never decides which score rows change; M5 does.

Score summary (spec §6.6.8): **expected** = current + `stage=attended` estimates; **potential** = expected + `stage=planned` estimates. All values capped per category and total ≤ 100. `UsefulGain.by_category: dict[str, PointRange]` `[v1.3]`.

Rules: the tagger receives only the public fields listed in §11. Never output points from the LLM. Every `estimated` option references a rule (INV-3). Self-reported or official points above the category max → `ValidationError`.

### 10.6 M6 — Catalog, dedup & revisions (L3)

**Owns:** `activities`, `activity_sessions`, `activity_source_links`, `activity_revisions`. **Reads:** view `activity_drl_filter`. **Consumes:** `llm` (embeddings; P1 change summary), `quality.guardrails`, `core.urls`. **Publishes:** `ActivityPublished`, `ActivityChanged`, `ActivityCancelled`, `ActivityMerged`.

```python
def upsert_from_extraction(db, raw_announcement_id: UUID, activity: NormalizedActivity,
                           submitter_user_id: UUID | None, source_url: str | None,
                           *, batch_activity_count: int | None = None) -> UpsertOutcome   # [1.3.1] see doc 03 §4.4
def create_manual_activity(db, submitter_user_id: UUID, raw_announcement_id: UUID | None,
                           edit: ActivityEdit) -> UpsertOutcome            # ValidationError if title or start date missing
def get_activity(db, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO   # pending → creator only, else NotFoundError
def get_activities(db, ids: list[UUID]) -> list[ActivityDTO]               # published / cancelled only; missing ids skipped
def search_activities(db, query: ActivitySearchQuery) -> Page[ActivitySummaryDTO]
def list_recommendable_activities(db, now: datetime) -> list[ActivityDTO]  # published, not ended, not cancelled
def list_revisions(db, activity_id: UUID) -> list[RevisionDTO]
def find_by_canonical_url(db, url: str, *, viewer_user_id: UUID | None) -> UUID | None    # [v1.3]
def link_source(db, activity_id: UUID, raw_announcement_id: UUID, url: str | None) -> None # [v1.3] idempotent
def publish_activity(db, actor_user_id: UUID, activity_id: UUID, edit: ActivityEdit | None,
                     confirmed_fields: list[ActivityField]) -> ActivityDTO
def merge_into(db, actor_user_id: UUID, from_activity_id: UUID, into_activity_id: UUID,
               field_choices: dict[ActivityField, Literal["existing", "new"]]) -> RevisionDTO | None
def apply_user_changes(db, actor_user_id: UUID | None, activity_id: UUID, edit: ActivityEdit,
                       reason: RevisionReason) -> RevisionDTO | None       # [v1.3: actor may be None for report auto-apply]
def set_cancelled(db, actor_user_id: UUID | None, activity_id: UUID,
                  source_raw_announcement_id: UUID | None) -> RevisionDTO
def reject_activity(db, actor_user_id: UUID | None, activity_id: UUID, reason: RejectReason) -> None
# pure (dedup.py, merge.py)
def dedup_features(activity: NormalizedActivity | ActivityDTO, embedding: list[float] | None,
                   canonical_url: str | None) -> DedupFeatures                                   # [pure] [v1.3]
def similarity(a: DedupFeatures, b: DedupFeatures) -> SimilarityBreakdown                         # [pure]
def decide(sim: SimilarityBreakdown, same_url: bool, dates_disjoint: bool) -> DuplicateDecision   # [pure]
def merge_plan(existing: ActivityDTO, new: NormalizedActivity, same_url: bool) -> MergePlan       # [pure] MergePlan is internal
```

| Situation | `UpsertOutcome` | Event |
|---|---|---|
| DIFFERENT / no candidate, confident | `created=True, status=published, needs_user_confirmation=False` | `ActivityPublished` |
| DIFFERENT / no candidate, uncertain | `created=True, status=pending_confirmation, needs_user_confirmation=True` | — |
| POSSIBLE | `created=True, status=pending_confirmation, candidate_activity_id, similarity, needs_user_confirmation=True` | — |
| SAME, no conflict | `created=False, activity_id=<existing>, changed_fields` | `ActivityChanged` if anything changed |
| SAME, different source with different values | `created=False, conflicts=[...]` (not applied), `needs_user_confirmation=True` | `ActivityChanged` for the applied part only |
| SAME, cancellation notice from a different source | `cancellation_conflict=True`, not applied | — |
| SAME, cancellation notice from the same URL | applied via `set_cancelled` | `ActivityCancelled` |
| Notice (cancel, postpone, unclear) with several possible targets `[1.3.1]` | `created=False, activity_id=<best>, cancellation_conflict=True, notice_target_ids=[<best>, ...]` (at least two, no repeats), not applied, `needs_user_confirmation=True` | — |

Rules: `ActivitySummaryDTO.overall_basis` comes from `activity_drl_filter.overall_basis` `[v1.3]`, `None` when no evaluation. `FieldConflict` includes `existing_display_vi` / `new_display_vi` `[v1.3]`. Never overwrite a non-null value with null; never overwrite a `user`-sourced value except by a user action or a same-URL re-fetch (INV-11). Never auto-merge on title alone. All fields of a new activity start with source `ai`; all fields of a manual activity start with source `user`.

### 10.7 M7 — Google Calendar (L2) & recommendation (L6)

**Owns:** `hidden_activities`, `calendar_connections`, `calendar_busy_intervals`, `calendar_event_links`. **Plan 6 service functions (calendar):** `enable_event_sync`, `disable_event_sync`, `retry_event_sync`, `get_event_sync_status`, `has_event_sync_scope`, `is_event_sync_active`, `event_sync_user_ids`, `reconcile_activity_events`, `remove_activity_events`, `push_pending_events`. **Plan 7 (reminders, column `calendar_connections.reminder_rules`):** `get_reminder_rules(db, user_id)` (defaults when not connected), `is_default_reminder_rules(db, user_id)`, `set_reminder_rules(db, user_id, rules | None)` (no commit, no Google call; `NotFoundError` when not connected, `ValidationError` for 0 or more than 5 rules or duplicates; the caller re-queues with `_backfill_and_push`); tracker calls them only through `tracker/integrations.py` (`resync_calendar_events`, `resync_calendar_for_activity` are the tracker side, §M8). **Plan 7b (cancelled label):** `get_activity_sync_label(db, user_id, activity_id)` returns `off | none | pending | synced | user_deleted` from `calendar_event_links` only (read only, no Google call; `pending_delete` links are ignored). **Plan 7c (reminder fallback):** `reminder_fallbacks(db, user_id, activity, session_ids)` returns the events of this activity whose reminders fell back to the defaults because every custom one fell after the start (`[]` when sync is not active or the rules are the defaults; read only, no Google call). **Calendar consumes:** `core`. **Recommendation consumes:** `catalog`, `drl.service`, `drl.regulation`, `profile`, `tracker`, `calendar`, `verification` (`list_reported_activity_ids`). **Publishes:** `UserContextChanged(reason="calendar")`. **Subscribes:** `UserContextChanged`, `ActivityMerged`.

```python
# app/modules/calendar/service.py
def is_configured() -> bool                                                     # [pure] OAuth id/secret present, or fake mode
def get_connection(db, user_id: UUID) -> CalendarConnectionDTO | None
def start_oauth(user_id: UUID) -> tuple[str, str, str]   # → (authorization_url, state, code_verifier); route stores state + verifier in the session
def finish_oauth(db, user_id: UUID, code: str, state: str, expected_state: str,
                 code_verifier: str) -> CalendarConnectionDTO                   # [service] stores encrypted token, syncs once
def list_calendars(db, user_id: UUID) -> list[CalendarInfo]
def select_calendars(db, user_id: UUID, calendar_ids: list[str]) -> CalendarConnectionDTO   # [service] re-syncs
def sync_busy_intervals(db, user_id: UUID) -> CalendarSyncResult                # [service] now → +60 days; replaces rows
def list_busy_intervals(db, user_id: UUID, start: datetime, end: datetime) -> list[Interval]   # kind=GOOGLE, label=None [v1.3]
def disconnect(db, user_id: UUID) -> None                                       # revoke (best effort) + delete rows
def google_calendar_link(activity: ActivityDTO, session: SessionDTO | None, activity_url: str) -> str | None   # [pure] None if no start time
def build_ics(activity: ActivityDTO, sessions: list[SessionDTO], activity_url: str) -> str                   # [pure]
# app/modules/calendar/jobs.py
def sync_stale_connections(now: datetime) -> int                                # [job] start-up; active and older than 24 h
# app/modules/recommendation/service.py
def check_eligibility(profile: ProfileDTO, constraints: EligibilityConstraints) -> EligibilityResult   # [pure]
def get_recommendations(db, user_id: UUID, filters: RecommendationFilters | None = None) -> RecommendationList
def explain_for_user(db, user_id: UUID, activity_id: UUID) -> RecommendationItem | None
def hide_activity(db, user_id: UUID, activity_id: UUID) -> None                 # clears this user's cache directly
def mark_not_interested(db, user_id: UUID, tag: ActivityTag) -> ProfileDTO      # calls profile.update_profile
# invalidate_user_cache is no longer public [v1.3]; the cache is cleared by the UserContextChanged handler
```

Rules: `GoogleTokens(refresh_token, access_token, scopes, expires_at)` and `GoogleCalendarClient` stay **inside** `app/modules/calendar` (doc 03 §7). Tokens never leave the module and are never logged. Store busy intervals only (INV-13). The `activity_url` argument is built by the caller with `core.urls.activity_url`. `RecommendationItem.components: RankComponents` `[v1.3]` with keys equal to the weights in `data/config/ranking.yaml`. Every item has 2–4 `reasons_vi` and all mandatory `warnings_vi` (spec §6.6.7). The term used is `profile.resolve_term(db, user_id)`.

### 10.8 M8 — Profile & schedule (L4), tracker (L5)

**Owns:** `terms`, `student_profiles`, `busy_slots`, `participations`, `evidence`. **Profile consumes:** `calendar`, `catalog`. **Tracker consumes:** `catalog`, `drl.service`, `notifications`, `profile`, `calendar`. **Subscribes:** `ActivityChanged`, `ActivityCancelled`, `ActivityMerged`. **Publishes:** `UserContextChanged(reason="profile" | "busy_slots" | "participation")`.

```python
# app/modules/profile/service.py
def get_current_term(db) -> TermDTO
def get_term_for(db, when: datetime | None) -> TermDTO
def resolve_term(db, user_id: UUID) -> TermDTO      # [v1.3] profile.current_term_id if set, else get_current_term()
def get_profile(db, user_id: UUID) -> ProfileDTO    # creates an empty profile if missing
def update_profile(db, user_id: UUID, update: ProfileUpdate) -> ProfileDTO
def list_busy_slots(db, user_id: UUID, term_id: UUID) -> list[BusySlotDTO]
def add_busy_slot(db, user_id: UUID, term_id: UUID, slot: BusySlotCreate) -> BusySlotDTO
def delete_busy_slot(db, user_id: UUID, slot_id: UUID) -> None
def get_busy_intervals(db, user_id: UUID, start: datetime, end: datetime,
                       exclude_activity: ActivityDTO | None = None) -> list[Interval]
def detect_conflict(busy: list[Interval], activity: ActivityDTO,
                    selected_session_ids: list[UUID] | None = None) -> ConflictResult        # [pure]
def check_conflict(db, user_id: UUID, activity: ActivityDTO,
                   selected_session_ids: list[UUID] | None = None) -> ConflictResult
def parse_timetable_text(db, user_id: UUID, text: str) -> list[BusySlotCreate]             # P1, LLM; text not stored
# app/modules/tracker/service.py
def track(db, user_id: UUID, activity_id: UUID) -> ParticipationDTO                     # → interested (idempotent)
def transition(db, user_id: UUID, participation_id: UUID, req: TransitionRequest) -> ParticipationDTO
def get_participation(db, user_id: UUID, participation_id: UUID) -> ParticipationDTO
def list_participations(db, user_id: UUID, statuses: list[ParticipationStatus] | None = None) -> list[ParticipationDTO]
def get_participation_for_activity(db, user_id: UUID, activity_id: UUID) -> ParticipationDTO | None
def list_tracker_user_ids(db, activity_id: UUID, statuses: list[ParticipationStatus]) -> list[UUID]
def add_evidence_note(db, user_id: UUID, participation_id: UUID, kind: Literal["note", "link"], text: str) -> None
def add_evidence_file(db, user_id: UUID, participation_id: UUID, data: bytes) -> None   # P1, FEATURE_EVIDENCE_UPLOAD; owner-only; JPEG/PNG/WebP/PDF <= 5 MB by magic bytes; never sent to the LLM
def schedule_reminders_for(db, participation_id: UUID) -> None
```

**Busy interval output** `[v1.3]`:

| Source | `Interval.kind` | `Interval.label` | Displayed as (`ConflictSource`) |
|---|---|---|---|
| Weekly manual slot | `class` | slot label (e.g. `"CTDL"`) or `None` | "Lịch học: CTDL" |
| One-off manual slot | `busy` | slot label or `None` | "Lịch bận: …" |
| Google free/busy | `google` | `None` | "Lịch Google" |
| Another planned/registered activity | `activity` | activity title | "Hoạt động khác: …" |

`ConflictResult.conflicts_with: list[ConflictSource]` `[v1.3]`. Self-conflict rule (ADR-12): drop `google` intervals whose start and end are within ±5 min of a session of `exclude_activity`. Never return `conflict` when times are unknown (spec REC-02).

**Score sync and reminders.** After every successful `track` or `transition`, the tracker builds a `ParticipationSnapshot` of the new state and calls `drl.sync_participation_scores(db, snapshot)` in the same transaction (IO-45) `[v1.3]`.

| Transition | Reminders |
|---|---|
| `track` → `interested` | schedule the registration-deadline reminder |
| → `planned` (from interested; or from withdrawn / missed if the activity has not ended) | schedule deadline and session reminders |
| `planned` → `registered`, or selected sessions changed | reschedule |
| `planned` / `registered` → `attended` | `cancel_pending` |
| `attended` → `confirmed` / `not_awarded` / `missed` (correction) | — |
| `planned` / `registered` → `withdrawn`; `registered` → `missed` | `cancel_pending` |
| `interested` → `withdrawn` | `cancel_pending` |

Allowed transitions are exactly those of spec §6.6.9 and M08 §4; anything else raises `InvalidTransitionError`.

`ParticipationDTO.status_history: list[StatusHistoryEntry]` `[v1.3]`. `evaluation_id_at_planning` is taken from `drl.get_current_evaluation` at the moment of `→ planned`. A participation's `term_id` = `get_term_for(activity.start_at)`, or `resolve_term(user)` when the start is unknown.

### 10.9 M9 — Ingestion (L5) & verification (L5)

**Owns:** `raw_announcements`, `verification_tasks`, `activity_feedback`. **Consumes:** `extraction`, `catalog`, `notifications`, `quality.guardrails`, `core.urls`, `llm` (P1 poster). **Subscribes:** `ActivityMerged`.

```python
# app/modules/ingestion/service.py
def submit_text(db, user_id: UUID, text: str, source_url: str | None = None) -> SubmissionDTO    # [service, commits] schedules pipeline
def submit_url(db, user_id: UUID, url: str) -> SubmissionDTO                                     # [service, commits]
def submit_poster(db, user_id: UUID, image: bytes, mime: str) -> SubmissionDTO                   # [service, commits] P1
def refetch_activity_source(db, user_id: UUID, activity_id: UUID) -> SubmissionDTO               # [service, commits] [v1.3 label]
def get_submission(db, user_id: UUID, raw_announcement_id: UUID) -> SubmissionDTO
def get_raw_text(db, raw_announcement_id: UUID) -> str | None                                    # public text only
def fetch_url(url: str) -> FetchResult                                                           # [service] takes no db (network only); SSRF-guarded  [v1.3 type]
def process_raw_announcement(raw_announcement_id: UUID) -> None                                  # [background] own session; idempotent; body in pipeline.py
# app/modules/verification/service.py
def create_task(db, user_id: UUID, type: VerificationTaskType, activity_id: UUID, payload: VerificationPayload,
                candidate_activity_id: UUID | None = None, raw_announcement_id: UUID | None = None) -> VerificationTaskDTO
def list_open_tasks(db, user_id: UUID) -> list[VerificationTaskDTO]
def get_confirmation_view(db, user_id: UUID, activity_id: UUID) -> ConfirmationView
def submit_confirmation(db, user_id: UUID, activity_id: UUID, answer: ConfirmationAnswer) -> ConfirmationResult
def submit_feedback(db, user_id: UUID, activity_id: UUID, kind: FeedbackKind,
                    field: ActivityField | None = None, suggested_value: str | None = None) -> FeedbackSummary
def get_feedback_summary(db, activity_id: UUID, viewer_user_id: UUID | None) -> FeedbackSummary
def list_reported_activity_ids(db, activity_ids: list[UUID]) -> list[UUID]     # [v1.3] activities showing the report banner; for M7 warnings
def answer_report(db, user_id: UUID, task_id: UUID, decision: ReportDecision) -> ConfirmationResult
# app/modules/verification/jobs.py
def expire_tasks(now: datetime) -> int                                                           # [job] hourly + start-up
```

**Pipeline output mapping** (spec W1, M09 §7):

| `ExtractionResult` / `UpsertOutcome` | Tasks for the submitter | `PipelineOutcome.kind` |
|---|---|---|
| `status=not_activity` | — | `not_activity` |
| `status=failed` / `invalid` | — | `failed` |
| created, `published` | — | `created_published` |
| created, `pending_confirmation`, no candidate | `uncertain_fields` | `needs_confirmation` |
| created, `pending_confirmation`, with candidate | `possible_duplicate` (+ `uncertain_fields` if any) | `needs_confirmation` |
| `created=False`, no conflicts | — | `merged` |
| `created=False`, `conflicts` or `cancellation_conflict` | `conflicting_update` | `merged_needs_confirmation` |
| notice (`notice.kind != none`), one target, same source | — (M6 cancels or applies the new schedule) | `merged` |
| notice, target ambiguous or from another source | `conflicting_update` with `notice_kind`, `notice_target_ids` (from `UpsertOutcome.notice_target_ids`), `notice_edit` `[1.3.1]` | `merged_needs_confirmation` |
| notice, `NoticeTargetNotFoundError` | — | `notice_target_not_found` (`activity_id=None`, reason in `message_vi`) `[1.3.1]` |
| same `content_hash` already `done` with `current_prompt_version()` | — (call `catalog.link_source` for each linked activity) | `reused_previous` |

`[1.3.1]` M9 reads `len(extraction_res.activities)` once before the loop and passes it as `batch_activity_count` on every `upsert_from_extraction` call (a three-session activity is still 1). It catches `NoticeTargetNotFoundError` outside the SAVEPOINT of IO-48 and records a `PipelineOutcome(kind=notice_target_not_found, activity_id=None)`; that case is neither `failed` nor a confirmation task, and the catalog is unchanged. `submit_confirmation` reads `notice_action`, never `field_choices[STATUS]`.

Rules: canonicalize every URL with `core.urls.canonicalize_url`. A URL already in the catalog (`catalog.find_by_canonical_url`) is shown instead of re-submitted. Store `ExtractionResult.prompt_version` in the new column `raw_announcements.extraction_prompt_version` `[v1.3]` so reuse can be checked without reading M2's tables. `create_task` sends `verification_needed` with `payload.task_id` (M4 builds the key, §10.4). Report keys come from `report_fields.yaml` and are `ActivityField` values (IO-27). `VerificationPayload.suggestions` and `FieldReportSummary.suggestions` are `list[Suggestion]` `[v1.3]`. When the submitter has deleted their account, auto-apply calls `catalog.apply_user_changes(actor_user_id=None, reason=report_correction)`.

---

## 11. LLM input allowlist (privacy)

**IO-57** A prompt builder accepts a public DTO and copies **only** the fields listed here into `user_content`. Untrusted announcement-derived text always goes through `prepare_untrusted_text` and `wrap_untrusted`.

| `LLMPurpose` | Owner | Allowed input | Forbidden |
|---|---|---|---|
| `extraction` | M2 | `RawAnnouncementDTO.raw_text`, `.reference_date`; `ActivityTag` vocabulary | `submitted_by`, any user data |
| `drl_tagger` | M5 | `ActivityDTO.title`, `summary`, `organizer`, `format`, `roles_offered`, `tags`, `explicit_drl`; `RegulationDTO.features` | `created_by`, `confirmed_by`, field sources, feedback |
| `embedding` | M6 (and M4 P1, M7 P1) | `title + " — " + summary` of an activity; regulation passages (P1); tag **labels** from the vocabulary (P1 REC-05) | profile, interests linked to a user, any personal text |
| `regulation_draft` | M4 (script) | the official regulation text | anything else |
| `change_summary` (P1) | M6 | `FieldChange` values of public fields | `changed_by` |
| `poster` (P1) | M9 | the uploaded image bytes | user identity |
| `timetable` (P1) | M8 | the pasted timetable text only, with a warning; `cacheable=False`; `user_id` set | profile, existing slots, calendar |

Never send: email, names, profiles, busy slots, calendar intervals or tokens, scores, targets, participations, feedback, notifications, evidence (spec §6.7, architecture §9). M3's privacy suite enforces this with `capture_gateway_payloads()`.

---

## 12. Contract additions `[v1.3]`

### 12.1 Enums (`app/contracts/enums.py`)

```python
class ExtractionStatus(StrEnum):  OK="ok"; NOT_ACTIVITY="not_activity"; INVALID="invalid"; FAILED="failed"
class LLMPurpose(StrEnum):        EXTRACTION="extraction"; DRL_TAGGER="drl_tagger"; EMBEDDING="embedding"
                                  REGULATION_DRAFT="regulation_draft"; POSTER="poster"; TIMETABLE="timetable"
                                  CHANGE_SUMMARY="change_summary"
class LLMCallStatus(StrEnum):     OK="ok"; INVALID_OUTPUT="invalid_output"; ERROR="error"; TIMEOUT="timeout"; RATE_LIMITED="rate_limited"
class FeedbackStatus(StrEnum):    OPEN="open"; APPLIED="applied"; KEPT="kept"
class RegulationStatus(StrEnum):  DRAFT="draft"; ACTIVE="active"; ARCHIVED="archived"
class TermScope(StrEnum):         SEMESTER="semester"; SCHOOL_YEAR="school_year"
class BusySlotKind(StrEnum):      WEEKLY="weekly"; ONE_OFF="one_off"
class BusySlotSource(StrEnum):    MANUAL="manual"; TIMETABLE_IMPORT="timetable_import"
class EvidenceKind(StrEnum):      NOTE="note"; LINK="link"; FILE="file"
class IntervalKind(StrEnum):      CLASS="class"; BUSY="busy"; GOOGLE="google"; ACTIVITY="activity"
class ScoreStage(StrEnum):        PLANNED="planned"; ATTENDED="attended"
class UncertaintyCode(StrEnum):   # the fixed list (also in doc 03 §2)
    MISSING="missing"; YEAR_INFERRED="year_inferred"; DATE_UNPARSEABLE="date_unparseable"
    END_BEFORE_START="end_before_start"; EXCERPT_NOT_FOUND="excerpt_not_found"
    CONTRADICTORY_VALUES="contradictory_values"; POINTS_OVER_CATEGORY_MAX="points_over_category_max"
    CATEGORY_UNMAPPED="category_unmapped"; CAMPUS_UNMAPPED="campus_unmapped"
class WarningCode(StrEnum):       # initial list from spec §6.6.3 and M02 §7–8; additions: additive change, M1 approves
    TITLE_MISSING="title_missing"; TOO_MANY_ACTIVITIES="too_many_activities"; TEXT_TRUNCATED="text_truncated"
    YEAR_INFERRED="year_inferred"; DATE_UNPARSEABLE="date_unparseable"; CONTRADICTORY_VALUES="contradictory_values"
    END_SWAPPED="end_swapped"; END_DROPPED="end_dropped"; SESSION_OUTSIDE_RANGE="session_outside_range"
    DEADLINE_AFTER_START="deadline_after_start"; POINTS_INVALID="points_invalid"
    POINTS_OVER_CATEGORY_MAX="points_over_category_max"; CATEGORY_UNMAPPED="category_unmapped"
    EXCERPT_NOT_FOUND="excerpt_not_found"; TAG_DROPPED="tag_dropped"; CAMPUS_UNMAPPED="campus_unmapped"
    FACULTY_UNMAPPED="faculty_unmapped"; URL_INVALID="url_invalid"
```

New in 1.3.1:

```python
class NoticeKind(StrEnum):    NONE="none"; CANCELLED="cancelled"; POSTPONED="postponed"; UNCLEAR="unclear"
class NoticeAction(StrEnum):  KEEP="keep"; CANCEL="cancel"; POSTPONE="postpone"
# PipelineOutcomeKind gains NOTICE_TARGET_NOT_FOUND="notice_target_not_found"
```

`BusySlotDTO.kind/source`, `ExtractionResult.status`, the `EvidenceKind` literal of `add_evidence_note` and `RegulationDTO.term_scope` switch from `Literal` to these enums. A `StrEnum` compares equal to its string, so stored values do not change.

### 12.2 DTOs

```python
# common.py
class CurrentUser(BaseModel):     id: UUID; email: str; display_name: str | None   # email shown only to its owner
class Interval(BaseModel):        start: datetime; end: datetime; kind: IntervalKind; label: str | None = None
class ConflictSource(BaseModel):  kind: IntervalKind; label: str | None
class UncertainField(BaseModel):  field: ActivityField; code: UncertaintyCode; message_vi: str
class FieldWarning(BaseModel):    field: ActivityField | None; code: WarningCode; message_vi: str   # None = whole activity
class PointRange(BaseModel):      min: float; max: float
class Suggestion(BaseModel):      value: str; users: int

# extraction.py
class ExtractionResult(BaseModel):
    raw_announcement_id: UUID; extraction_run_id: UUID | None; prompt_version: str
    status: ExtractionStatus; is_activity: bool; detection_reason: str | None
    activities: list[NormalizedActivity]; error_message_vi: str | None = None
# NormalizedActivity / ActivityDTO: missing_fields: list[ActivityField]; field_evidence: dict[ActivityField, str]

# ingestion.py
class FetchResult(BaseModel):
    status: FetchStatus; text: str | None; final_url: str | None; published_date: date | None
    error_code: str | None; error_vi: str | None          # error_code ∈ {UNSUPPORTED_SOURCE, FETCH_FAILED, BLOCKED_URL}

# activity.py
class DedupFeatures(BaseModel):
    activity_id: UUID | None; title: str; summary: str | None; organizer: str | None
    start_at: datetime | None; end_at: datetime | None; session_starts: list[datetime]
    location_text: str | None; campus_code: str | None; online_platform: str | None
    canonical_url: str | None; embedding: list[float] | None
class FieldChange(BaseModel):     field: ActivityField; old: JsonValue; new: JsonValue
class FieldConflict(BaseModel):
    field: ActivityField; existing: JsonValue; new: JsonValue; existing_source: ValueSource
    existing_display_vi: str; new_display_vi: str

# verification.py
# VerificationPayload.suggestions: list[Suggestion]; FieldReportSummary.suggestions: list[Suggestion]

# drl.py
class UsefulGain(BaseModel):
    min: float; max: float; by_category: dict[str, PointRange]; full_categories: list[str]; uncertain: bool
# ScoreEntryDTO: + stage: ScoreStage | None   (None for self_reported / official)
class ParticipationSnapshot(BaseModel):
    participation_id: UUID; user_id: UUID; term_id: UUID; activity_id: UUID
    status: ParticipationStatus; role: ParticipantRole; evaluation_id: UUID | None
    official_points: list[OfficialPoints] | None = None          # required when status=confirmed

# profile.py
class ConflictResult(BaseModel):
    status: ConflictStatus; feasible_session_ids: list[UUID]; conflicting_session_ids: list[UUID]
    conflicts_with: list[ConflictSource]; message_vi: str

# recommendation.py
class RankComponents(BaseModel):  drl: float; preference: float; schedule: float; location: float; urgency: float; certainty: float
# RecommendationItem.components: RankComponents
class ActivityCardExtras(BaseModel):                       # input of the activity_card macro (doc 03 §3.9)
    conflict: ConflictResult | None = None; useful_gain: UsefulGain | None = None
    reasons_vi: list[str] = []; warnings_vi: list[str] = []

# tracker.py
class StatusHistoryEntry(BaseModel): status: ParticipationStatus; at: datetime
# ParticipationDTO.status_history: list[StatusHistoryEntry]

# notifications.py
class NotificationPayload(BaseModel):
    link: str | None = None; task_id: UUID | None = None; session_id: UUID | None = None
    revision_id: UUID | None = None; field: ActivityField | None = None
    activity_end_at: datetime | None = None; changes: list[FieldChange] = []
# NotificationDTO.payload: NotificationPayload
```

### 12.3 Version strings

| Thing | Format | Example |
|---|---|---|
| Prompt version | `<purpose>/v<N>` | `extraction/v3` |
| Evaluator version | `rules-<semver>+drl_tagger/v<N>` | `rules-1.2.0+drl_tagger/v2` |
| Contracts | semver in `CONTRACTS_VERSION` | `1.3.2` |
| CLI `--prompt-version` | full prompt version | `--prompt-version extraction/v3` |

---

## 13. Stubs and fixtures

| ID | Rule |
|---|---|
| IO-58 | `[v1.3]` Until replaced, a stub's body is `return load_fixture(<ReturnDTO>, "<case>")` (or `[]` / `None` where the contract allows). Stubs never raise `NotImplementedError` from Day 3 on. |
| IO-59 | `[v1.3]` Contract fixtures live in `tests/fixtures/contracts/<DTOName>/<case>.json`, are written with `model_dump(mode="json")` and are validated in CI. M3 owns the folder; each owner adds cases for their DTOs. |
| IO-60 | Fixtures contain synthetic or public data only. No real student data, no real calendar data (spec §6.7, planning 03 §4). |
| IO-61 | Fake LLM outputs live in `tests/fixtures/llm/<purpose>/<sha>.json`; the fake Google client reads `tests/fixtures/calendar/default.json` (dates relative to next Monday). |

---

## 14. Routes, partials and pages

### 14.1 Route I/O

| ID | Rule |
|---|---|
| IO-62 | A route parses form data into a contract input DTO in `web.py`, calls services, and renders a template. No business rules in routes or templates. |
| IO-63 | Full pages extend `base.html`. Partials (`/partials/...`) return a fragment only, accept only path IDs and the current user, and render their own empty and error state ("Không tải được phần này"). One failing partial never breaks the page. |
| IO-64 | Form errors → status 422 with the same form re-rendered and `details` shown per field. HTMX success → a fragment; non-HTMX success → redirect (303). |
| IO-65 | Every POST checks CSRF. Public routes are `/`, `/login`, `/register`, `/register/confirm`, `/forgot-password`, `/reset-password`, `/health`, `/privacy`, `/terms` and static assets. All other routes require `require_user`. `app/main.py` enforces both: a global CSRF dependency, and every module router is included with `dependencies=[Depends(require_user)]`; `tests/integration/test_authz.py` fails when a route skips it (T1.5). |

### 14.2 Cross-module UI events (`HX-Trigger`) `[v1.3]`

When a route changes state that another module's partial shows, it returns `HX-Trigger: <event>`. Partials that depend on that state listen with `hx-trigger="<event> from:body"` and reload themselves.

| Event | Sent by route (owner) | Typical listeners |
|---|---|---|
| `profileSaved` | `POST /profile`, `POST /onboarding/1` (M8) | onboarding step navigation, "Dành cho bạn" (M7) |
| `busySlotsChanged` | `POST /profile/busy-slots*` (M8) | conflict badge (M8), "Dành cho bạn" (M7) |
| `scoresSaved` | `POST /scores*` (M5) | onboarding step 2 "Tiếp tục" button (M8), dashboard (M5) |
| `targetSaved` | `POST /target` (M5) | onboarding, dashboard |
| `calendarChanged` | `POST /calendar/*` (M7) | onboarding step 3 preview (M8), conflict badge (M8) |
| `participationChanged` | `POST /tracker/*` (M8) | add-to-calendar (M7), "Dành cho bạn" (M7), track button (M8) |
| `feedbackSent` | `POST /activities/{id}/feedback` (M9) | feedback panel (M9) |
| `notificationsChanged` | `POST /notifications/*` (M4) | bell (M4) |

### 14.3 Returning to a page

Flows that leave and come back (Google OAuth from onboarding step 3; login redirect) carry a `next` path. Validate it with `core.urls.safe_next`: it must start with a single `/` and match one of: `/`; `/onboarding`, `/calendar`, `/tracker`, `/recommendations`, `/dashboard`, `/tasks`, `/profile`, `/submit`, `/regulation`, `/notifications`, `/activities` (each the path itself or anything below it, never a longer name such as `/dashboardevil`); `/submissions/`, `/confirm/`, `/reports/` (a prefix with something after it, because these routes take an id) `[v1.3.2, CR-40]`. It is rejected when it contains `//` at the start, an absolute URL, a backslash, a control character, a `.` or `..` segment, or `%2e`, `%2f`, `%5c`. Otherwise use the default. Adding a path to this list is a contract change. The OAuth route stores the validated `next` in the signed session before redirecting to Google.

### 14.4 Labels and notification texts

All Vietnamese labels follow `modules/Frontend_and_User_Interface.md` §5 exactly. Conflict sources add "Lịch bận" for one-off slots and show details after a colon ("Lịch học: CTDL", "Hoạt động khác: Ngày hội X") `[v1.3]`. Notification titles and messages are built by the creating module from templates kept in its own module folder, using values from `NotificationPayload`, never from other modules' tables.

---

## 15. Data and configuration files

| File | Owner | Format rule | Read by |
|---|---|---|---|
| `data/vocab/activity_tags.yaml` | M2 (M8 reviews) | keys == `ActivityTag` values; Vietnamese labels | M2, M7, M8, templates |
| `data/vocab/activity_fields.yaml` `[v1.3]` | M1 | keys == `ActivityField` values; Vietnamese labels | templates (`field_label`), M9 forms |
| `data/vocab/report_fields.yaml` | M9 | keys ⊆ `ActivityField`; no "Khác" entry `[v1.3]` | M9 |
| `data/vocab/campuses.yaml`, `faculties.yaml` | M2 drafts, M8 reviews | code → name + aliases | M2, M7, M8 |
| `data/regulation/*.yaml` | M4 (M5 co-signs) | `RegulationFile` model (M04 §4) | M4 loader only |
| `data/config/dedup.yaml` | M6 | weights + thresholds (spec §6.6.4) | M6 |
| `data/config/ranking.yaml` | M7 | weight keys == `RankComponents` fields | M7 |
| `data/config/reminders.yaml` | M8 | offsets in hours/days (spec §6.6.11) | M8 |
| `data/config/verification.yaml`, `ingestion.yaml` | M9 | expiry days, report threshold, limits, unsupported domains | M9 |
| `prompts/<purpose>/vN.md` | prompt owner | front matter `purpose`, `version` (= `<purpose>/vN`), `model_notes` | gateway `load_prompt` |
| `data/golden/items/*.json` | M3 | validated by `data/golden/item.schema.json` `[v1.3]` | M3 harness |

**IO-66** Thresholds, weights and vocabularies are read from these files, never hard-coded (architecture P9). Only the owner edits a file; others open an issue.

---

## 16. Changes against v1.2 (contract change request)

CR-01 to CR-34 were adopted on 2026-11-14 to 2026-11-16 (`CONTRACTS_VERSION = "1.3.0"`); CR-35 to CR-39 on 2026-11-22 (`"1.3.1"`); CR-40 on 2026-11-30 (`"1.3.2"`). Further changes follow doc 03 §10.

| CR | Change | Type | Affected | Proposal ref |
|---|---|---|---|---|
| CR-01 | `CurrentUser` DTO | Additive | M1, all routes | D-1 |
| CR-02 | `FetchResult` DTO | Additive | M9 | D-2 |
| CR-03 | `DedupFeatures` DTO + `dedup_features()` | Additive | M6, M3 | D-3 |
| CR-04 | Event classes (§7.1) incl. `changes` on `ActivityChanged`, `revision_id` on `ActivityCancelled`, `actor_user_id` on catalog events | Additive | M6, M5, M8, M7, M9 | D-6, D-15 |
| CR-05 | Error classes (§8.1) + `INVALID_STATE` | Additive | all | D-7, D-33 |
| CR-06 | `ExtractionResult.prompt_version`, `current_prompt_version()`; column `raw_announcements.extraction_prompt_version text null` | Additive (schema) | M2, M9 | D-8 |
| CR-07 | `catalog.link_source`, `catalog.find_by_canonical_url` | Additive | M6, M9 | D-9, D-10 |
| CR-08 | `core.urls.canonicalize_url`, `activity_url`, `safe_next` | Additive | M1, M6, M9, M7 | D-11, D-39, D-41 |
| CR-09 | `sync_participation_scores(snapshot)` + `ParticipationSnapshot` replace `on_participation_attended`, `on_participation_unattended`, `record_official_result` | Breaking | M5, M8 | D-12, D-14 |
| CR-10 | `sweep_unevaluated(now)` | Additive | M5 | D-13 |
| CR-11 | `score_entries.stage`; `ScoreEntryDTO.stage` (planned estimates stored by M5) | Breaking (schema) | M5 | D-14 |
| CR-12 | `profile.resolve_term` and the term rule | Additive | M8, M5, M7 | D-16 |
| CR-13 | `ActivityField` everywhere (`FieldWarning.field`, `missing_fields`, `field_evidence`, `FieldChange.field`) | Breaking | M2, M6, M9, M3 | D-17 |
| CR-14 | `UncertaintyCode`, `WarningCode`; `FieldWarning.message` → `message_vi` | Breaking | M2, M6, M9 | D-18, D-19 |
| CR-15 | `report_fields.yaml` keys ⊆ `ActivityField`; `activity_fields.yaml` | Additive (data) | M9, M1 | D-20, D-23 |
| CR-16 | Golden format naming + JSON Schema | Additive (data) | M3, M2 | D-21 |
| CR-17 | `Interval.kind`, `ConflictSource`, `ConflictResult.conflicts_with` type; "Lịch bận" label | Breaking | M8, M7 | D-22 |
| CR-18 | `NotificationPayload` (+ `field`); M4 builds `dedupe_key` from type + payload; `notify` no longer takes `dedupe_key` | Breaking | M4, M8, M9 | D-24 |
| CR-19 | `StatusHistoryEntry`, `FieldConflict` display strings + `JsonValue`, `Suggestion`, `RankComponents`, `UsefulGain.by_category: dict[str, PointRange]` | Breaking | M8, M6, M9, M7, M5 | D-25 to D-28 |
| CR-20 | View `activity_drl_filter` + column `overall_basis`; catalog stops calling M5 | Breaking (schema) | M5, M6 | B.3 |
| CR-21 | `UserContextChanged` replaces `CalendarSynced` and public `invalidate_user_cache` | Breaking | M7, M5, M8 | B.3 |
| CR-22 | Login does not decide about onboarding: it redirects to `/` (or to a `next` accepted by `safe_next`, T1.5); the home route handles the onboarding redirect | Behavior | M1, M7 | B.3 |
| CR-23 | Kind labels on every function (`commits` on `refetch_activity_source`); gateway own session; pipeline savepoints | Clarification | M1, M9 | D-29 to D-31 |
| CR-24 | Permission-check ownership (§9); `apply_user_changes(actor_user_id: UUID \| None)` | Clarification + additive | M6, M9 | D-32, D-34 |
| CR-25 | New enums (§12.1) replacing `Literal`s | Additive | all | D-37 |
| CR-26 | Version string formats (§12.3) | Clarification | M1, M2, M5, M3 | D-38 |
| CR-27 | `HX-Trigger` event names, `ActivityCardExtras` | Additive (UI) | all page owners | D-39, D-40 |
| CR-28 | `ActivityField.STATUS` not used in `FieldConflict` (IO-26) | Clarification | M6, M9 | D-35 |
| CR-29 | `create_manual_activity` validation owned by M6 | Clarification | M6, M9 | D-36 |
| CR-30 | Explicit drl entry files (`drl/regulation.py` for M4, `drl/service.py` for M5) | Clarification | M4, M5 | — |
| CR-31 | `verification.list_reported_activity_ids` for M7's mandatory "reported" warning | Additive | M9, M7 | — |
| CR-32 | `DomainEvent.occurred_at: datetime \| None = None`; `publish()` fills it with `model_copy` | Clarification | M1 (T1.4), all subscribers | T1.2 |
| CR-33 | `ActivityCardExtras` lives in `recommendation.py` (doc 03 §3.9); the comment in §12.2 is corrected | Clarification | M7 and the page owners | T1.2 |
| CR-34 | `common.FrozenModel` base; `LLM_FIELD_KEYS`, `SIGNIFICANT_FIELDS`, `DRL_RELEVANT_FIELDS` as read-only constants; `FIELD_COLUMNS[sessions] = ("activity_sessions",)` | Clarification + additive | M1, M6, M2 | T1.2 |
| CR-35 | `upsert_from_extraction(..., *, batch_activity_count: int \| None = None)`; the same-URL shortcut only for a one-activity batch (doc 03 §4.4) | Additive | M6, M9 (M2 unchanged) | M6 request 2026-11-21 |
| CR-36 | `NoticeKind`, `LLMNotice`, `ActivityNotice`, `NormalizedActivity.notice` (legacy flag read rule), `LLMActivity.notice`, `LLM_FIELD_KEYS[STATUS]`; prompt `extraction/v4` | Additive | M2, M6, M9 | M6 request 2026-11-21 |
| CR-37 | `NoticeTargetNotFoundError` (`NOTICE_TARGET_NOT_FOUND`, 422) and `PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND` | Additive | M6, M9 | M6 request 2026-11-21 |
| CR-38 | `NoticeAction`, `ConfirmationAnswer.notice_action` / `notice_target_activity_id`, `VerificationPayload.notice_kind` / `notice_target_ids` / `notice_edit`; `cancellation` kept as a compatibility flag | Additive | M9, M6 | M6 request 2026-11-21 |
| CR-39 | `UpsertOutcome.notice_target_ids` (several possible targets of a notice; validated: empty or at least two different ids, first = `activity_id`, `created=False`, `cancellation_conflict=True`) | Additive | M6, M9 | M1 follow-up 2026-11-22 |
| CR-40 | `core.urls.safe_next` list (§14.3) adds `/dashboard`, `/tasks`, `/profile`, `/submit`, `/regulation`, `/notifications`, `/activities` (list page) and the prefixes `/submissions/`, `/confirm/`, `/reports/`; every rejection rule unchanged (A8, `decisions.md`) | Additive | M1; M7, M8, M9 (callers; no code change) | UI PoC handoff 2026-11-30 |

"Proposal ref" points to `docs/archive/IO_Unification_Proposal.md`.

---

## 17. Automated enforcement

M3 adds these tests to CI (standard library only, no new dependency):

| Test | Checks | Rules |
|---|---|---|
| `tests/contract/test_signatures.py` | `inspect.signature` of every public function in every entry file vs the snapshot `tests/contract/signatures.txt` | IO-01, IO-12 |
| `tests/contract/test_layering.py` | AST scan of `app/` imports vs §2 | IO-02, IO-05, IO-13, IO-15, IO-17 |
| `tests/contract/test_fixtures.py` | every file in `tests/fixtures/contracts/` validates against its DTO | IO-12, IO-59 |
| `tests/contract/test_vocab_sync.py` | YAML keys vs `ActivityTag`, `ActivityField`; `ranking.yaml` keys vs `RankComponents` | IO-27, IO-66 |
| `tests/contract/test_events.py` | every event class has ≥ 1 registered subscriber; handlers swallow exceptions | IO-51 |
| `tests/contract/test_enum_checks.py` | DB `CHECK` lists equal enum values | IO-38 |
| `tests/integration/test_privacy.py` (exists) | gateway payloads contain no personal values | IO-10, IO-57 |
| `tests/integration/test_authz.py` (M1) | every non-public route depends on `require_user` and redirects an anonymous visitor to `/login`; every registered `AuthzCase` gives another user a 404 that looks like the 404 of a missing id | IO-54, IO-65 |

Changing `signatures.txt` requires M1's approval through CODEOWNERS.

---

## 18. Checklist for the AI before you finish a task

- [ ] I only edited files my module doc §12 allows; I did not edit `app/contracts/`, migrations or other modules.
- [ ] Every public function I wrote matches its signature in §10 / doc 03 exactly, and its docstring starts with its kind label.
- [ ] Inputs and outputs are contract DTOs, enums or primitives; no ORM objects, `dict`, `Any` or tuples cross the boundary.
- [ ] I call only the modules listed under "Consumes" for my module; no imports from higher layers; no lazy imports.
- [ ] I query only my module's tables (IO-04).
- [ ] Field references use `ActivityField`; unknown values are `None`; times are aware UTC from `timeutil.now()`.
- [ ] I do not commit unless the contract says `commits`; side effects on other modules go through events published after commit.
- [ ] Errors are classes from §8.1 with Vietnamese `message_vi`; 404 vs 403 follows IO-54.
- [ ] Any LLM call passes only the fields allowed for its purpose in §11.
- [ ] Stubs and fixtures validate against their DTOs.
- [ ] If I needed something that is not in this document or doc 03, I stopped and described the contract change instead of inventing it.
