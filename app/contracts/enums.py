"""All StrEnum types shared across modules.

Owner: M1 | Layer: L0 | Status: implemented (T1.2; contracts 1.3.1 adds NoticeKind, NoticeAction)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §2
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from enum import StrEnum

# --- v1.2 enums (docs/03 §2) -------------------------------------------------------------------


class InputType(StrEnum):
    TEXT = "text"
    URL = "url"
    POSTER = "poster"


class FetchStatus(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    OK = "ok"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"
    BLOCKED = "blocked"


class RawStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class ActivityFormat(StrEnum):
    OFFLINE = "offline"
    ONLINE = "online"
    HYBRID = "hybrid"


class ActivityStatus(StrEnum):
    # DRAFT is not used by P0 flows; it stays for spec §6.6.9 compatibility.
    DRAFT = "draft"
    PENDING_CONFIRMATION = "pending_confirmation"
    PENDING_REVIEW = "pending_review"
    PUBLISHED = "published"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class RejectReason(StrEnum):
    NOT_ACTIVITY = "not_activity"
    EXPIRED = "expired"
    MERGED = "merged"
    ADMIN_REJECTED = "admin_rejected"


class AttendanceRequirement(StrEnum):
    ALL_SESSIONS = "all_sessions"
    ANY_ONE_SESSION = "any_one_session"
    SPECIFIC_SESSIONS = "specific_sessions"
    UNKNOWN = "unknown"


class ParticipantRole(StrEnum):
    PARTICIPANT = "participant"
    VOLUNTEER = "volunteer"
    ORGANIZER = "organizer"
    COMPETITOR = "competitor"
    OTHER = "other"


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ValueSource(StrEnum):
    AI = "ai"
    USER = "user"


class ActivityField(StrEnum):
    """User-facing field groups (forms, uncertainty, sources, reports). Values = IO rules §4."""

    TITLE = "title"
    SUMMARY = "summary"
    ORGANIZER = "organizer"
    FORMAT = "format"
    LOCATION = "location"
    START = "start"
    END = "end"
    SESSIONS = "sessions"
    ATTENDANCE = "attendance_requirement"
    REGISTRATION_DEADLINE = "registration_deadline"
    REGISTRATION_URL = "registration_url"
    ELIGIBILITY = "eligibility"
    ROLES = "roles_offered"
    EVIDENCE = "required_evidence"
    TAGS = "tags"
    EXPLICIT_DRL = "explicit_drl"
    STATUS = "status"


class DRLBasis(StrEnum):
    EXPLICIT = "explicit"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class OverallBasis(StrEnum):
    EXPLICIT = "explicit"
    ESTIMATED = "estimated"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class OrganizerLevel(StrEnum):
    UNIVERSITY = "university"
    FACULTY = "faculty"
    CLASS = "class"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


class ScoreSource(StrEnum):
    SELF_REPORTED = "self_reported"
    SYSTEM_ESTIMATED = "system_estimated"
    OFFICIAL = "official"


class ParticipationStatus(StrEnum):
    INTERESTED = "interested"
    PLANNED = "planned"
    REGISTERED = "registered"
    ATTENDED = "attended"
    CONFIRMED = "confirmed"
    NOT_AWARDED = "not_awarded"
    WITHDRAWN = "withdrawn"
    MISSED = "missed"


class ConflictStatus(StrEnum):
    NO_CONFLICT = "no_conflict"
    PARTIAL = "partial"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"


class EligibilityStatus(StrEnum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    UNKNOWN = "unknown"


class DuplicateDecision(StrEnum):
    SAME = "same"
    POSSIBLE = "possible"
    DIFFERENT = "different"


class VerificationTaskType(StrEnum):
    UNCERTAIN_FIELDS = "uncertain_fields"
    POSSIBLE_DUPLICATE = "possible_duplicate"
    CONFLICTING_UPDATE = "conflicting_update"
    REPORT_RESOLUTION = "report_resolution"


class TaskStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    EXPIRED = "expired"


class FeedbackKind(StrEnum):
    WRONG = "wrong"
    CORRECT = "correct"


class RevisionReason(StrEnum):
    MERGE = "merge"
    REFETCH = "refetch"
    USER_CONFIRMATION = "user_confirmation"
    CONFLICT_RESOLUTION = "conflict_resolution"
    REPORT_CORRECTION = "report_correction"
    SUBMITTER_EDIT = "submitter_edit"
    CANCELLATION = "cancellation"
    ADMIN_MODERATION = "admin_moderation"


class NotificationType(StrEnum):
    REMINDER_DEADLINE = "reminder_deadline"
    REMINDER_START = "reminder_start"
    ACTIVITY_CHANGED = "activity_changed"
    TIME_UNKNOWN = "time_unknown"
    VERIFICATION_NEEDED = "verification_needed"
    REPORT_RECEIVED = "report_received"
    MODERATION_DECISION = "moderation_decision"


class PipelineOutcomeKind(StrEnum):
    CREATED_PUBLISHED = "created_published"
    PENDING_REVIEW = "pending_review"
    NEEDS_CONFIRMATION = "needs_confirmation"
    MERGED = "merged"
    MERGED_NEEDS_CONFIRMATION = "merged_needs_confirmation"
    NOT_ACTIVITY = "not_activity"
    REUSED_PREVIOUS = "reused_previous"
    FAILED = "failed"
    NOTICE_TARGET_NOT_FOUND = "notice_target_not_found"  # 1.3.1: cancel/postpone notice, no target


class CalendarStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class ActivityTag(StrEnum):
    """Vocabulary of activity tags; Vietnamese labels live in data/vocab/activity_tags.yaml."""

    VOLUNTEER = "volunteer"
    COMMUNITY_SERVICE = "community_service"
    ACADEMIC_SEMINAR = "academic_seminar"
    WORKSHOP_SKILLS = "workshop_skills"
    COMPETITION_ACADEMIC = "competition_academic"
    COMPETITION_SPORTS = "competition_sports"
    SPORTS = "sports"
    ARTS_CULTURE = "arts_culture"
    POLITICAL_EDUCATION = "political_education"
    YOUTH_UNION = "youth_union"
    CAREER = "career"
    BLOOD_DONATION = "blood_donation"
    ENVIRONMENT = "environment"
    SURVEY_OR_ONLINE_TEST = "survey_or_online_test"
    CLUB_ACTIVITY = "club_activity"
    OTHER = "other"


# --- New in v1.3 (docs/03 §2, IO rules §12.1) --------------------------------------------------


class ExtractionStatus(StrEnum):
    OK = "ok"
    NOT_ACTIVITY = "not_activity"
    INVALID = "invalid"
    FAILED = "failed"


class LLMPurpose(StrEnum):
    EXTRACTION = "extraction"
    DRL_TAGGER = "drl_tagger"
    EMBEDDING = "embedding"
    REGULATION_DRAFT = "regulation_draft"
    POSTER = "poster"
    TIMETABLE = "timetable"
    CHANGE_SUMMARY = "change_summary"


class LLMCallStatus(StrEnum):
    OK = "ok"
    INVALID_OUTPUT = "invalid_output"
    ERROR = "error"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"


class FeedbackStatus(StrEnum):
    OPEN = "open"
    APPLIED = "applied"
    KEPT = "kept"


class RegulationStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class TermScope(StrEnum):
    SEMESTER = "semester"
    SCHOOL_YEAR = "school_year"


class BusySlotKind(StrEnum):
    WEEKLY = "weekly"
    ONE_OFF = "one_off"


class BusySlotSource(StrEnum):
    MANUAL = "manual"
    TIMETABLE_IMPORT = "timetable_import"


class EvidenceKind(StrEnum):
    NOTE = "note"
    LINK = "link"
    FILE = "file"


class IntervalKind(StrEnum):
    CLASS = "class"
    BUSY = "busy"
    GOOGLE = "google"
    ACTIVITY = "activity"


class ScoreStage(StrEnum):
    PLANNED = "planned"
    ATTENDED = "attended"


class UncertaintyCode(StrEnum):
    MISSING = "missing"
    YEAR_INFERRED = "year_inferred"
    DATE_UNPARSEABLE = "date_unparseable"
    END_BEFORE_START = "end_before_start"
    EXCERPT_NOT_FOUND = "excerpt_not_found"
    CONTRADICTORY_VALUES = "contradictory_values"
    POINTS_OVER_CATEGORY_MAX = "points_over_category_max"
    CATEGORY_UNMAPPED = "category_unmapped"
    CAMPUS_UNMAPPED = "campus_unmapped"


class WarningCode(StrEnum):
    # Initial list; additions are additive changes approved by M1.
    TITLE_MISSING = "title_missing"
    TOO_MANY_ACTIVITIES = "too_many_activities"
    TEXT_TRUNCATED = "text_truncated"
    YEAR_INFERRED = "year_inferred"
    DATE_UNPARSEABLE = "date_unparseable"
    CONTRADICTORY_VALUES = "contradictory_values"
    END_SWAPPED = "end_swapped"
    END_DROPPED = "end_dropped"
    SESSION_OUTSIDE_RANGE = "session_outside_range"
    DEADLINE_AFTER_START = "deadline_after_start"
    POINTS_INVALID = "points_invalid"
    POINTS_OVER_CATEGORY_MAX = "points_over_category_max"
    CATEGORY_UNMAPPED = "category_unmapped"
    EXCERPT_NOT_FOUND = "excerpt_not_found"
    TAG_DROPPED = "tag_dropped"
    CAMPUS_UNMAPPED = "campus_unmapped"
    FACULTY_UNMAPPED = "faculty_unmapped"
    URL_INVALID = "url_invalid"


# --- New in v1.3.1 (cancel / postpone notices; docs/03 §2, §3.2, §3.5) ---------------------------


class NoticeKind(StrEnum):
    """What an announcement says about an activity that already exists (M2 fills, M6 acts)."""

    NONE = "none"  # ordinary announcement
    CANCELLED = "cancelled"
    POSTPONED = "postponed"
    UNCLEAR = "unclear"  # a cancel-or-postpone notice that M2 cannot classify; also a legacy flag


class NoticeAction(StrEnum):
    """The submitter's answer to a notice task on the confirmation screen (M9 -> M6)."""

    KEEP = "keep"
    CANCEL = "cancel"
    POSTPONE = "postpone"
