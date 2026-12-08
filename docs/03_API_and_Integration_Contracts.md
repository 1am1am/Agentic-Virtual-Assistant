# 03 — API and Integration Contracts

| Item           | Value                                                                                                                                                                                                                                                                                                          |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Project        | CampusQuest Assistant (ĐRL activity assistant for HCMUS students, localhost)                                                                                                                                                                                                                                   |
| Document owner | M1 (contract custodian); each module owner co-owns their section                                                                                                                                                                                                                                               |
| Status         | **v1.3.1 (2026-11-22)** — v1.3 (2026-11-14) implemented in `app/contracts/` by T1.2 and frozen at MS1; 1.3.1 adds the cancel/postpone notice and `batch_activity_count` (additive, change list in `CHANGELOG.md`). v1.3 adopts the module I/O rules in `handoff/Module_IO_Rules.md` (change list there in §16) |
| Code location  | `app/contracts/*.py` (enums, DTOs, events), `app/modules/<module>/service.py` (public functions)                                                                                                                                                                                                               |

> **Summary.** The single source of truth for how modules talk. §2 enums, §3 DTOs, §4 public service functions, §5 events, §6 LLM gateway, §7 Google Calendar client, §8 HTML routes, §9 errors, §10 change process. **If your code needs something not listed here, do not invent it — open a contract change request (§10).** There is no JSON API in P0 (ADR-02).

---

## 1. General rules

1. DTOs are Pydantic v2 models with `ConfigDict(frozen=True, extra="forbid")` unless noted.
2. Datetimes are timezone-aware; convert to local time only in templates.
3. IDs are `uuid.UUID`; points are `Decimal` in the DB, `float` in DTOs (2 decimals).
4. Service functions take `db: Session` first and **do not commit** unless marked "commits"; the route or job owns the transaction.
5. Functions acting for a user take `user_id` and touch only that user's rows; otherwise `NotFoundError`.
6. Functions marked **pure** use no DB or network and are unit-tested.
7. Vietnamese only in user-facing strings (`message_vi`, explanations, reasons).
8. Every public function carries one kind label: `[service]`, `[service, commits]`, `[pure]`, `[job]`, `[background]`, `[script]` or `[dependency]` (`handoff/Module_IO_Rules.md` §3).
9. Calls between modules go only **downward** through the layers of `handoff/Module_IO_Rules.md` §2; upward communication uses events (§5).
10. Every activity field named across modules is an `ActivityField` value. No `dict` without types, `Any` or tuples cross a module boundary.

---

## 2. Enums (`app/contracts/enums.py`)

```python
from enum import StrEnum

class InputType(StrEnum):            TEXT="text"; URL="url"; POSTER="poster"
class FetchStatus(StrEnum):          NOT_APPLICABLE="not_applicable"; OK="ok"; FAILED="failed"; UNSUPPORTED="unsupported"; BLOCKED="blocked"
class RawStatus(StrEnum):            RECEIVED="received"; PROCESSING="processing"; DONE="done"; FAILED="failed"
class ActivityFormat(StrEnum):       OFFLINE="offline"; ONLINE="online"; HYBRID="hybrid"
class ActivityStatus(StrEnum):       DRAFT="draft"; PENDING_CONFIRMATION="pending_confirmation"; PUBLISHED="published"; REJECTED="rejected"; CANCELLED="cancelled"
class RejectReason(StrEnum):         NOT_ACTIVITY="not_activity"; EXPIRED="expired"; MERGED="merged"
class AttendanceRequirement(StrEnum): ALL_SESSIONS="all_sessions"; ANY_ONE_SESSION="any_one_session"; SPECIFIC_SESSIONS="specific_sessions"; UNKNOWN="unknown"
class ParticipantRole(StrEnum):      PARTICIPANT="participant"; VOLUNTEER="volunteer"; ORGANIZER="organizer"; COMPETITOR="competitor"; OTHER="other"
class ConfidenceLevel(StrEnum):      HIGH="high"; MEDIUM="medium"; LOW="low"
class ValueSource(StrEnum):          AI="ai"; USER="user"
class ActivityField(StrEnum):        # user-facing field groups (forms, uncertainty, sources, reports)
    TITLE="title"; SUMMARY="summary"; ORGANIZER="organizer"; FORMAT="format"; LOCATION="location"
    START="start"; END="end"; SESSIONS="sessions"; ATTENDANCE="attendance_requirement"
    REGISTRATION_DEADLINE="registration_deadline"; REGISTRATION_URL="registration_url"
    ELIGIBILITY="eligibility"; ROLES="roles_offered"; EVIDENCE="required_evidence"
    TAGS="tags"; EXPLICIT_DRL="explicit_drl"; STATUS="status"
class DRLBasis(StrEnum):             EXPLICIT="explicit"; ESTIMATED="estimated"; UNKNOWN="unknown"
class OverallBasis(StrEnum):         EXPLICIT="explicit"; ESTIMATED="estimated"; MIXED="mixed"; UNKNOWN="unknown"
class OrganizerLevel(StrEnum):       UNIVERSITY="university"; FACULTY="faculty"; CLASS="class"; EXTERNAL="external"; UNKNOWN="unknown"
class ScoreSource(StrEnum):          SELF_REPORTED="self_reported"; SYSTEM_ESTIMATED="system_estimated"; OFFICIAL="official"
class ParticipationStatus(StrEnum):  INTERESTED="interested"; PLANNED="planned"; REGISTERED="registered"; ATTENDED="attended"
                                     CONFIRMED="confirmed"; NOT_AWARDED="not_awarded"; WITHDRAWN="withdrawn"; MISSED="missed"
class ConflictStatus(StrEnum):       NO_CONFLICT="no_conflict"; PARTIAL="partial"; CONFLICT="conflict"; UNKNOWN="unknown"
class EligibilityStatus(StrEnum):    ELIGIBLE="eligible"; INELIGIBLE="ineligible"; UNKNOWN="unknown"
class DuplicateDecision(StrEnum):    SAME="same"; POSSIBLE="possible"; DIFFERENT="different"
class VerificationTaskType(StrEnum): UNCERTAIN_FIELDS="uncertain_fields"; POSSIBLE_DUPLICATE="possible_duplicate"
                                     CONFLICTING_UPDATE="conflicting_update"; REPORT_RESOLUTION="report_resolution"
class TaskStatus(StrEnum):           OPEN="open"; ANSWERED="answered"; EXPIRED="expired"
class FeedbackKind(StrEnum):         WRONG="wrong"; CORRECT="correct"
class RevisionReason(StrEnum):       MERGE="merge"; REFETCH="refetch"; USER_CONFIRMATION="user_confirmation"
                                     CONFLICT_RESOLUTION="conflict_resolution"; REPORT_CORRECTION="report_correction"
                                     SUBMITTER_EDIT="submitter_edit"; CANCELLATION="cancellation"
class NotificationType(StrEnum):     REMINDER_DEADLINE="reminder_deadline"; REMINDER_START="reminder_start"
                                     ACTIVITY_CHANGED="activity_changed"; TIME_UNKNOWN="time_unknown"
                                     VERIFICATION_NEEDED="verification_needed"; REPORT_RECEIVED="report_received"
class PipelineOutcomeKind(StrEnum):  CREATED_PUBLISHED="created_published"; NEEDS_CONFIRMATION="needs_confirmation"
                                     MERGED="merged"; MERGED_NEEDS_CONFIRMATION="merged_needs_confirmation"
                                     NOT_ACTIVITY="not_activity"; REUSED_PREVIOUS="reused_previous"; FAILED="failed"
class CalendarStatus(StrEnum):       ACTIVE="active"; EXPIRED="expired"; REVOKED="revoked"
class ActivityTag(StrEnum):          # labels in data/vocab/activity_tags.yaml
    VOLUNTEER="volunteer"; COMMUNITY_SERVICE="community_service"; ACADEMIC_SEMINAR="academic_seminar"
    WORKSHOP_SKILLS="workshop_skills"; COMPETITION_ACADEMIC="competition_academic"; COMPETITION_SPORTS="competition_sports"
    SPORTS="sports"; ARTS_CULTURE="arts_culture"; POLITICAL_EDUCATION="political_education"; YOUTH_UNION="youth_union"
    CAREER="career"; BLOOD_DONATION="blood_donation"; ENVIRONMENT="environment"
    SURVEY_OR_ONLINE_TEST="survey_or_online_test"; CLUB_ACTIVITY="club_activity"; OTHER="other"
```

(Written one member per line in code; compressed here for reading.)

New in v1.3:

```python
class ExtractionStatus(StrEnum):  OK="ok"; NOT_ACTIVITY="not_activity"; INVALID="invalid"; FAILED="failed"
class LLMPurpose(StrEnum):        EXTRACTION="extraction"; DRL_TAGGER="drl_tagger"; EMBEDDING="embedding"
                                  REGULATION_DRAFT="regulation_draft"; POSTER="poster"; TIMETABLE="timetable"; CHANGE_SUMMARY="change_summary"
class LLMCallStatus(StrEnum):     OK="ok"; INVALID_OUTPUT="invalid_output"; ERROR="error"; TIMEOUT="timeout"; RATE_LIMITED="rate_limited"
class FeedbackStatus(StrEnum):    OPEN="open"; APPLIED="applied"; KEPT="kept"
class RegulationStatus(StrEnum):  DRAFT="draft"; ACTIVE="active"; ARCHIVED="archived"
class TermScope(StrEnum):         SEMESTER="semester"; SCHOOL_YEAR="school_year"
class BusySlotKind(StrEnum):      WEEKLY="weekly"; ONE_OFF="one_off"
class BusySlotSource(StrEnum):    MANUAL="manual"; TIMETABLE_IMPORT="timetable_import"
class EvidenceKind(StrEnum):      NOTE="note"; LINK="link"; FILE="file"
class IntervalKind(StrEnum):      CLASS="class"; BUSY="busy"; GOOGLE="google"; ACTIVITY="activity"
class ScoreStage(StrEnum):        PLANNED="planned"; ATTENDED="attended"
class UncertaintyCode(StrEnum):   MISSING="missing"; YEAR_INFERRED="year_inferred"; DATE_UNPARSEABLE="date_unparseable"
                                  END_BEFORE_START="end_before_start"; EXCERPT_NOT_FOUND="excerpt_not_found"
                                  CONTRADICTORY_VALUES="contradictory_values"; POINTS_OVER_CATEGORY_MAX="points_over_category_max"
                                  CATEGORY_UNMAPPED="category_unmapped"; CAMPUS_UNMAPPED="campus_unmapped"
class WarningCode(StrEnum):       # initial list; additions are additive changes approved by M1
    TITLE_MISSING="title_missing"; TOO_MANY_ACTIVITIES="too_many_activities"; TEXT_TRUNCATED="text_truncated"
    YEAR_INFERRED="year_inferred"; DATE_UNPARSEABLE="date_unparseable"; CONTRADICTORY_VALUES="contradictory_values"
    END_SWAPPED="end_swapped"; END_DROPPED="end_dropped"; SESSION_OUTSIDE_RANGE="session_outside_range"
    DEADLINE_AFTER_START="deadline_after_start"; POINTS_INVALID="points_invalid"
    POINTS_OVER_CATEGORY_MAX="points_over_category_max"; CATEGORY_UNMAPPED="category_unmapped"
    EXCERPT_NOT_FOUND="excerpt_not_found"; TAG_DROPPED="tag_dropped"; CAMPUS_UNMAPPED="campus_unmapped"
    FACULTY_UNMAPPED="faculty_unmapped"; URL_INVALID="url_invalid"
```

The `Literal` types of v1.2 (`ExtractionResult.status`, `BusySlotDTO.kind/source`, `RegulationDTO.term_scope`, evidence kind) are replaced by these enums. A `StrEnum` compares equal to its string, so stored values do not change.

`ActivityField` → DB columns (`app/contracts/activity.py: FIELD_COLUMNS`): `location` = `location_text`, `campus_code`, `online_platform`; `start` = `start_at`, `start_has_time`; `sessions` = the table `activity_sessions` (not a column of `activities`); every other field = the column of the same name (`status` is used only in revisions and feedback). `app/contracts/activity.py` also defines `LLM_FIELD_KEYS` (ActivityField → keys of the LLM output schema, M2 only), `SIGNIFICANT_FIELDS` and `DRL_RELEVANT_FIELDS` (§3.4). All four are read-only constants built from the IO rules §4 table; `status` is in `SIGNIFICANT_FIELDS` but counts only when the new value is `cancelled`, so M6 checks the value as well. Cancellation conflicts use the boolean flags `UpsertOutcome.cancellation_conflict` / `VerificationPayload.cancellation`, never `FieldConflict(field=status)`. ĐRL **features** are strings declared in the active regulation YAML, not an enum (ADR-09).

New in v1.3.1 (cancel / postpone notices):

```python
class NoticeKind(StrEnum):    NONE="none"; CANCELLED="cancelled"; POSTPONED="postponed"; UNCLEAR="unclear"
class NoticeAction(StrEnum):  KEEP="keep"; CANCEL="cancel"; POSTPONE="postpone"
# PipelineOutcomeKind gains: NOTICE_TARGET_NOT_FOUND="notice_target_not_found"
```

`ActivityField.STATUS` stays out of `FieldConflict` and out of `ConfirmationAnswer.field_choices`: a notice is answered with `ConfirmationAnswer.notice_action` (§3.5). `LLM_FIELD_KEYS[STATUS]` is `("is_cancellation_notice", "notice")`.

`ActivityStatus.DRAFT` is not used by P0 flows; it stays for spec §6.6.9 compatibility.

---

## 3. DTOs

### 3.1 Common (`common.py`)

Implementation note (T1.2): every frozen DTO and every event derives from `common.FrozenModel` (`ConfigDict(frozen=True, extra="forbid")`). `ActivityEdit`, `ConfirmationAnswer`, `ProfileUpdate` and `TransitionRequest` derive from `BaseModel` directly with `ConfigDict(extra="forbid")`. `Page` is written `class Page[T](FrozenModel)` (PEP 695). The listings below keep `BaseModel` for readability.

```python
class Page(BaseModel, Generic[T]):   items: list[T]; total: int; page: int; page_size: int   # page starts at 1
class CurrentUser(BaseModel):        id: UUID; email: str; display_name: str | None             # email shown only to its owner
class Interval(BaseModel):           start: datetime; end: datetime; kind: IntervalKind; label: str | None = None   # half-open
class ConflictSource(BaseModel):     kind: IntervalKind; label: str | None
class FieldWarning(BaseModel):       field: ActivityField | None; code: WarningCode; message_vi: str   # None = whole activity
class UncertainField(BaseModel):     field: ActivityField; code: UncertaintyCode; message_vi: str     # shown highlighted to the user
class PointRange(BaseModel):         min: float; max: float
class Suggestion(BaseModel):         value: str; users: int
```

`Interval.label` holds only the detail (slot label or activity title); templates add the source label from `kind`: `class` → "Lịch học", `busy` → "Lịch bận", `google` → "Lịch Google", `activity` → "Hoạt động khác".

### 3.2 Extraction (`extraction.py`)

**LLM output schema** (Gemini `response_schema`; unknown year = `XXXX`, ADR-08). Simple types only; patterns checked by Pydantic afterwards.

```python
LocalDT = str   # "YYYY-MM-DD" | "YYYY-MM-DDTHH:MM" | "XXXX-MM-DD" | "XXXX-MM-DDTHH:MM"

class LLMSession(BaseModel):      label: str | None; start: LocalDT | None; end: LocalDT | None; location_text: str | None
class LLMEligibility(BaseModel):  open_to_all_students: bool | None; faculties: list[str]; cohorts: list[str]; other_conditions: str | None
class LLMExplicitDRL(BaseModel):  category_text: str | None; points_text: str; points_min: float | None; points_max: float | None
                                  applies_to_role: str | None; combination_hint: Literal["and", "or"] | None; excerpt: str
class LLMFieldEvidence(BaseModel): title: str | None; overall_start: str | None; location_text: str | None
class LLMNotice(BaseModel):       # 1.3.1: what the text says about an EXISTING activity
    kind: NoticeKind; original_start: LocalDT | None; original_end: LocalDT | None; evidence: str | None   # original_* = the OLD schedule

class LLMActivity(BaseModel):
    title: str | None; summary: str | None; organizer: str | None; format: ActivityFormat | None
    location_text: str | None; campus_hint: str | None; online_platform: str | None
    overall_start: LocalDT | None; overall_end: LocalDT | None; sessions: list[LLMSession]
    attendance_requirement: AttendanceRequirement
    registration_url: str | None; registration_deadline: LocalDT | None
    eligibility: LLMEligibility; roles_offered: list[ParticipantRole]; required_evidence: str | None
    explicit_drl: list[LLMExplicitDRL]; activity_tags: list[ActivityTag]
    is_past_event: bool; is_cancellation_notice: bool          # the flag is kept to cross-check `notice`
    notice: LLMNotice = LLMNotice(kind="none", original_start=None, original_end=None, evidence=None)   # 1.3.1; extraction/v4 asks for it
    ambiguities: list[str]; field_evidence: LLMFieldEvidence

class ExtractionOutputLLM(BaseModel):
    is_activity: bool; detection_reason: str; activities: list[LLMActivity]   # max 5
```

**Normalized output** (Python):

```python
class EligibilityConstraints(BaseModel):
    open_to_all_students: bool | None = None; faculty_codes: list[str] = []; unmapped_faculties: list[str] = []
    cohorts: list[str] = []; other_conditions: str | None = None

class ExplicitDRLClaim(BaseModel):
    category_text: str | None; points_text: str; points_min: float | None; points_max: float | None
    applies_to_role: ParticipantRole | None; combination_hint: Literal["and", "or"] | None; excerpt: str

class NormalizedSession(BaseModel):
    label: str | None; start_at: datetime | None; start_has_time: bool; end_at: datetime | None
    location_text: str | None; campus_code: str | None

class ActivityNotice(BaseModel):                # 1.3.1
    kind: NoticeKind = NoticeKind.NONE
    original_start_at: datetime | None = None; original_start_has_time: bool = False; original_end_at: datetime | None = None
    evidence: str | None = None                 # kind=none carries no original_* and no evidence

class NormalizedActivity(BaseModel):
    title: str; summary: str | None; organizer: str | None; format: ActivityFormat | None
    location_text: str | None; campus_code: str | None; online_platform: str | None
    start_at: datetime | None; start_has_time: bool; end_at: datetime | None
    sessions: list[NormalizedSession]; attendance_requirement: AttendanceRequirement
    registration_url: str | None; registration_deadline: datetime | None
    eligibility: EligibilityConstraints; roles_offered: list[ParticipantRole]; required_evidence: str | None
    tags: list[ActivityTag]; explicit_drl: list[ExplicitDRLClaim]
    is_past_event: bool; is_cancellation_notice: bool; year_inferred: bool
    notice: ActivityNotice = ActivityNotice()   # 1.3.1; is_cancellation_notice is True exactly when notice.kind != none
    confidence_level: ConfidenceLevel; missing_fields: list[ActivityField]; warnings: list[FieldWarning]
    uncertain_fields: list[UncertainField]
    needs_user_confirmation: bool          # spec §6.6.3 (duplicate part added later by catalog)
    field_evidence: dict[ActivityField, str]   # verified excerpts only

class ExtractionResult(BaseModel):
    raw_announcement_id: UUID; extraction_run_id: UUID | None; prompt_version: str   # e.g. "extraction/v3"
    status: ExtractionStatus
    is_activity: bool; detection_reason: str | None
    activities: list[NormalizedActivity]; error_message_vi: str | None = None
```

**Notices (1.3.1).** The `kind` of `NormalizedActivity.notice` is the source of truth. `original_*` is the schedule the notice refers to (M6 uses it to find the stored activity); the new schedule is in `start_at` / `end_at` / `sessions`. A postponement with no new date has `start_at = None` and M6 keeps the current schedule. Reading data written before 1.3.1 (no `notice` key): flag `false` → `none`, flag `true` → `unclear`. For new data the flag and the kind must agree (the DTO rejects a mismatch). M2 reconciles the two LLM signals before building the DTO: if they disagree it uses `unclear` and adds `WarningCode.CONTRADICTORY_VALUES`, so a contradictory signal never cancels anything. `to_gemini_schema()` lists every property as required, so `LLMActivity.notice` is required for Gemini although the Python default keeps older outputs valid.

### 3.3 Ingestion (`ingestion.py`)

```python
class RawAnnouncementDTO(BaseModel):
    id: UUID; input_type: InputType; submitted_by: UUID | None; url: str | None; raw_text: str | None
    content_hash: str | None; reference_date: date; fetch_status: FetchStatus; status: RawStatus

class PipelineOutcome(BaseModel):
    kind: PipelineOutcomeKind; activity_id: UUID | None = None; message_vi: str

class SubmissionDTO(BaseModel):
    raw_announcement_id: UUID; status: RawStatus; fetch_status: FetchStatus
    fetch_error_vi: str | None; outcomes: list[PipelineOutcome]

class FetchResult(BaseModel):
    status: FetchStatus; text: str | None; final_url: str | None; published_date: date | None
    error_code: str | None; error_vi: str | None       # error_code ∈ {UNSUPPORTED_SOURCE, FETCH_FAILED, BLOCKED_URL}
```

### 3.4 Catalog (`activity.py`)

```python
class SessionDTO(BaseModel):
    id: UUID; label: str | None; start_at: datetime | None; start_has_time: bool; end_at: datetime | None
    location_text: str | None; campus_code: str | None

class ActivitySummaryDTO(BaseModel):
    id: UUID; title: str; summary: str | None; organizer: str | None; format: ActivityFormat | None
    campus_code: str | None; start_at: datetime | None; start_has_time: bool; end_at: datetime | None
    registration_deadline: datetime | None; tags: list[ActivityTag]; status: ActivityStatus
    overall_basis: OverallBasis | None     # read from the view activity_drl_filter (owned by M5); None if not evaluated

class ActivityDTO(ActivitySummaryDTO):
    location_text: str | None; online_platform: str | None; sessions: list[SessionDTO]
    attendance_requirement: AttendanceRequirement; registration_url: str | None
    eligibility: EligibilityConstraints; roles_offered: list[ParticipantRole]; required_evidence: str | None
    explicit_drl: list[ExplicitDRLClaim]; confidence_level: ConfidenceLevel
    missing_fields: list[ActivityField]; warnings: list[FieldWarning]; uncertain_fields: list[UncertainField]
    year_inferred: bool; field_evidence: dict[ActivityField, str]
    field_sources: dict[ActivityField, ValueSource]
    created_by: UUID | None; confirmed_by: UUID | None; confirmed_at: datetime | None
    canonical_url: str | None; source_urls: list[str]; created_at: datetime; updated_at: datetime

class SessionEdit(BaseModel):
    id: UUID | None = None; label: str | None = None; start_at: datetime | None = None
    start_has_time: bool = False; end_at: datetime | None = None; location_text: str | None = None

class ActivityEdit(BaseModel):          # not frozen; only fields in model_fields_set are applied
    model_config = ConfigDict(extra="forbid")
    title: str | None = None; summary: str | None = None; organizer: str | None = None
    format: ActivityFormat | None = None; location_text: str | None = None; campus_code: str | None = None
    online_platform: str | None = None; start_at: datetime | None = None; start_has_time: bool | None = None
    end_at: datetime | None = None; sessions: list[SessionEdit] | None = None
    attendance_requirement: AttendanceRequirement | None = None
    registration_url: str | None = None; registration_deadline: datetime | None = None
    eligibility: EligibilityConstraints | None = None; roles_offered: list[ParticipantRole] | None = None
    required_evidence: str | None = None; tags: list[ActivityTag] | None = None
    explicit_drl: list[ExplicitDRLClaim] | None = None

class ActivitySearchQuery(BaseModel):
    text: str | None = None; date_from: date | None = None; date_to: date | None = None
    formats: list[ActivityFormat] = []; campus_codes: list[str] = []; tags: list[ActivityTag] = []
    category_codes: list[str] = []; bases: list[DRLBasis] = []
    registration_open_only: bool = False; include_past: bool = False; include_cancelled: bool = False
    page: int = 1; page_size: int = 20

class SimilarityBreakdown(BaseModel):
    semantic: float; fuzzy_title: float; date: float; organizer: float; location: float; url: float; total: float

class DedupFeatures(BaseModel):                       # input of the pure dedup functions (M6; M3 uses it in evaluation)
    activity_id: UUID | None; title: str; summary: str | None; organizer: str | None
    start_at: datetime | None; end_at: datetime | None; session_starts: list[datetime]
    location_text: str | None; campus_code: str | None; online_platform: str | None
    canonical_url: str | None; embedding: list[float] | None

class FieldConflict(BaseModel):
    field: ActivityField; existing: JsonValue; new: JsonValue; existing_source: ValueSource
    existing_display_vi: str; new_display_vi: str     # formatted by M6; consumers only display them

class UpsertOutcome(BaseModel):
    decision: DuplicateDecision
    activity_id: UUID                    # created activity, or the existing one merged into
    created: bool
    status: ActivityStatus               # status of activity_id after the call
    candidate_activity_id: UUID | None   # POSSIBLE: the existing activity it may duplicate
    similarity: SimilarityBreakdown | None
    changed_fields: list[ActivityField]  # SAME: fields applied
    conflicts: list[FieldConflict]       # SAME from a different source: NOT applied, ask submitter
    cancellation_conflict: bool          # a cancel/postpone notice was NOT applied (other source, several targets): ask submitter
    needs_user_confirmation: bool        # created pending, or conflicts/cancellation_conflict present
    notice_target_ids: list[UUID] = []   # 1.3.1: several possible targets of a notice, best first (activity_id is the first); else []

class FieldChange(BaseModel): field: ActivityField; old: JsonValue; new: JsonValue
class RevisionDTO(BaseModel):
    id: UUID; changes: list[FieldChange]; value_source: ValueSource; is_significant: bool; drl_relevant: bool
    change_summary: str | None; reason: RevisionReason; created_at: datetime
```

Significant fields (notify trackers): `start`, `end`, `sessions`, `location`, `format`, `registration_deadline`, `registration_url`, `status→cancelled`, `explicit_drl`. ĐRL-relevant (re-evaluate): `explicit_drl`, `tags`, `roles_offered`, `organizer`, `format`, `summary`, `title`.

### 3.5 Verification & reports (`verification.py`)

```python
class VerificationPayload(BaseModel):
    uncertain_fields: list[UncertainField] = []        # UNCERTAIN_FIELDS
    similarity: SimilarityBreakdown | None = None      # POSSIBLE_DUPLICATE
    conflicts: list[FieldConflict] = []                # CONFLICTING_UPDATE
    cancellation: bool = False                         # CONFLICTING_UPDATE; True exactly when notice_kind is set (kept for old rows)
    report_field: ActivityField | None = None          # REPORT_RESOLUTION
    suggestions: list[Suggestion] = []                 # REPORT_RESOLUTION: suggested values with user counts
    notice_kind: NoticeKind | None = None              # 1.3.1: cancelled | postponed | unclear (never none); None = not a notice task
    notice_target_ids: list[UUID] = []                 # activities the submitter may pick; [] = the task's activity_id is the only one
    notice_edit: ActivityEdit | None = None            # the new schedule M9 applies on "postpone"; JSON keeps only the fields that were set

class VerificationTaskDTO(BaseModel):
    id: UUID; type: VerificationTaskType; user_id: UUID; activity_id: UUID; candidate_activity_id: UUID | None
    raw_announcement_id: UUID | None; payload: VerificationPayload; status: TaskStatus
    created_at: datetime; expires_at: datetime

class ConfirmationView(BaseModel):                     # data for the confirmation screen
    activity: ActivityDTO; source_text: str | None; source_url: str | None
    tasks: list[VerificationTaskDTO]; candidate: ActivityDTO | None

class ConfirmationAnswer(BaseModel):                   # not frozen
    model_config = ConfigDict(extra="forbid")
    is_activity: bool = True                           # False = "Không phải hoạt động"
    duplicate_choice: Literal["same", "different"] | None = None    # required if POSSIBLE_DUPLICATE open
    edit: ActivityEdit | None = None                   # corrected values
    confirmed_fields: list[ActivityField] = []         # highlighted fields the user accepted as-is
    field_choices: dict[ActivityField, Literal["existing", "new"]] = {}   # merge / conflicting update; never STATUS (IO-26)
    notice_action: NoticeAction | None = None          # 1.3.1: answer to a notice task
    notice_target_activity_id: UUID | None = None      # only with cancel / postpone

class ConfirmationResult(BaseModel):
    activity_id: UUID | None; status: ActivityStatus | None; message_vi: str

class ReportDecision(BaseModel):
    decision: Literal["accept", "keep"]; edit: ActivityEdit | None = None   # accept: the corrected value

class FieldReportSummary(BaseModel):
    field: ActivityField; users: int; suggestions: list[Suggestion]; status: Literal["open", "kept"]

class FeedbackSummary(BaseModel):
    activity_id: UUID; correct_count: int; reports: list[FieldReportSummary]
    show_banner: bool                                  # any field with ≥ 2 distinct users and not applied
    viewer_reported_fields: list[ActivityField]; viewer_said_correct: bool; viewer_is_submitter: bool
```

**Notice tasks (1.3.1).** A row with `cancellation = true` and no `notice_kind` (written before 1.3.1) reads as `notice_kind = unclear` with the task's own `activity_id` as the only target. The payload rejects `notice_kind = none`, a `cancellation` flag that disagrees with `notice_kind`, repeated targets, and targets or an edit without a `notice_kind`. `ConfirmationAnswer` accepts `notice_target_activity_id` only with `cancel` or `postpone`. M9 copies `UpsertOutcome.notice_target_ids` into the payload, and checks that the task belongs to the user, that the target is one of `notice_target_ids` (or the task's `activity_id` when the list is empty), then calls M6: `set_cancelled` for `cancel`; `apply_user_changes(reason=conflict_resolution)` with `notice_edit` for `postpone`; nothing for `keep`. Persist the payload with `model_dump(mode="json")`: `notice_edit` is written without its unset fields, so reading it back never clears a field by accident (IO-29).

### 3.6 ĐRL (`drl.py`)

```python
class CategoryDTO(BaseModel):   code: str; name: str; max_points: float; position: int
class RuleConditions(BaseModel):
    features_all: list[str] = []; features_any: list[str] = []; roles_any: list[ParticipantRole] = []
    formats_any: list[ActivityFormat] = []; organizer_levels_any: list[OrganizerLevel] = []
class RuleDTO(BaseModel):
    id: UUID; code: str; category_code: str; description: str; conditions: RuleConditions
    points_min: float | None; points_max: float | None; per_term_cap: float | None
    citation: str; source_text: str; specificity: int
class RegulationDTO(BaseModel):
    id: UUID; code: str; name: str; is_test_fixture: bool; term_scope: TermScope
    categories: list[CategoryDTO]; rules: list[RuleDTO]; features: list[str]; total_max: float = 100.0
class RulePassage(BaseModel):   id: UUID; heading: str; text: str; rule_code: str | None; score: float   # P1

class AwardOptionDTO(BaseModel):
    category_code: str | None; category_name: str | None; basis: DRLBasis
    points_min: float | None; points_max: float | None; role_condition: ParticipantRole | None
    combination_group: int; confidence: ConfidenceLevel; rule_code: str | None; citation: str | None
    explanation: str; evidence_excerpt: str | None
class EvaluationDTO(BaseModel):
    id: UUID; activity_id: UUID; regulation_version_id: UUID; regulation_code: str; is_test_regulation: bool
    evaluator_version: str; overall_basis: OverallBasis; drl_features: list[str]
    organizer_level: OrganizerLevel; options: list[AwardOptionDTO]; created_at: datetime
class TaggerOutputLLM(BaseModel):
    features: list[str]; organizer_level: OrganizerLevel; evidence: list[str]

class CategoryScoreSummary(BaseModel):
    code: str; name: str; max_points: float; confirmed: float; current: float
    expected_min: float; expected_max: float; potential_min: float; potential_max: float; target: float | None
class ScoreSummary(BaseModel):
    user_id: UUID; term_id: UUID; regulation_code: str; categories: list[CategoryScoreSummary]
    total_confirmed: float; total_current: float; total_expected_min: float; total_expected_max: float
    total_potential_min: float; total_potential_max: float; target_total: float; gap: float
class UsefulGain(BaseModel):
    min: float; max: float; by_category: dict[str, PointRange]; full_categories: list[str]; uncertain: bool
class ScoreEntryDTO(BaseModel):
    id: UUID; term_id: UUID; category_code: str; source_type: ScoreSource; points: float
    points_max: float | None; participation_id: UUID | None; superseded: bool; note: str | None
    stage: ScoreStage | None              # system_estimated only: planned or attended
class OfficialPoints(BaseModel): category_code: str; points: float
class ParticipationSnapshot(BaseModel):   # current state of one participation, sent by M8 after every transition
    participation_id: UUID; user_id: UUID; term_id: UUID; activity_id: UUID
    status: ParticipationStatus; role: ParticipantRole; evaluation_id: UUID | None   # evaluation at planning
    official_points: list[OfficialPoints] | None = None                                # required when status=confirmed
```

### 3.7 Profile & schedule (`profile.py`)

```python
class TermDTO(BaseModel):    id: UUID; code: str; name: str; start_date: date; end_date: date; is_current: bool
class ProfileDTO(BaseModel):
    user_id: UUID; faculty_code: str | None; cohort: str | None; preferred_campus_codes: list[str]
    preferred_formats: list[ActivityFormat]; interest_tags: list[ActivityTag]
    current_term_id: UUID | None; onboarding_completed: bool
class ProfileUpdate(BaseModel):        # not frozen
    model_config = ConfigDict(extra="forbid")
    faculty_code: str | None = None; cohort: str | None = None; preferred_campus_codes: list[str] | None = None
    preferred_formats: list[ActivityFormat] | None = None; interest_tags: list[ActivityTag] | None = None
    current_term_id: UUID | None = None
class BusySlotDTO(BaseModel):
    id: UUID; term_id: UUID; kind: BusySlotKind; weekday: int | None
    start_time: time | None; end_time: time | None; start_at: datetime | None; end_at: datetime | None
    label: str | None; source: BusySlotSource
class BusySlotCreate(BaseModel):
    kind: BusySlotKind; weekday: int | None = None; start_time: time | None = None
    end_time: time | None = None; start_at: datetime | None = None; end_at: datetime | None = None
    label: str | None = None
class ConflictResult(BaseModel):
    status: ConflictStatus; feasible_session_ids: list[UUID]; conflicting_session_ids: list[UUID]
    conflicts_with: list[ConflictSource] # shown as "Lịch học: CTDL", "Lịch bận: …", "Lịch Google", "Hoạt động khác: Ngày hội X"
    message_vi: str
```

### 3.8 Google Calendar (`calendar.py`)

```python
class CalendarConnectionDTO(BaseModel):
    user_id: UUID; status: CalendarStatus; calendar_ids: list[str]; last_synced_at: datetime | None
    busy_interval_count: int; can_select_calendars: bool     # True only if the calendar-list scope was granted
class CalendarInfo(BaseModel):  id: str; name: str; primary: bool   # name shown in UI only, never stored
class CalendarSyncResult(BaseModel):
    ok: bool; interval_count: int; window_start: datetime; window_end: datetime; error_code: str | None
```

### 3.9 Recommendation (`recommendation.py`)

```python
class EligibilityResult(BaseModel):     status: EligibilityStatus; reasons_vi: list[str]
class RecommendationFilters(BaseModel):
    category_codes: list[str] = []; date_from: date | None = None; date_to: date | None = None
    formats: list[ActivityFormat] = []; limit: int = 20
class RecommendationItem(BaseModel):
    activity: ActivitySummaryDTO; rank_score: float; components: RankComponents
    useful_gain: UsefulGain; conflict: ConflictResult; eligibility: EligibilityResult
    reasons_vi: list[str]; warnings_vi: list[str]
class RecommendationList(BaseModel):
    items: list[RecommendationItem]; target_reached: bool; calendar_connected: bool; generated_at: datetime
class RankComponents(BaseModel):         # keys equal the weights in data/config/ranking.yaml
    drl: float; preference: float; schedule: float; location: float; urgency: float; certainty: float
class ActivityCardExtras(BaseModel):     # input of the activity_card macro
    conflict: ConflictResult | None = None; useful_gain: UsefulGain | None = None
    reasons_vi: list[str] = []; warnings_vi: list[str] = []
```

### 3.10 Tracker & notifications (`tracker.py`, `notifications.py`)

```python
class ParticipationDTO(BaseModel):
    id: UUID; activity: ActivitySummaryDTO; status: ParticipationStatus; role: ParticipantRole
    selected_session_ids: list[UUID]; has_evidence: bool; status_history: list[StatusHistoryEntry]; note: str | None
    allowed_transitions: list[ParticipationStatus]; conflict: ConflictResult | None
    created_at: datetime; updated_at: datetime
class TransitionRequest(BaseModel):     # not frozen
    to_status: ParticipationStatus; selected_session_ids: list[UUID] | None = None
    role: ParticipantRole | None = None; official_points: list[OfficialPoints] | None = None; note: str | None = None
class NotificationDTO(BaseModel):
    id: UUID; type: NotificationType; activity_id: UUID | None; title_vi: str; message_vi: str
    payload: NotificationPayload; due_at: datetime; read: bool
class StatusHistoryEntry(BaseModel):    status: ParticipationStatus; at: datetime
class NotificationPayload(BaseModel):   # every id the notifications service needs to build the dedupe key and the link
    link: str | None = None; task_id: UUID | None = None; session_id: UUID | None = None
    revision_id: UUID | None = None; field: ActivityField | None = None
    activity_end_at: datetime | None = None; changes: list[FieldChange] = []
```

---

## 4. Public service functions

Signatures are binding; docstrings repeat the behavior lines.

### 4.1 Platform (M1) — `app/core`

```python
def get_db() -> Iterator[Session]                         # commits on success, rolls back on error
def require_user(request) -> CurrentUser                  # HTML: redirect to /login; HTMX: HX-Redirect
def publish(db: Session, event: DomainEvent) -> None      # sets occurred_at; dispatched after commit
def subscribe(event_type: type[DomainEvent], handler: Callable[[DomainEvent], None]) -> None
def now() -> datetime; def to_local(dt: datetime) -> datetime; LOCAL_TZ: ZoneInfo
def encrypt_secret(plain: bytes) -> bytes; def decrypt_secret(token: bytes) -> bytes   # Fernet, CALENDAR_TOKEN_KEY
def canonicalize_url(url: str) -> str                     # pure; app/core/urls.py — the only URL canonicalizer
def activity_url(activity_id: UUID) -> str                # pure; PUBLIC_BASE_URL + /activities/{id}
def safe_next(path: str | None, default: str) -> str      # pure; internal return paths only
def load_fixture(model: type[T], name: str) -> T          # app/core/stubs.py; stubs return tests/fixtures/contracts/<Model>/<name>.json
```

### 4.2 Ingestion (M9) — `app/modules/ingestion/service.py`

```python
def submit_text(db, user_id: UUID, text: str, source_url: str | None = None) -> SubmissionDTO   # commits; schedules pipeline
def submit_url(db, user_id: UUID, url: str) -> SubmissionDTO                                     # commits; may return fetch failure
def submit_poster(db, user_id: UUID, image: bytes, mime: str) -> SubmissionDTO                   # P1
def refetch_activity_source(db, user_id: UUID, activity_id: UUID) -> SubmissionDTO               # commits; "Kiểm tra cập nhật"
def get_submission(db, user_id: UUID, raw_announcement_id: UUID) -> SubmissionDTO
def get_raw_text(db, raw_announcement_id: UUID) -> str | None                                    # public text for the confirmation screen
def process_raw_announcement(raw_announcement_id: UUID) -> None                                  # background; own session; idempotent; one SAVEPOINT per activity
def fetch_url(url: str) -> FetchResult      # no db; SSRF-guarded; FetchResult §3.3
```

M9 stores `ExtractionResult.prompt_version` in `raw_announcements.extraction_prompt_version` and reuses a `done` raw with the same `content_hash` and the submitter's effective prompt version. The default is `extraction.current_prompt_version()`. During the Jev canary the configured account IDs select `extraction/v23`. M9 links the new raw to the same activities with `catalog.link_source`.

### 4.3 Extraction (M2) — `app/modules/extraction/service.py`

```python
def extract(db, raw: RawAnnouncementDTO) -> ExtractionResult                    # stores ExtractionRun; public text only
def current_prompt_version() -> str                                             # pure; e.g. "extraction/v3"
def normalize(output: ExtractionOutputLLM, source_text: str, reference_date: date,
              regulation: RegulationDTO | None) -> list[NormalizedActivity]     # pure
def parse_local_datetime(value: str, reference_date: date) -> tuple[datetime | None, bool, bool]   # pure → (dt, has_time, year_inferred)
def compute_confidence(a: NormalizedActivity) -> ConfidenceLevel                # pure
def uncertainty(a: NormalizedActivity) -> tuple[list[UncertainField], bool]     # pure → (fields, needs_user_confirmation)
```

### 4.4 Catalog (M6) — `app/modules/catalog/service.py`

```python
def upsert_from_extraction(db, raw_announcement_id: UUID, activity: NormalizedActivity,
                           submitter_user_id: UUID | None, source_url: str | None,
                           *, batch_activity_count: int | None = None) -> UpsertOutcome
    # 1.3.1: batch_activity_count = len(ExtractionResult.activities), the same value on every call for one raw
    # announcement (M9 reads it once before the loop). None = unknown (no URL shortcut); bool, 0 and negatives are
    # programmer errors (TypeError / ValueError). The same-URL shortcut applies only when the count is 1, exactly one
    # visible candidate has the URL and the dates are compatible; otherwise each activity is compared by content.
    # A notice (notice.kind != none) finds its target by original_* and raises NoticeTargetNotFoundError when there is none.
def create_manual_activity(db, submitter_user_id: UUID, raw_announcement_id: UUID | None,
                           edit: ActivityEdit) -> UpsertOutcome
    # "Đây là hoạt động" manual form: all fields source user; runs duplicate detection;
    # POSSIBLE → pending + candidate, else published (title and start date required)
def get_activity(db, activity_id: UUID, *, viewer_user_id: UUID | None) -> ActivityDTO   # pending → submitter only, else NotFound
def get_activities(db, ids: list[UUID]) -> list[ActivityDTO]                              # published/cancelled only
def search_activities(db, query: ActivitySearchQuery) -> Page[ActivitySummaryDTO]
def list_recommendable_activities(db, now: datetime) -> list[ActivityDTO]                 # published, not ended, not cancelled
def list_revisions(db, activity_id: UUID) -> list[RevisionDTO]
def publish_activity(db, actor_user_id: UUID, activity_id: UUID, edit: ActivityEdit | None,
                     confirmed_fields: list[ActivityField]) -> ActivityDTO
    # creator's pending activity only (else NotFoundError; not pending → InvalidStateError);
    # applies edit (source user), marks confirmed fields user-sourced, clears uncertain_fields,
    # sets confirmed_by/at, status published; publishes ActivityPublished
def merge_into(db, actor_user_id: UUID, from_activity_id: UUID, into_activity_id: UUID,
               field_choices: dict[ActivityField, Literal["existing", "new"]]) -> RevisionDTO | None
    # from must be the actor's pending activity; moves source links; applies chosen "new" values (source user);
    # from → rejected(merged); publishes ActivityMerged (+ ActivityChanged if values changed)
def apply_user_changes(db, actor_user_id: UUID | None, activity_id: UUID, edit: ActivityEdit,
                       reason: RevisionReason) -> RevisionDTO | None
    # reasons allowed: conflict_resolution, report_correction, submitter_edit; caller (M9) checks permission;
    # actor None only for report_correction auto-applied after the submitter deleted their account;
    # one revision (source user); publishes ActivityChanged if anything changed
def set_cancelled(db, actor_user_id: UUID | None, activity_id: UUID,
                  source_raw_announcement_id: UUID | None) -> RevisionDTO              # publishes ActivityCancelled
def reject_activity(db, actor_user_id: UUID | None, activity_id: UUID, reason: RejectReason) -> None
def find_by_canonical_url(db, url: str, *, viewer_user_id: UUID | None) -> UUID | None    # published/cancelled, or the viewer's pending one
def link_source(db, activity_id: UUID, raw_announcement_id: UUID, url: str | None) -> None  # idempotent; updates last_seen_at
# dedup.py, merge.py (pure)
def dedup_features(activity: NormalizedActivity | ActivityDTO, embedding: list[float] | None,
                   canonical_url: str | None) -> DedupFeatures
def similarity(a: DedupFeatures, b: DedupFeatures) -> SimilarityBreakdown
def decide(sim: SimilarityBreakdown, same_url: bool, dates_disjoint: bool) -> DuplicateDecision
def merge_plan(existing: ActivityDTO, new: NormalizedActivity, same_url: bool) -> MergePlan   # MergePlan(apply, conflicts, cancellation_conflict)
```

### 4.5 Verification & reports (M9) — `app/modules/verification/service.py`

```python
def create_task(db, user_id: UUID, type: VerificationTaskType, activity_id: UUID, payload: VerificationPayload,
                candidate_activity_id: UUID | None = None, raw_announcement_id: UUID | None = None) -> VerificationTaskDTO
    # idempotent per (user, type, activity) while open; sends verification_needed notification
def list_open_tasks(db, user_id: UUID) -> list[VerificationTaskDTO]
def get_confirmation_view(db, user_id: UUID, activity_id: UUID) -> ConfirmationView
def submit_confirmation(db, user_id: UUID, activity_id: UUID, answer: ConfirmationAnswer) -> ConfirmationResult
def submit_feedback(db, user_id: UUID, activity_id: UUID, kind: FeedbackKind,
                    field: ActivityField | None = None, suggested_value: str | None = None) -> FeedbackSummary
def get_feedback_summary(db, activity_id: UUID, viewer_user_id: UUID | None) -> FeedbackSummary
def list_reported_activity_ids(db, activity_ids: list[UUID]) -> list[UUID]     # activities showing the report banner; used by M7 warnings
def answer_report(db, user_id: UUID, task_id: UUID, decision: ReportDecision) -> ConfirmationResult
def expire_tasks(now: datetime) -> int                                          # job: hourly + start-up
```

### 4.6 Regulation & notifications (M4)

```python
# app/modules/drl/regulation.py
def get_active_regulation(db) -> RegulationDTO | None                       # cached per process
def get_regulation(db, regulation_version_id: UUID) -> RegulationDTO
def map_category_alias(regulation: RegulationDTO, text: str | None) -> str | None             # pure
def check_explicit_claims(regulation: RegulationDTO, claims: list[ExplicitDRLClaim]) -> list[UncertainField]   # pure: unmapped / over max
def load_regulation_file(db, path: Path, *, activate: bool, approved_by: str) -> UUID         # script only
def activate_version(db, regulation_version_id: UUID) -> None                                 # script only; publishes RegulationActivated
def retrieve_rule_passages(db, query: str, k: int = 3) -> list[RulePassage]                   # P1
# app/modules/notifications/service.py
def notify(db, user_id: UUID, type: NotificationType, activity_id: UUID | None, title_vi: str, message_vi: str,
           *, payload: NotificationPayload, due_at: datetime | None = None) -> None
    # due_at None = now (delivered immediately); M4 builds dedupe_key from type + payload ids
    # (handoff/Module_IO_Rules.md §10.4); a duplicate is ignored; a payload missing an id its type needs → ValidationError;
    # reminders set payload.activity_end_at so start-up catch-up can drop stale ones
def cancel_pending(db, user_id: UUID, activity_id: UUID, types: list[NotificationType]) -> int   # undelivered only
def list_notifications(db, user_id: UUID, unread_only: bool = False, limit: int = 30) -> list[NotificationDTO]
def unread_count(db, user_id: UUID) -> int
def mark_read(db, user_id: UUID, notification_id: UUID) -> None
def mark_all_read(db, user_id: UUID) -> None
def deliver_due_notifications(now: datetime, *, startup: bool = False) -> int
    # every 15 min; at start-up first cancels undelivered reminders whose payload activity_end_at < now
```

### 4.7 ĐRL evaluation & scores (M5) — `app/modules/drl/service.py`

```python
def evaluate_activity(db, activity_id: UUID, *, force: bool = False) -> EvaluationDTO | None   # None if no active regulation
def get_current_evaluation(db, activity_id: UUID) -> EvaluationDTO | None
def get_current_evaluations(db, activity_ids: list[UUID]) -> dict[UUID, EvaluationDTO]
def get_evaluation(db, evaluation_id: UUID) -> EvaluationDTO
def evaluate_with_rules(activity: ActivityDTO, features: list[str], organizer_level: OrganizerLevel,
                        regulation: RegulationDTO) -> list[AwardOptionDTO]                     # pure
def get_score_summary(db, user_id: UUID, term_id: UUID) -> ScoreSummary
def list_score_entries(db, user_id: UUID, term_id: UUID) -> list[ScoreEntryDTO]
def add_score_entry(db, user_id: UUID, term_id: UUID, category_code: str, points: float,
                    source_type: ScoreSource, note: str | None = None) -> ScoreEntryDTO        # self_reported / official only
def update_score_entry(db, user_id: UUID, entry_id: UUID, points: float, note: str | None) -> ScoreEntryDTO
def delete_score_entry(db, user_id: UUID, entry_id: UUID) -> None
def set_target(db, user_id: UUID, term_id: UUID, target_total: float, per_category: dict[str, float] | None = None) -> None
def sync_participation_scores(db, snapshot: ParticipationSnapshot) -> None
    # called by M8 after every transition, in the same transaction; idempotent. M5 makes the score ledger match the status:
    # interested/withdrawn/missed → no estimates; planned/registered → stage=planned estimates; attended → stage=attended
    # estimates; confirmed → estimates superseded + official entries (official_points required); not_awarded → superseded
def sweep_unevaluated(now: datetime) -> int                                                     # job (app/modules/drl/jobs.py), hourly
def compute_useful_gain(evaluation: EvaluationDTO | None, summary: ScoreSummary,
                        role: ParticipantRole = ParticipantRole.PARTICIPANT) -> UsefulGain     # pure
```

### 4.8 Profile & schedule (M8) — `app/modules/profile/service.py`

```python
def get_current_term(db) -> TermDTO
def get_term_for(db, when: datetime | None) -> TermDTO
def resolve_term(db, user_id: UUID) -> TermDTO                          # profile.current_term_id if set, else get_current_term()
def get_profile(db, user_id: UUID) -> ProfileDTO                         # creates empty profile if missing
def update_profile(db, user_id: UUID, update: ProfileUpdate) -> ProfileDTO
def list_busy_slots(db, user_id: UUID, term_id: UUID) -> list[BusySlotDTO]
def add_busy_slot(db, user_id: UUID, term_id: UUID, slot: BusySlotCreate) -> BusySlotDTO
def delete_busy_slot(db, user_id: UUID, slot_id: UUID) -> None
def get_busy_intervals(db, user_id: UUID, start: datetime, end: datetime,
                       exclude_activity: ActivityDTO | None = None) -> list[Interval]
    # manual weekly (expanded over term dates) + one-off + Google busy intervals (calendar service)
    # + sessions of other planned/registered participations; Google intervals within ±5 min of
    # exclude_activity's own sessions are dropped (ADR-12)
def detect_conflict(busy: list[Interval], activity: ActivityDTO,
                    selected_session_ids: list[UUID] | None = None) -> ConflictResult        # pure
def check_conflict(db, user_id: UUID, activity: ActivityDTO,
                   selected_session_ids: list[UUID] | None = None) -> ConflictResult
def parse_timetable_text(db, user_id: UUID, text: str) -> list[BusySlotCreate]              # P1, LLM; text not stored
```

### 4.9 Google Calendar (M7) — `app/modules/calendar/service.py`

```python
def is_configured() -> bool                                              # OAuth client id/secret present (or fake mode)
def get_connection(db, user_id: UUID) -> CalendarConnectionDTO | None
def start_oauth(user_id: UUID) -> tuple[str, str, str]                   # → (authorization_url, state, code_verifier); route keeps state+verifier in the session
def finish_oauth(db, user_id: UUID, code: str, state: str, expected_state: str,
                 code_verifier: str) -> CalendarConnectionDTO            # stores encrypted refresh token, syncs once
def list_calendars(db, user_id: UUID) -> list[CalendarInfo]              # [primary] unless calendar-list scope granted
def select_calendars(db, user_id: UUID, calendar_ids: list[str]) -> CalendarConnectionDTO   # re-syncs
def sync_busy_intervals(db, user_id: UUID) -> CalendarSyncResult         # window now → +60 days; replaces rows
def list_busy_intervals(db, user_id: UUID, start: datetime, end: datetime) -> list[Interval]   # kind=GOOGLE, label=None
def disconnect(db, user_id: UUID) -> None                                # revoke at Google (best effort) + delete rows
def sync_stale_connections(now: datetime) -> int                         # start-up job: active and older than 24 h
# finish_oauth, select_calendars, sync_busy_intervals and disconnect publish UserContextChanged(reason="calendar")
def google_calendar_link(activity: ActivityDTO, session: SessionDTO | None, activity_url: str) -> str | None   # pure; None if no start time
def build_ics(activity: ActivityDTO, sessions: list[SessionDTO], activity_url: str) -> str                   # pure
```

### 4.10 Recommendation (M7) — `app/modules/recommendation/service.py`

```python
def check_eligibility(profile: ProfileDTO, constraints: EligibilityConstraints) -> EligibilityResult   # pure
def get_recommendations(db, user_id: UUID, filters: RecommendationFilters | None = None) -> RecommendationList
def explain_for_user(db, user_id: UUID, activity_id: UUID) -> RecommendationItem | None
def hide_activity(db, user_id: UUID, activity_id: UUID) -> None
def mark_not_interested(db, user_id: UUID, tag: ActivityTag) -> ProfileDTO        # calls profile.update_profile
# v1.3: invalidate_user_cache is private; the cache is cleared by the UserContextChanged handler (§5)
```

### 4.11 Tracker (M8) — `app/modules/tracker/service.py`

```python
def track(db, user_id: UUID, activity_id: UUID) -> ParticipationDTO                 # → interested (idempotent)
def transition(db, user_id: UUID, participation_id: UUID, req: TransitionRequest) -> ParticipationDTO   # calls drl.sync_participation_scores
def get_participation(db, user_id: UUID, participation_id: UUID) -> ParticipationDTO
def list_participations(db, user_id: UUID, statuses: list[ParticipationStatus] | None = None) -> list[ParticipationDTO]
def get_participation_for_activity(db, user_id: UUID, activity_id: UUID) -> ParticipationDTO | None
def list_tracker_user_ids(db, activity_id: UUID, statuses: list[ParticipationStatus]) -> list[UUID]
def add_evidence_note(db, user_id: UUID, participation_id: UUID, kind: Literal["note", "link"], text: str) -> None
def schedule_reminders_for(db, participation_id: UUID) -> None                       # uses notifications.notify / cancel_pending
```

### 4.12 Quality (M3) — `app/modules/quality/guardrails.py`

```python
def prepare_untrusted_text(text: str, max_chars: int = 20000) -> str     # pure: NFC, strip control chars, truncate
def wrap_untrusted(text: str) -> str                                      # pure: <announcement> delimiters, escapes closing tags
def excerpt_in_source(excerpt: str, source_text: str, threshold: int = 90) -> bool   # pure
def contains_injected_value(output: dict, injected_markers: list[str]) -> bool        # tests
```

---

## 5. Domain events (`app/contracts/events.py`)

| Event                 | Fields                                                                                                                     | Publisher                                               | Subscribers                                                                                                                 |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `ActivityPublished`   | activity_id, actor_user_id                                                                                                 | M6                                                      | M5 evaluate                                                                                                                 |
| `ActivityChanged`     | activity_id, revision_id, changed_fields, changes: list[FieldChange], significant, drl_relevant, summary_vi, actor_user_id | M6 (every revision with ≥ 1 change except cancellation) | M5 re-evaluate if drl_relevant; M8 notify planned/registered users (except the actor) if significant, re-schedule reminders |
| `ActivityCancelled`   | activity_id, revision_id, actor_user_id                                                                                    | M6                                                      | M8 notify + cancel reminders                                                                                                |
| `ActivityMerged`      | from_activity_id, into_activity_id, actor_user_id                                                                          | M6                                                      | M8 move participations; M7 move hidden rows; M9 close tasks of `from`                                                       |
| `RegulationActivated` | regulation_version_id                                                                                                      | M4                                                      | M5 re-evaluate published, not-ended activities                                                                              |
| `UserContextChanged`  | user_id, reason ∈ {profile, busy_slots, calendar, scores, target, participation}                                           | M5, M7 calendar, M8                                     | M7 recommendation clears that user's cache (replaces v1.2 `CalendarSynced` and the public `invalidate_user_cache`)          |

Every event inherits `DomainEvent(occurred_at: datetime | None = None)`, a `FrozenModel` (`ConfigDict(frozen=True, extra="forbid")`). Publishers leave `occurred_at` unset; `publish()` fills it with `event.model_copy(update={"occurred_at": now()})`, so subscribers always receive an aware UTC value. Handlers live in the subscriber's `handlers.py`: new session, commit, idempotent, log errors, never raise to the publisher.

---

## 6. LLM gateway (`app/llm/gateway.py`, M1)

```python
class LLMResult(BaseModel, Generic[T]):
    value: T; model_id: str; prompt_version: str; cache_hit: bool; latency_ms: int

def generate_structured(*, purpose: LLMPurpose, prompt_version: str, system_instruction: str,
                        user_content: str | list[Part], schema: type[T], temperature: float = 0.1,
                        cacheable: bool = True, user_id: UUID | None = None,
                        timeout_seconds: float | None = None) -> LLMResult[T]
def evaluate_jev(*, prompt_version: str, state: dict | str, questions: dict[str, dict],
                 timeout_seconds: float | None = None) -> LLMResult[SystemOneResponse]
def generate_text(*, purpose: LLMPurpose, prompt_version: str, system_instruction: str, user_content: str,
                  temperature: float = 0.3, cacheable: bool = True) -> LLMResult[str]     # P1 change summary
def embed_texts(texts: list[str], *, task: Literal["similarity", "retrieval_document", "retrieval_query"]) -> list[list[float]]
def load_prompt(purpose: LLMPurpose, version: str) -> PromptTemplate   # version "<purpose>/vN"
```

Types (implemented in `app/llm/schema.py`; `gateway.py` re-exports `LLMResult` and `PromptTemplate`): `LLMResult[T]` and `PromptTemplate(purpose, version, system, user_template, model_notes)` are frozen models; `Part(mime_type: str, data: bytes)` is the binary input of the P1 poster (P0 passes `str`). `to_gemini_schema(model)` (same file) converts a Pydantic model to the JSON-Schema subset Gemini accepts: it inlines `$defs`, turns `anyOf [X, null]` into `nullable`, drops `title` and `additionalProperties`, and raises `ValueError` for recursive models, other unions or unknown keywords. Prompt files must carry `version: <purpose>/vN` in their front matter; `load_prompt` raises when it differs from the requested version.

Behavior: `google-genai` `client.models.generate_content(model=GEMINI_MODEL, contents=..., config=GenerateContentConfig(system_instruction=..., response_mime_type="application/json", response_schema=<to_gemini_schema output>, temperature=...))` → Pydantic validation → on failure ONE retry with the error locations and messages appended (never the rejected values) → `LLMOutputInvalidError`. Retries ×2 on 429, 5xx, 408, timeouts and connection errors (1 s, then 4 s; request timeout 30 s) → `LLMUnavailableError`; other 4xx, a missing key or model in `real` mode, a quota refusal, a `replay` miss and a `fake` call without an answer also raise `LLMUnavailableError`. Network errors are recognised by class name (the SDK may raise `httpx2` errors). Cache for `cacheable=True` (never `timetable`). One `llm_call_logs` row per call (per API request for embeddings; one `cache_hit` row for a call served from the cache), written in the gateway's own session and committed independently of the caller; the log holds no prompt text and `error` holds only the exception class and HTTP code. Embeddings 768 dims, batch ≤ 100, L2-normalized, cached per text. `LLM_MAX_CALLS_PER_MINUTE` is a token bucket with one token per API request (waits up to 10 s, then `LLMUnavailableError`). No tool calling (no chatbot).

| `LLM_MODE` | Source of the answer                                                                                                                                        | `llm_cache`    | Key needed                   |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------- | ---------------------------- |
| `real`     | cache, else the selected API                                                                                                                                          | read and write | yes (a cache hit needs none) |
| `fake`     | `FakeLLM` rules, else `tests/fixtures/llm/<purpose>/<sha>.json` (`<sha>` = SHA-256 of the normalized input without the model); validated like a real answer | not used       | no                           |
| `replay`   | cache only; a miss raises `LLMUnavailableError`                                                                                                             | read           | no                           |

M2 can set `EXTRACTION_PROVIDER=jev` to make TypeSafe System One the extraction provider. `evaluate_jev` accepts named Noul and Choice questions about allowlisted announcement content. It uses `TYPESAFE_API_KEY`, a pinned `TYPESAFE_MODEL`, a separate `TYPESAFE_MAX_CALLS_PER_MINUTE` bucket and an order-preserving request for the TypeSafe cache key. It validates the response model, question IDs, answer types and choice IDs. Retries for temporary failures respect `Retry-After` and the remaining budget. `JEV_EXTRACTION_TIMEOUT_SECONDS` sets the extraction budget. When `JEV_GEMINI_ASSIST` is enabled, M2 can pass a remaining `timeout_seconds` to `generate_structured` for one Gemini proposal request without retries. Neither provider receives personal data.

M5 can select `DRL_TAGGER_PROVIDER=jev`. Gateway requests whose prompt belongs to
`drl_tagger/` use the `drl_tagger` purpose for cache and usage. The tagger returns
selected regulation features and organizer level. Python applies the regulation.

SDK names were verified against `google-genai` 3.3.0 on 2026-11-21 (DEV-07): `response_schema` accepts the converted dict (the raw Pydantic schema is rejected for `additionalProperties`; `response_json_schema` also works but is not used); `HttpOptions(timeout=...)` in milliseconds; `EmbedContentConfig(task_type, output_dimensionality)`; errors are `errors.ClientError` / `errors.ServerError` with an integer `code`.

---

## 7. Google Calendar client (`app/modules/calendar/google_client.py`, M7)

```python
class GoogleCalendarClient(Protocol):
    def authorization_url(self, state: str, code_challenge: str) -> str
    def exchange_code(self, code: str, code_verifier: str) -> GoogleTokens   # GoogleTokens(refresh_token, access_token, scopes, expires_at)
    def refresh(self, refresh_token: str) -> GoogleTokens                     # raises CalendarAuthExpiredError on invalid_grant
    def list_calendars(self, access_token: str) -> list[CalendarInfo]
    def free_busy(self, access_token: str, calendar_ids: list[str], start: datetime, end: datetime) -> list[Interval]
    def revoke(self, token: str) -> None
def get_client() -> GoogleCalendarClient     # RealGoogleClient or FakeGoogleClient by GOOGLE_CALENDAR_MODE
```

Rules: scopes = narrowest that allow free/busy (target `calendar.freebusy`; plus `calendar.calendarlist.readonly` for calendar selection) — **verify on Day 1–2; fallback `calendar.readonly`** and still store busy intervals only. Redirect URI `http://localhost:8000/calendar/oauth/callback`. `access_type=offline`, `prompt=consent`, PKCE. If Google rejects a 60-day window, split into two 30-day queries. `FakeGoogleClient` returns intervals from `tests/fixtures/calendar/default.json` (dates relative to "next Monday", so fixtures never go stale) and is used in CI and offline demos.

---

## 8. HTML routes

All routes require login except `/login`, `/register`, `/health`. POST routes check CSRF. Partials return fragments.

| Method   | Path                                                                                                    | Owner | Purpose                                                                                                                                                             |
| -------- | ------------------------------------------------------------------------------------------------------- | ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| GET/POST | `/login`, `/register`; POST `/logout`                                                                   | M1    | Auth                                                                                                                                                                |
| GET      | `/health`                                                                                               | M1    | `{status, db, llm_mode, llm, calendar_mode}`; `llm` is `ok`, `misconfigured` (`LLM_MODE=real` without key or model; never makes the status 503), `fake` or `replay` |
| GET      | `/dev/llm-logs`                                                                                         | M1    | LLM call log without content (flag `SHOW_LLM_LOG_PAGE`; login required; 404 when the flag is off)                                                                   |
| GET      | `/`                                                                                                     | M7    | Home: open tasks banner (M9 partial), top 5 recommendations, upcoming tracked activities                                                                            |
| GET      | `/recommendations`; POST `/recommendations/hide`, `/recommendations/not-interested`                     | M7    | Ranked list, corrections                                                                                                                                            |
| GET      | `/partials/for-me/{activity_id}`                                                                        | M7    | "Dành cho bạn" box                                                                                                                                                  |
| GET      | `/calendar?month=YYYY-MM&layers=`                                                                       | M7    | Month calendar: tracked, recommended, busy and all-published layers (Plan 5)                                                                                        |
| GET      | `/calendar/day/{date}`, `/calendar/busy/{date}`                                                         | M7    | Fragments: every item of one day; busy times of one day (times only)                                                                                                |
| GET      | `/calendar/modal/activity/{activity_id}`                                                                | M7    | Fragment: activity summary, track button, add-to-calendar links                                                                                                     |
| GET      | `/calendar/settings`; POST `/calendar/connect`, `/calendar/sync`, `/calendar/calendars`, `/calendar/disconnect` | M7    | Calendar settings, preview of imported busy blocks                                                                                                                  |
| GET      | `/calendar/oauth/callback`                                                                              | M7    | OAuth return                                                                                                                                                        |
| GET      | `/partials/add-to-calendar/{participation_id}`                                                          | M7    | "Thêm vào Google Calendar" buttons (one per selected session)                                                                                                       |
| GET      | `/activities/{id}/calendar.ics?session_id=`                                                             | M7    | `.ics` download                                                                                                                                                     |
| GET      | `/onboarding`; POST `/onboarding/{step}`                                                                | M8    | 3 steps (step 2 = M5 partial, step 3 includes M7 connect button)                                                                                                    |
| GET/POST | `/profile`; POST `/profile/busy-slots`, `/profile/busy-slots/{id}/delete`                               | M8    | Profile, manual slots                                                                                                                                               |
| POST     | `/profile/timetable/parse`, `/profile/timetable/confirm`                                                | M8    | P1                                                                                                                                                                  |
| GET      | `/tracker`; POST `/tracker/track/{activity_id}`, `/tracker/{pid}/transition`, `/tracker/{pid}/evidence` | M8    | Tracker                                                                                                                                                             |
| GET      | `/partials/track-button/{activity_id}`, `/partials/conflict/{activity_id}`                              | M8    | Activity page partials                                                                                                                                              |
| GET      | `/submit`; POST `/submit/text`, `/submit/url`, `/submit/poster` (P1)                                    | M9    | Submission                                                                                                                                                          |
| GET      | `/submissions/{raw_id}`, `/partials/submission-status/{raw_id}`; POST `/submissions/{raw_id}/retry`     | M9    | Status (polls every 2 s)                                                                                                                                            |
| GET      | `/sources`                                                                                              | M9    | Newest article links of the public HCMUS pages as cards; each unsent link has a form that posts to `/submit/url`; sent and auto-published links are listed under "Đã xử lý" |
| GET/POST | `/activities/new?from={raw_id}`                                                                         | M9    | Manual form ("Đây là hoạt động")                                                                                                                                    |
| GET/POST | `/confirm/{activity_id}`                                                                                | M9    | Confirmation screen (all open tasks of that activity)                                                                                                               |
| GET/POST | `/activities/{id}/edit`                                                                                 | M9    | Submitter edit of their published activity                                                                                                                          |
| POST     | `/activities/{id}/refetch`                                                                              | M9    | "Kiểm tra cập nhật"                                                                                                                                                 |
| GET      | `/tasks`, `/partials/open-tasks`                                                                        | M9    | My open verification tasks                                                                                                                                          |
| POST     | `/activities/{id}/feedback`                                                                             | M9    | "Báo sai thông tin" / "Thông tin đúng"                                                                                                                              |
| GET      | `/partials/feedback/{activity_id}`                                                                      | M9    | Banner + report buttons                                                                                                                                             |
| GET/POST | `/reports/{task_id}`                                                                                    | M9    | Submitter resolves a report                                                                                                                                         |
| GET      | `/activities`, `/activities/{id}`, `/partials/revisions/{id}`                                           | M6    | Catalog, activity page shell, history                                                                                                                               |
| GET      | `/dashboard`, `/partials/drl-panel/{activity_id}`, `/partials/score-form`                               | M5    | ĐRL                                                                                                                                                                 |
| POST     | `/scores`, `/scores/{entry_id}`, `/scores/{entry_id}/delete`, `/target`                                 | M5    | Score forms                                                                                                                                                         |
| GET      | `/regulation`                                                                                           | M4    | Categories and rules of the active version                                                                                                                          |
| GET      | `/notifications`, `/partials/bell`; POST `/notifications/{id}/read`, `/notifications/read-all`          | M4    | Notifications                                                                                                                                                       |

---

## 9. Errors

`AppError(code, message_vi, status, details)`; HTML responses render an error fragment (HTMX) or page with the request ID.

| Code                                                  | HTTP      | Meaning                                                                                                                                              |
| ----------------------------------------------------- | --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VALIDATION_ERROR`                                    | 422       | Bad input (per-field details)                                                                                                                        |
| `NOT_FOUND`                                           | 404       | Missing or not owned (incl. someone else's pending activity)                                                                                         |
| `UNAUTHENTICATED`                                     | 401       | Login required                                                                                                                                       |
| `INVALID_TRANSITION`                                  | 409       | Participation state machine violation                                                                                                                |
| `INVALID_STATE`                                       | 409       | Catalog action on an activity in the wrong state (e.g. publishing a non-pending activity)                                                            |
| `NOTICE_TARGET_NOT_FOUND`                             | 422       | 1.3.1: a cancel/postpone notice names no activity in the catalog (M6 raises, M9 catches and records `PipelineOutcome(kind=notice_target_not_found)`) |
| `TASK_CLOSED`                                         | 409       | Verification task already answered or expired                                                                                                        |
| `NOT_SUBMITTER`                                       | 403       | Action reserved to the activity's submitter                                                                                                          |
| `DUPLICATE_FEEDBACK`                                  | 409       | Same report twice                                                                                                                                    |
| `UNSUPPORTED_SOURCE` / `FETCH_FAILED` / `BLOCKED_URL` | 422       | URL submission problems                                                                                                                              |
| `TEXT_TOO_SHORT` / `TEXT_TOO_LONG`                    | 422       | Submission length                                                                                                                                    |
| `LLM_UNAVAILABLE` / `LLM_INVALID_OUTPUT`              | 503 / 502 | Gemini problems after retries                                                                                                                        |
| `CALENDAR_NOT_CONFIGURED`                             | 503       | OAuth client missing                                                                                                                                 |
| `CALENDAR_AUTH_EXPIRED`                               | 409       | Token invalid/expired → reconnect                                                                                                                    |
| `CALENDAR_UNAVAILABLE`                                | 503       | Google API error after retries                                                                                                                       |
| `RATE_LIMITED`                                        | 429       | Login attempts                                                                                                                                       |
| `INTERNAL`                                            | 500       | Unexpected                                                                                                                                           |

Exception class for each code: `handoff/Module_IO_Rules.md` §8.1. 404 vs 403 rule: §8.2 there (IO-54).

---

## 10. Contract change process

1. Issue "Contract change: <what>" naming affected modules.
2. PR touches `app/contracts/` (+ this document) only, with a migration if needed.
3. Approval: M1 + owners of every module importing the changed type. Additive changes after Day 3: M1 alone.
4. Breaking changes after Day 7: team decision in stand-up.
5. Bump `CONTRACTS_VERSION` (semver) and note it in `CHANGELOG.md`. Current version: `1.3.2`.
