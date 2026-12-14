"""Form parsing, confirmation validation and conflict -> ActivityEdit conversion (T9.5, T9.6).

Owner: M9 | Layer: L5 | Status: implemented (T9.5, T9.6)
Private to this module: other modules must not import it.
Module doc: docs/modules/M09_Ingestion_and_User_Verification.md
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import app.modules.ingestion.service as ingestion_service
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
    NoticeAction,
    NoticeKind,
    ParticipantRole,
    VerificationTaskType,
)
from app.contracts.extraction import EligibilityConstraints, ExplicitDRLClaim
from app.contracts.verification import ConfirmationAnswer, VerificationTaskDTO
from app.core.timeutil import to_local
from app.modules.verification.tasks import ValidationError, raise_app_error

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
        highlighted = collect_highlighted_fields(tasks, activity_uncertain_fields)
        confirmed_set = set(answer.confirmed_fields)
        unconfirmed_new = [
            field
            for field in highlighted
            if answer.field_choices.get(field) == "new" and field not in confirmed_set
        ]
        if unconfirmed_new:
            raise_app_error(
                ValidationError,
                "Vui lòng xác nhận các giá trị mới còn chưa rõ trước khi áp dụng.",
                details={
                    f.value: "Giá trị mới này AI còn chưa chắc chắn; hãy xác nhận trước khi áp dụng."
                    for f in unconfirmed_new
                },
            )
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


def validate_merge_conflict_choices(
    conflicts: Sequence[FieldConflict],
    field_choices: Mapping[ActivityField, Literal["existing", "new"]],
    uncertain_fields: Sequence[UncertainField],
    confirmed_fields: Sequence[ActivityField],
) -> None:
    """[pure] Ensure every merge conflict has an existing/new choice and uncertain new values are confirmed."""
    missing = [c.field for c in conflicts if field_choices.get(c.field) not in ("existing", "new")]
    if missing:
        raise_app_error(
            ValidationError,
            "Vui lòng chọn giữ giá trị hiện tại hoặc lấy giá trị mới cho từng mục thay đổi.",
            details={f.value: "Vui lòng chọn một phương án." for f in missing},
        )
    uncertain_set = {u.field for u in uncertain_fields}
    confirmed_set = set(confirmed_fields)
    unconfirmed_new = [
        c.field
        for c in conflicts
        if field_choices.get(c.field) == "new"
        and c.field in uncertain_set
        and c.field not in confirmed_set
    ]
    if unconfirmed_new:
        raise_app_error(
            ValidationError,
            "Vui lòng xác nhận các giá trị mới còn chưa rõ trước khi áp dụng.",
            details={
                f.value: "Giá trị mới này AI còn chưa chắc chắn; hãy xác nhận trước khi áp dụng."
                for f in unconfirmed_new
            },
        )


_POSTPONEMENT_SCHEDULE_FIELDS: frozenset[ActivityField] = frozenset(
    {
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.REGISTRATION_DEADLINE,
        ActivityField.LOCATION,
    }
)
_POSTPONEMENT_SCHEDULE_EDIT_ATTRS: frozenset[str] = frozenset(
    {
        "start_at",
        "start_has_time",
        "end_at",
        "sessions",
        "registration_deadline",
        "location_text",
        "campus_code",
        "online_platform",
    }
)


def sanitize_field_choices_for_catalog(
    field_choices: Mapping[ActivityField, Literal["existing", "new"]],
) -> dict[ActivityField, Literal["existing", "new"]]:
    """[pure] Strip `ActivityField.STATUS` from `field_choices` before passing to M6 (IO-26).

    >>> sanitize_field_choices_for_catalog({ActivityField.TITLE: "new", ActivityField.STATUS: "new"})
    {<ActivityField.TITLE: 'title'>: 'new'}
    """
    return {
        field: choice
        for field, choice in field_choices.items()
        if field != ActivityField.STATUS and choice in ("existing", "new")
    }


def resolve_conflict_notice_decision(
    answer: ConfirmationAnswer,
    conflict_tasks: Sequence[VerificationTaskDTO],
) -> Literal["ignore_target", "cancel", "postpone", "apply_conflicts"]:
    """[pure] Validate the notice action and permitted catalog target (1.3.1)."""
    notice = next((task for task in conflict_tasks if task.payload.notice_kind), None)
    action = answer.notice_action
    if notice is None:
        if action is not None:
            raise ValidationError("Yêu cầu này không có thông báo hủy hoặc hoãn.")
        return "apply_conflicts"
    if action is NoticeAction.KEEP:
        return "ignore_target"
    allowed_targets = notice.payload.notice_target_ids or [notice.activity_id]
    chosen_target = answer.notice_target_activity_id
    if chosen_target is not None:
        if chosen_target not in allowed_targets:
            raise_app_error(
                ValidationError,
                "Hoạt động đích được chọn không nằm trong danh sách ứng viên hợp lệ của thông báo.",
                details={"notice_target_activity_id": "Hoạt động đích không hợp lệ."},
            )
    elif len(allowed_targets) > 1:
        raise_app_error(
            ValidationError,
            "Vui lòng xác nhận hoạt động đích bị ảnh hưởng trước khi áp dụng thông báo hủy hoặc hoãn.",
            details={"notice_target_activity_id": "Vui lòng chọn hoạt động bị ảnh hưởng."},
        )

    if action == NoticeAction.CANCEL and notice.payload.notice_kind != NoticeKind.POSTPONED:
        return "cancel"
    if action == NoticeAction.POSTPONE and notice.payload.notice_kind != NoticeKind.CANCELLED:
        return "postpone"
    raise ValidationError("Vui lòng chọn hành động phù hợp với thông báo hủy hoặc hoãn.")


def _parse_iso_dt(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.astimezone(UTC) if val.tzinfo is not None else val.replace(tzinfo=UTC)
    if isinstance(val, str):
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return None


def build_conflict_resolution_edit(
    conflicts: Sequence[FieldConflict],
    field_choices: Mapping[ActivityField, Literal["existing", "new"]],
    *,
    user_override_edit: ActivityEdit | None = None,
    allowed_fields: frozenset[ActivityField] | set[ActivityField] | None = None,
) -> ActivityEdit:
    """[pure] Convert chosen `"new"` `FieldConflict` entries into a scoped `ActivityEdit`.

    Preserves unmentioned `ActivityField.LOCATION` subfields (`location_text`, `campus_code`,
    `online_platform`) and never overwrites existing schedule fields (`start_at`, `end_at`,
    `sessions`, `registration_deadline`) with `None` or empty values from a notice lacking
    a new schedule (INV-11, B04/B05).
    """
    kwargs: dict[str, Any] = {}
    clean_choices = sanitize_field_choices_for_catalog(field_choices)

    for conflict in conflicts:
        field = conflict.field
        if allowed_fields is not None and field not in allowed_fields:
            continue
        if clean_choices.get(field) != "new":
            continue
        new_val = conflict.new

        if field == ActivityField.TITLE:
            if new_val is not None and str(new_val).strip():
                kwargs["title"] = str(new_val)
        elif field == ActivityField.SUMMARY:
            if new_val is not None:
                kwargs["summary"] = str(new_val)
        elif field == ActivityField.ORGANIZER:
            if new_val is not None:
                kwargs["organizer"] = str(new_val)
        elif field == ActivityField.FORMAT:
            if new_val is not None:
                kwargs["format"] = ActivityFormat(str(new_val))
        elif field == ActivityField.LOCATION:
            if isinstance(new_val, Mapping):
                for subkey in ("location_text", "campus_code", "online_platform"):
                    if subkey in new_val and new_val[subkey] is not None:
                        kwargs[subkey] = str(new_val[subkey])
            elif isinstance(new_val, str):
                kwargs["location_text"] = new_val
        elif field == ActivityField.START:
            if isinstance(new_val, Mapping):
                parsed_start = _parse_iso_dt(new_val.get("start_at"))
                if parsed_start is not None:
                    kwargs["start_at"] = parsed_start
                    if "start_has_time" in new_val and new_val.get("start_has_time") is not None:
                        kwargs["start_has_time"] = bool(new_val.get("start_has_time"))
            else:
                parsed_start = _parse_iso_dt(new_val)
                if parsed_start is not None:
                    kwargs["start_at"] = parsed_start
        elif field == ActivityField.END:
            parsed_end = _parse_iso_dt(new_val)
            if parsed_end is not None:
                kwargs["end_at"] = parsed_end
        elif field == ActivityField.SESSIONS:
            if isinstance(new_val, list) and new_val:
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
                if sessions:
                    kwargs["sessions"] = sessions
        elif field == ActivityField.ATTENDANCE:
            if new_val is not None:
                kwargs["attendance_requirement"] = AttendanceRequirement(str(new_val))
        elif field == ActivityField.REGISTRATION_DEADLINE:
            parsed_deadline = _parse_iso_dt(new_val)
            if parsed_deadline is not None:
                kwargs["registration_deadline"] = parsed_deadline
        elif field == ActivityField.REGISTRATION_URL:
            if new_val is not None:
                kwargs["registration_url"] = str(new_val)
        elif field == ActivityField.ELIGIBILITY:
            if isinstance(new_val, Mapping):
                kwargs["eligibility"] = EligibilityConstraints.model_validate(new_val)
        elif field == ActivityField.ROLES:
            if isinstance(new_val, list):
                kwargs["roles_offered"] = [ParticipantRole(str(r)) for r in new_val]
        elif field == ActivityField.EVIDENCE:
            if new_val is not None:
                kwargs["required_evidence"] = str(new_val)
        elif field == ActivityField.TAGS:
            if isinstance(new_val, list):
                kwargs["tags"] = [ActivityTag(str(t)) for t in new_val]
        elif field == ActivityField.EXPLICIT_DRL and isinstance(new_val, list):
            kwargs["explicit_drl"] = [
                ExplicitDRLClaim.model_validate(c) for c in new_val if isinstance(c, Mapping)
            ]

    if user_override_edit is not None:
        for attr in user_override_edit.model_fields_set:
            if allowed_fields is not None and attr not in _POSTPONEMENT_SCHEDULE_EDIT_ATTRS:
                continue
            val = getattr(user_override_edit, attr)
            if allowed_fields is not None and val is None:
                continue
            kwargs[attr] = val

    return ActivityEdit(**kwargs)


def build_postponement_schedule_edit(
    conflicts: Sequence[FieldConflict],
    field_choices: Mapping[ActivityField, Literal["existing", "new"]],
    *,
    user_override_edit: ActivityEdit | None = None,
) -> ActivityEdit:
    """[pure] Build a schedule-only `ActivityEdit` for a confirmed postponement notice (B04/B05).

    Applies only confirmed schedule/location updates (`start`, `end`, `sessions`,
    `registration_deadline`, `location`) with non-null values; if the postponement notice has
    no new schedule yet, returns an empty `ActivityEdit` so the existing schedule is preserved.
    """
    return build_conflict_resolution_edit(
        conflicts,
        field_choices,
        user_override_edit=user_override_edit,
        allowed_fields=_POSTPONEMENT_SCHEDULE_FIELDS,
    )


_NO_DRL_TEXTS = frozenset(
    {"không", "không có", "khong", "khong co", "không cộng", "không cộng điểm"}
)
_ALL_STUDENTS_TEXTS = frozenset(
    {"tất cả sinh viên", "mọi sinh viên", "toàn bộ sinh viên", "tất cả", "tat ca sinh vien"}
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def explicit_drl_from_text(text: str) -> list[ExplicitDRLClaim]:
    """[pure] The ĐRL a person says the announcement states, as one explicit claim (bug #43).

    Deterministic, no LLM (AGENTS.md §4.1): the numbers in the text give `points_min`/`points_max`
    (one number: both; two or more: the smallest and largest of the first two); no number leaves
    them None. "không"/"không có" clears the claims. The text is kept as `points_text`/`excerpt`.
    The estimate itself still comes only from the regulation (M5); this is what the post says.

    >>> [c.points_min for c in explicit_drl_from_text("Cộng 5 điểm rèn luyện")]
    [5.0]
    >>> c = explicit_drl_from_text("từ 3 đến 5,5 điểm")[0]; (c.points_min, c.points_max)
    (3.0, 5.5)
    >>> explicit_drl_from_text("Không có"), explicit_drl_from_text("có cộng điểm")[0].points_max
    ([], None)
    """
    cleaned = " ".join(text.split())
    if cleaned.casefold() in _NO_DRL_TEXTS:
        return []
    numbers = [float(n.replace(",", ".")) for n in _NUMBER.findall(cleaned)[:2]]
    low = min(numbers) if numbers else None
    high = max(numbers) if numbers else None
    return [
        ExplicitDRLClaim(
            category_text=None,
            points_text=cleaned,
            points_min=low,
            points_max=high,
            applies_to_role=None,
            combination_hint=None,
            excerpt=cleaned,
        )
    ]


def eligibility_from_text(text: str) -> EligibilityConstraints:
    """[pure] Who may join, from a person's correction (bug #43); free text goes to `other_conditions`.

    Only "tất cả sinh viên" (and close forms) is read as open to all; any other text is kept as a
    condition, without guessing faculty codes or cohorts (they stay empty = not stated).

    >>> eligibility_from_text("Tất cả sinh viên").open_to_all_students
    True
    >>> eligibility_from_text("Chỉ sinh viên năm 1 khoa CNTT").other_conditions
    'Chỉ sinh viên năm 1 khoa CNTT'
    """
    cleaned = " ".join(text.split())
    if cleaned.casefold() in _ALL_STUDENTS_TEXTS:
        return EligibilityConstraints(open_to_all_students=True)
    return EligibilityConstraints(other_conditions=cleaned)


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
        dt, has_time = ingestion_service.parse_form_datetime(cleaned, ActivityField.START)
        return ActivityEdit(start_at=dt, start_has_time=has_time)
    if field == ActivityField.REGISTRATION_DEADLINE:
        dt, _ = ingestion_service.parse_form_datetime(cleaned, ActivityField.REGISTRATION_DEADLINE)
        return ActivityEdit(registration_deadline=dt)
    # Bug #43: both fields are reportable (data/vocab/report_fields.yaml) but are structured.
    if field == ActivityField.EXPLICIT_DRL:
        return ActivityEdit(explicit_drl=explicit_drl_from_text(cleaned))
    if field == ActivityField.ELIGIBILITY:
        return ActivityEdit(eligibility=eligibility_from_text(cleaned))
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
    for key, field in (
        ("start_at", ActivityField.START),
        ("end_at", ActivityField.END),
        ("registration_deadline", ActivityField.REGISTRATION_DEADLINE),
    ):
        if key not in form and f"{key}_time" not in form:
            continue
        value = ingestion_service.schedule_input(form, key, field)
        parsed, has_time = ingestion_service.parse_form_datetime(value, field)
        if existing is not None:
            current = getattr(existing, key)
            if current is None and parsed is None:
                continue
            if current is not None and parsed is not None:
                if field == ActivityField.START and not (has_time or existing.start_has_time):
                    if to_local(current).date() == to_local(parsed).date():
                        continue
                elif field != ActivityField.START or has_time == existing.start_has_time:
                    # The shared input filter renders minute precision.
                    if len(value) == 16:
                        current = current.replace(second=0, microsecond=0)
                    if parsed == current:
                        continue
        elif parsed is None:
            continue
        kwargs[key] = parsed
        if field == ActivityField.START:
            kwargs["start_has_time"] = has_time
    if "registration_url" in form:
        val = str(form.get("registration_url") or "").strip()
        kwargs["registration_url"] = val or None
    if "required_evidence" in form:
        val = str(form.get("required_evidence") or "").strip()
        kwargs["required_evidence"] = val or None

    return ActivityEdit(**kwargs)
