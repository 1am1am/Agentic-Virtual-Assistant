"""TEMPORARY local copies of the contract types M2 needs before M1 merges T1.2 and T1.4.

Owner: M2 | Layer: L2 | Status: temporary
Private to this module: other modules must not import it.

`app/contracts/` and `app/core/timeutil.py` are still skeletons on `main`. The definitions below
are copied verbatim from docs/03 §2 and §3.1 (contracts 1.3.0) so the pure extraction logic can be
written and tested now. When T1.2 / T1.4 are merged:
1. replace every `from app.modules.extraction._pending_contracts import X` with the import from
   `app.contracts.enums`, `app.contracts.common` or `app.core.timeutil`;
2. delete this file.
Never add anything here that is not in docs/03.
"""

from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")  # app.core.timeutil.LOCAL_TZ


class ActivityFormat(StrEnum):
    OFFLINE = "offline"
    ONLINE = "online"
    HYBRID = "hybrid"


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ActivityField(StrEnum):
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


class FieldWarning(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: ActivityField | None  # None = whole activity
    code: WarningCode
    message_vi: str


class UncertainField(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: ActivityField
    code: UncertaintyCode
    message_vi: str
