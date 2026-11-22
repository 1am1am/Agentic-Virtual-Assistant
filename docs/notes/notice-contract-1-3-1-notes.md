# Contracts 1.3.1 — cancel / postpone notices and batch size (notes for M2, M6, M9)

| Item | Value |
|---|---|
| Author | M1 (contract custodian), 2026-11-22 |
| About | M6's request of 2026-11-21 (one link with several activities; cancel and postpone share one flag) |
| Change type | Additive (doc 03 §10 step 3: M1 approves; M2, M6, M9 are informed). `CONTRACTS_VERSION = "1.3.1"` |
| Checked against | the repository snapshot given to M1 on 2026-11-21 (zip, no git metadata, commit not recorded). M9's pipeline and verification service were not in that snapshot (stubs only), so the M9 side is not checked against code. Re-check against `main` before merging |
| Change list | `CHANGELOG.md` 1.3.1; doc 03 §2, §3.2, §3.5, §4.4, §9; IO rules §4 (IO-26), §8.1, §10.6, §10.9, §12.1, §16 (CR-35 to CR-38) |

## What changed in the code (`app/contracts/`, `app/core/errors.py`)

| Where | Change |
|---|---|
| `enums.py` | `NoticeKind` (none, cancelled, postponed, unclear); `NoticeAction` (keep, cancel, postpone); `PipelineOutcomeKind.NOTICE_TARGET_NOT_FOUND` |
| `extraction.py` | `LLMNotice`; `LLMActivity.notice` (Python default `kind=none`, required for Gemini); `ActivityNotice`; `NormalizedActivity.notice` |
| `activity.py` | `LLM_FIELD_KEYS[STATUS] = ("is_cancellation_notice", "notice")` |
| `activity.py` | also `UpsertOutcome.notice_target_ids` (several possible targets of a notice, best first) |
| `verification.py` | `VerificationPayload.notice_kind`, `notice_target_ids`, `notice_edit`; `ConfirmationAnswer.notice_action`, `notice_target_activity_id` |
| `core/errors.py` | `NoticeTargetNotFoundError` (`NOTICE_TARGET_NOT_FOUND`, 422) |
| `llm/schema.py` | `to_gemini_schema()` lists every property as required |
| M6 public function | `upsert_from_extraction(..., *, batch_activity_count: int \| None = None)` (the signature snapshot changes together with M6's code) |

## Reading old data

| Old data | Reads as |
|---|---|
| `NormalizedActivity` without `notice`, flag false | `notice.kind = none` |
| `NormalizedActivity` without `notice`, flag true | `notice.kind = unclear`, no `original_*` |
| `VerificationPayload` with `cancellation = true`, no `notice_kind` | `notice_kind = unclear`, `notice_target_ids = []` (the task's `activity_id` is the only target) |
| `LLMActivity` without `notice` (prompt `extraction/v3`) | `notice.kind = none` |

New data must agree: `is_cancellation_notice` is true exactly when `notice.kind != none`; `cancellation` is true exactly when `notice_kind` is set. Both DTOs reject a mismatch. Prompt version and cache: the LLM cache key contains the prompt version, so `extraction/v4` never reads `v3` entries.

## Who does what

| Owner | Work |
|---|---|
| **M2** | Add `notice` to the prompt `extraction/v4` (new version file and an evaluation report, AGENTS §4.9); map `LLMNotice` to `ActivityNotice` (parse `original_*` with `parse_local_datetime`); reconcile the LLM's `is_cancellation_notice` and `notice.kind`: if they disagree use `unclear` and add `WarningCode.CONTRADICTORY_VALUES`; set the flag from the kind; regenerate the fake fixtures. Keep returning the list of activities |
| **M6** | Add `batch_activity_count` (keyword-only, `None` = unknown; `bool`, non-int → `TypeError`; `<= 0` → `ValueError`); use the same-URL shortcut only for a batch of 1; find a notice's target by `notice.original_*`; when several activities fit, return `created=False, activity_id=<best>, cancellation_conflict=True, notice_target_ids=[<best>, ...]` and apply nothing; a postponement with no `start_at` keeps the current schedule; raise `NoticeTargetNotFoundError` when no target is found. Update `tests/contract/signatures.txt` in the same PR |
| **M9** | Read `len(extraction_res.activities)` once and pass it on every call; catch `NoticeTargetNotFoundError` outside the SAVEPOINT and record `PipelineOutcome(kind=notice_target_not_found, activity_id=None, message_vi=...)`; build the notice task payload (`notice_kind`; `notice_target_ids` copied from `UpsertOutcome.notice_target_ids`; `notice_edit` from the activity's new schedule); in `submit_confirmation` check task owner and target, then call `set_cancelled` (cancel), `apply_user_changes(reason=conflict_resolution)` with `notice_edit` (postpone) or nothing (keep); never read `field_choices[STATUS]` |

## Shared sample cases (`tests/fixtures/contracts/`)

| Case | File |
|---|---|
| Ordinary announcement | `NormalizedActivity/ordinary.json` |
| Cancelled | `NormalizedActivity/cancelled.json` |
| Postponed with a new date | `NormalizedActivity/postponed_with_new_date.json` |
| Postponed, no new date | `NormalizedActivity/postponed_no_new_date.json` |
| Old flag true (no `notice` key, hand-written) | `NormalizedActivity/legacy_flag_true.json` |
| Notice that cannot be classified | `NormalizedActivity/unclear_without_original.json` |
| Two activities in one link | `ExtractionResult/two_activities_one_link.json` |
| Notice tasks, old and new | `VerificationPayload/{notice_cancelled, notice_postponed_with_edit, notice_postponed_no_date, legacy_cancellation_true}.json`, `VerificationTaskDTO/notice_conflicting_update.json` |
| Answers | `ConfirmationAnswer/{notice_cancel, notice_postpone, notice_keep}.json` |
| No target found | `PipelineOutcome/notice_target_not_found.json` |
| Several possible targets | `UpsertOutcome/notice_ambiguous_targets.json` |

Tests that must pass: `tests/contract/test_notice_contract.py`, `test_notice_verification_contract.py`, `test_notice_fixtures.py`, `test_fixtures.py`, `test_contracts_basic.py`, `test_signatures.py` (after M6's change), `tests/unit/llm/test_schema.py`.

## Constraints and open points

- **Several possible targets.** Solved in 1.3.1 by `UpsertOutcome.notice_target_ids` (CR-39): M6 fills it, M9 copies it into the payload. A single target needs no list; the task's `activity_id` is the target. The UI that lets the submitter choose among the targets is M9's work.
- **Postponing a multi-session activity.** `notice_edit` is an `ActivityEdit`, so it can carry `sessions`, but M6 decides whether a session edit is allowed in `apply_user_changes` (it has a "lossy session edit" gate). M6 and M9 should agree on this case.
- **Year of `original_*`.** A notice such as "21/11" has no year; M2 infers it like any other date. The contract has no separate flag for it; M2 can add `year_inferred` to the warnings of the activity.
- `field_choices[STATUS]` is still accepted by `ConfirmationAnswer` (this release is additive) but is deprecated (IO-26).
