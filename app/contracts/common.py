"""Page, Interval, FieldWarning, UncertainField and other shared value types.

Owner: M1 | Layer: L0 | Status: implemented (T1.2)
Frozen shared types (docs/03 §2-§3). Change only through the contract change process (docs/03 §10).
Contract: docs/03 §3.1
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.contracts.enums import ActivityField, IntervalKind, UncertaintyCode, WarningCode


class FrozenModel(BaseModel):
    """Base of every frozen contract DTO: immutable, unknown fields rejected (IO-28).

    The four input DTOs that docs/03 marks "not frozen" (ActivityEdit, ConfirmationAnswer,
    ProfileUpdate, TransitionRequest) derive from BaseModel directly and set only extra="forbid".
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class Page[T](FrozenModel):
    """One page of results; ``page`` starts at 1 (IO-24)."""

    items: list[T]
    total: int
    page: int
    page_size: int


class CurrentUser(FrozenModel):
    """The logged-in user. ``email`` is shown only to its owner (IO-30)."""

    id: UUID
    email: str
    display_name: str | None


class Interval(FrozenModel):
    """Half-open time range [start, end) (IO-34).

    ``label`` holds only the detail (slot label or activity title); templates add the source
    label from ``kind``: class -> "Lịch học", busy -> "Lịch bận", google -> "Lịch Google",
    activity -> "Hoạt động khác".
    """

    start: datetime
    end: datetime
    kind: IntervalKind
    label: str | None = None


class ConflictSource(FrozenModel):
    kind: IntervalKind
    label: str | None


class FieldWarning(FrozenModel):
    field: ActivityField | None  # None = whole activity
    code: WarningCode
    message_vi: str


class UncertainField(FrozenModel):
    field: ActivityField
    code: UncertaintyCode
    message_vi: str  # shown highlighted to the user


class PointRange(FrozenModel):
    min: float
    max: float


class Suggestion(FrozenModel):
    value: str
    users: int
