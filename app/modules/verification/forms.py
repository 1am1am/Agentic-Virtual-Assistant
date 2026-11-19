"""Form parsing, confirmation validation and conflict -> ActivityEdit conversion (T9.5, T9.6).

Owner: M9 | Layer: L5 | Status: implemented (T9.5, T9.6)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from app.contracts.activity import (
    ActivityDTO,
    ActivityEdit,
    FieldConflict,
    SessionEdit,
)
from app.contracts.common import UncertainField
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    ParticipantRole,
    VerificationTaskType,
)
from app.contracts.extraction import EligibilityConstraints, ExplicitDRLClaim
from app.contracts.verification import ConfirmationAnswer, VerificationTaskDTO
from app.modules.ingestion.content import ValidationError, raise_app_error

_FIELD_TO_EDIT_ATTRS: dict[ActivityField, tuple[str, ...]] = {
    ActivityField.TITLE: ("title",),
    ActivityField.SUMMARY: ("summary",),
    ActivityField.ORGANIZER: ("organizer",),
    ActivityField.FORMAT: ("format",),
    ActivityField.LOCATION: ("location_text", "campus_code", "online_platform"),
    ActivityField.START: ("start_at", "start_has_time"),
    ActivityField.END: ("end_at",),
    ActivityField.SESSIONS: ("sessions",),
    ActivityField.ATTENDANCE: ("attendance_requirement",),
    ActivityField.REGISTRATION_DEADLINE: ("registration_deadline",),
    ActivityField.REGISTRATION_URL: ("registration_url",),
    ActivityField.ELIGIBILITY: ("eligibility",),
    ActivityField.ROLES: ("roles_offered",),
    ActivityField.EVIDENCE: ("required_evidence",),
    ActivityField.TAGS: ("tags",),
    ActivityField.EXPLICIT_DRL: ("explicit_drl",),
}


def field_is_edited_in_activity_edit(edit: ActivityEdit | None, field: ActivityField) -> bool:
    """[pure] Return True if `edit` explicitly sets at least one attribute belonging to `field`.

    >>> field_is_edited_in_activity_edit(ActivityEdit(title="Hội thảo mới"), ActivityField.TITLE)
    True
    >>> field_is_edited_in_activity_edit(ActivityEdit(title="Hội thảo mới"), ActivityField.START)
    False
    """
    if edit is None:
        return False
    attrs = _FIELD_TO_EDIT_ATTRS.get(field, ())
    return any(attr in edit.model_fields_set for attr in attrs)


def collect_highlighted_fields(
    tasks: Sequence[VerificationTaskDTO],
    activity_uncertain_fields: Sequence[UncertainField] = (),
) -> list[ActivityField]:
    """[pure] Collect unique highlighted uncertain `ActivityField`s in order of appearance."""
    seen: set[ActivityField] = set()
    ordered: list[ActivityField] = []
    for task in tasks:
        if task.type == VerificationTaskType.UNCERTAIN_FIELDS:
            for uf in task.payload.uncertain_fields:
                if uf.field not in seen:
                    seen.add(uf.field)
                    ordered.append(uf.field)
    for uf in activity_uncertain_fields:
        if uf.field not in seen:
            seen.add(uf.field)
            ordered.append(uf.field)
    return ordered


def validate_confirmation_answer(
    answer: ConfirmationAnswer,
    tasks: Sequence[VerificationTaskDTO],
    activity_uncertain_fields: Sequence[UncertainField] = (),
) -> list[ActivityField]:
    """[pure] Validate a submitter's `ConfirmationAnswer` against open verification tasks.

    - If `answer.is_activity` is False ("Không phải hoạt động"), returns `[]`.
    - If an open `POSSIBLE_DUPLICATE` task exists, `answer.duplicate_choice` must be `"same"` or `"different"`.
    - Otherwise every highlighted uncertain field must be in `answer.confirmed_fields` or edited in `answer.edit`
      (else raises `ValidationError` 422 "Vui lòng kiểm tra các mục được tô sáng").
    """
    if not answer.is_activity:
        return []

    has_duplicate_task = any(t.type == VerificationTaskType.POSSIBLE_DUPLICATE for t in tasks)
    if has_duplicate_task and answer.duplicate_choice not in ("same", "different"):
        raise_app_error(
            ValidationError,
            "Vui lòng chọn 'Cùng hoạt động' hoặc 'Khác hoạt động'.",
            details={"duplicate_choice": "Vui lòng chọn một phương án."},
        )

    if answer.duplicate_choice == "same":
        return list(answer.confirmed_fields)

    highlighted = collect_highlighted_fields(tasks, activity_uncertain_fields)
    confirmed_set = set(answer.confirmed_fields)
    missing: list[ActivityField] = []
    for field in highlighted:
        if field not in confirmed_set and not field_is_edited_in_activity_edit(answer.edit, field):
            missing.append(field)

    if missing:
        raise_app_error(
            ValidationError,
            "Vui lòng kiểm tra các mục được tô sáng",
            details={f.value: "Vui lòng kiểm tra các mục được tô sáng" for f in missing},
        )

    all_confirmed: list[ActivityField] = list(answer.confirmed_fields)
    for field in highlighted:
        if field not in all_confirmed:
            all_confirmed.append(field)
    return all_confirmed


def _parse_iso_dt(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=UTC)
    if isinstance(val, str):
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return None


def build_conflict_resolution_edit(
    conflicts: Sequence[FieldConflict],
    field_choices: Mapping[ActivityField, Literal["existing", "new"]],
    *,
    user_override_edit: ActivityEdit | None = None,
) -> ActivityEdit:
    """[pure] Convert chosen `"new"` `FieldConflict` entries into a scoped `ActivityEdit`.

    Preserves unmentioned `ActivityField.LOCATION` subfields (`location_text`, `campus_code`,
    `online_platform`): when a conflict payload is a mapping where some subkeys are `None`
    (not provided by the new source), only non-None subkeys are set in `ActivityEdit`, unless
    the user explicitly overrode them in `user_override_edit` (M6 technical handoff §LOCATION).
    """
    kwargs: dict[str, Any] = {}

    for conflict in conflicts:
        if field_choices.get(conflict.field) != "new":
            continue
        field = conflict.field
        new_val = conflict.new

        if field == ActivityField.TITLE:
            kwargs["title"] = str(new_val) if new_val is not None else None
        elif field == ActivityField.SUMMARY:
            kwargs["summary"] = str(new_val) if new_val is not None else None
        elif field == ActivityField.ORGANIZER:
            kwargs["organizer"] = str(new_val) if new_val is not None else None
        elif field == ActivityField.FORMAT:
            kwargs["format"] = ActivityFormat(str(new_val)) if new_val is not None else None
        elif field == ActivityField.LOCATION:
            if isinstance(new_val, Mapping):
                for subkey in ("location_text", "campus_code", "online_platform"):
                    if subkey in new_val and new_val[subkey] is not None:
                        kwargs[subkey] = str(new_val[subkey])
            elif isinstance(new_val, str):
                kwargs["location_text"] = new_val
        elif field == ActivityField.START:
            if isinstance(new_val, Mapping):
                if "start_at" in new_val:
                    kwargs["start_at"] = _parse_iso_dt(new_val.get("start_at"))
                if "start_has_time" in new_val and new_val.get("start_has_time") is not None:
                    kwargs["start_has_time"] = bool(new_val.get("start_has_time"))
            else:
                kwargs["start_at"] = _parse_iso_dt(new_val)
        elif field == ActivityField.END:
            kwargs["end_at"] = _parse_iso_dt(new_val)
        elif field == ActivityField.SESSIONS:
            if isinstance(new_val, list):
                sessions: list[SessionEdit] = []
                for item in new_val:
                    if isinstance(item, Mapping):
                        sessions.append(
                            SessionEdit(
                                label=item.get("label"),
                                start_at=_parse_iso_dt(item.get("start_at")),
                                start_has_time=bool(item.get("start_has_time", False)),
                                end_at=_parse_iso_dt(item.get("end_at")),
                                location_text=item.get("location_text"),
                            )
                        )
                kwargs["sessions"] = sessions
        elif field == ActivityField.ATTENDANCE:
            kwargs["attendance_requirement"] = (
                AttendanceRequirement(str(new_val)) if new_val is not None else None
            )
        elif field == ActivityField.REGISTRATION_DEADLINE:
            kwargs["registration_deadline"] = _parse_iso_dt(new_val)
        elif field == ActivityField.REGISTRATION_URL:
            kwargs["registration_url"] = str(new_val) if new_val is not None else None
        elif field == ActivityField.ELIGIBILITY:
            if isinstance(new_val, Mapping):
                kwargs["eligibility"] = EligibilityConstraints.model_validate(new_val)
        elif field == ActivityField.ROLES:
            if isinstance(new_val, list):
                kwargs["roles_offered"] = [ParticipantRole(str(r)) for r in new_val]
        elif field == ActivityField.EVIDENCE:
            kwargs["required_evidence"] = str(new_val) if new_val is not None else None
        elif field == ActivityField.TAGS:
            if isinstance(new_val, list):
                kwargs["tags"] = [ActivityTag(str(t)) for t in new_val]
        elif field == ActivityField.EXPLICIT_DRL and isinstance(new_val, list):
            kwargs["explicit_drl"] = [
                ExplicitDRLClaim.model_validate(c) for c in new_val if isinstance(c, Mapping)
            ]

    if user_override_edit is not None:
        for attr in user_override_edit.model_fields_set:
            kwargs[attr] = getattr(user_override_edit, attr)

    return ActivityEdit(**kwargs)


def build_single_field_edit(field: ActivityField, value: str) -> ActivityEdit:
    """[pure] Build an `ActivityEdit` updating a single reportable `ActivityField` from a suggested string.

    >>> edit = build_single_field_edit(ActivityField.TITLE, "Hội thảo Khoa học 2026")
    >>> edit.title == "Hội thảo Khoa học 2026" and "title" in edit.model_fields_set
    True
    """
    cleaned = value.strip()
    if field == ActivityField.TITLE:
        return ActivityEdit(title=cleaned)
    if field == ActivityField.ORGANIZER:
        return ActivityEdit(organizer=cleaned)
    if field == ActivityField.LOCATION:
        return ActivityEdit(location_text=cleaned)
    if field == ActivityField.REGISTRATION_URL:
        return ActivityEdit(registration_url=cleaned)
    if field == ActivityField.FORMAT:
        return ActivityEdit(format=ActivityFormat(cleaned))
    if field == ActivityField.START:
        dt = _parse_iso_dt(cleaned)
        return ActivityEdit(start_at=dt, start_has_time=True)
    if field == ActivityField.REGISTRATION_DEADLINE:
        return ActivityEdit(registration_deadline=_parse_iso_dt(cleaned))
    raise_app_error(
        ValidationError,
        f"Không thể tự động áp dụng trường {field.value}.",
    )
    return ActivityEdit()


def parse_activity_edit_from_form(
    form: Mapping[str, Any],
    *,
    existing: ActivityDTO | None = None,
) -> ActivityEdit:
    """Parse HTML form fields into an `ActivityEdit`, setting only submitted attributes."""
    kwargs: dict[str, Any] = {}

    if "title" in form:
        val = str(form.get("title") or "").strip()
        kwargs["title"] = val or None
    if "summary" in form:
        val = str(form.get("summary") or "").strip()
        kwargs["summary"] = val or None
    if "organizer" in form:
        val = str(form.get("organizer") or "").strip()
        kwargs["organizer"] = val or None
    if "format" in form:
        val = str(form.get("format") or "").strip()
        if val:
            try:
                kwargs["format"] = ActivityFormat(val)
            except ValueError:
                raise_app_error(
                    ValidationError,
                    "Hình thức hoạt động không hợp lệ.",
                    details={ActivityField.FORMAT.value: "Hình thức không hợp lệ."},
                )
        elif existing is not None:
            kwargs["format"] = None
    if "location_text" in form:
        val = str(form.get("location_text") or "").strip()
        kwargs["location_text"] = val or None
    if "campus_code" in form:
        val = str(form.get("campus_code") or "").strip()
        kwargs["campus_code"] = val or None
    if "online_platform" in form:
        val = str(form.get("online_platform") or "").strip()
        kwargs["online_platform"] = val or None
    if "start_at" in form:
        val = str(form.get("start_at") or "").strip()
        if val:
            try:
                dt = _parse_iso_dt(val)
                kwargs["start_at"] = dt
                kwargs["start_has_time"] = "T" in val or ":" in val
            except ValueError:
                raise_app_error(
                    ValidationError,
                    "Thời gian bắt đầu không đúng định dạng.",
                    details={ActivityField.START.value: "Thời gian bắt đầu không hợp lệ."},
                )
        elif existing is not None:
            kwargs["start_at"] = None
    if "end_at" in form:
        val = str(form.get("end_at") or "").strip()
        if val:
            try:
                kwargs["end_at"] = _parse_iso_dt(val)
            except ValueError:
                raise_app_error(
                    ValidationError,
                    "Thời gian kết thúc không đúng định dạng.",
                    details={ActivityField.END.value: "Thời gian kết thúc không hợp lệ."},
                )
        elif existing is not None:
            kwargs["end_at"] = None
    if "registration_deadline" in form:
        val = str(form.get("registration_deadline") or "").strip()
        if val:
            try:
                kwargs["registration_deadline"] = _parse_iso_dt(val)
            except ValueError:
                raise_app_error(
                    ValidationError,
                    "Hạn đăng ký không đúng định dạng.",
                    details={
                        ActivityField.REGISTRATION_DEADLINE.value: "Hạn đăng ký không hợp lệ."
                    },
                )
        elif existing is not None:
            kwargs["registration_deadline"] = None
    if "registration_url" in form:
        val = str(form.get("registration_url") or "").strip()
        kwargs["registration_url"] = val or None
    if "required_evidence" in form:
        val = str(form.get("required_evidence") or "").strip()
        kwargs["required_evidence"] = val or None

    return ActivityEdit(**kwargs)
