"""merge_plan with user-sourced field protection (pure).

Owner: M6 | Layer: L3 | Status: implementation (M6-008 sandbox)
Private to this module: other modules must not import it.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError

from app.contracts.activity import (
    FIELD_COLUMNS,
    ActivityDTO,
    ActivityEdit,
    FieldConflict,
    SessionDTO,
)
from app.contracts.enums import ActivityField, ValueSource
from app.contracts.extraction import NormalizedActivity, NormalizedSession
from app.modules.catalog.summary import (
    BlankFieldLabelError,
    MissingFieldLabelError,
    format_revision_value,
)

if TYPE_CHECKING:
    from pydantic import JsonValue

__all__ = [
    "_MergePlan",
    "_merge_plan_sandbox",
    "MergeError",
    "MissingFieldProvenanceError",
]

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# The 16 content fields evaluated during merge planning (STATUS is excluded).
CONTENT_FIELDS: tuple[ActivityField, ...] = tuple(
    field for field in FIELD_COLUMNS if field != ActivityField.STATUS
)


class MergeError(ValueError):
    """Base exception for merge planning errors."""


class MissingFieldProvenanceError(MergeError, KeyError):
    """Raised when field provenance is missing in existing.field_sources."""


@dataclass(frozen=True)
class _MergePlan:
    """Private deterministic merge plan result for candidate integration."""

    apply: dict[str, JsonValue]
    conflicts: list[FieldConflict]
    cancellation_conflict: bool
    consumer_gaps: tuple[str, ...]


def _validate_finite_recursive(val: Any) -> None:
    """Validate original values before serialization can hide invalid model content."""
    if isinstance(val, datetime):
        if val.tzinfo is None or val.utcoffset() != timedelta(0):
            raise ValueError(f"Datetime must be timezone-aware UTC: {val}")
    elif isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float value is not permitted: {val}")
    elif isinstance(val, BaseModel):
        for name in type(val).model_fields:
            _validate_finite_recursive(getattr(val, name))
    elif isinstance(val, dict):
        for v in val.values():
            _validate_finite_recursive(v)
    elif isinstance(val, (list, tuple)):
        for item in val:
            _validate_finite_recursive(item)


def _to_json_value(val: Any) -> JsonValue:
    """Recursively convert model values into strict finite JsonValue."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float value is not permitted: {val}")
        return val
    if isinstance(val, str):
        return val
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, datetime):
        if val.tzinfo is None or val.utcoffset() != timedelta(0):
            raise ValueError(f"Datetime must be timezone-aware UTC: {val}")
        return val.isoformat()
    if isinstance(val, BaseModel):
        _validate_finite_recursive(val)
        dumped = val.model_dump(mode="json")
        _validate_finite_recursive(dumped)
        return dumped
    if hasattr(val, "value"):  # Enums
        return val.value
    if isinstance(val, (list, tuple)):
        return [_to_json_value(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _to_json_value(v) for k, v in val.items()}
    raise TypeError(f"Unsupported value type for JSON conversion: {type(val).__name__}")


def _validate_date_only_start(dt: datetime) -> None:
    """Validate IO-33 rule: date-only start must be timezone-aware UTC at local VN midnight."""
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0):
        raise ValueError(f"start_at must be timezone-aware UTC: {dt}")
    dt_vn = dt.astimezone(VN_TZ)
    if dt_vn.hour != 0 or dt_vn.minute != 0 or dt_vn.second != 0 or dt_vn.microsecond != 0:
        raise ValueError(
            f"Invalid date-only start_at: start_has_time=False requires 00:00 Vietnam local time, got {dt_vn.isoformat()}"
        )


def _session_content_tuple(s: SessionDTO | NormalizedSession) -> tuple:
    """Strict common session content projection ignoring session ID."""
    return (
        s.label,
        s.start_at,
        s.start_has_time,
        s.end_at,
        s.location_text,
        s.campus_code,
    )


def _validate_content(activity: ActivityDTO | NormalizedActivity) -> None:
    """Validate only owned content, including values an equal/null branch would keep."""
    for field in CONTENT_FIELDS:
        columns = ("sessions",) if field == ActivityField.SESSIONS else FIELD_COLUMNS[field]
        for column in columns:
            _validate_finite_recursive(getattr(activity, column))
    for item in (activity, *activity.sessions):
        if item.start_at is not None and not item.start_has_time:
            _validate_date_only_start(item.start_at)


def _get_existing_source(existing: ActivityDTO, field: ActivityField) -> ValueSource:
    """Extract provenance for field from existing activity, failing closed if missing."""
    source = existing.field_sources.get(field)
    if source is None:
        raise MissingFieldProvenanceError(
            f"Provenance missing in existing.field_sources for field: {field.value}"
        )
    return source


def _format_vietnam_datetime(value: JsonValue, *, has_time: bool = True) -> str:
    """Use locale-safe ASCII patterns for every date in a revision or comparison."""
    local = datetime.fromisoformat(str(value)).astimezone(VN_TZ)
    return local.strftime("%H:%M %d/%m/%Y" if has_time else "%d/%m/%Y")


def _format_conflict_display(
    field: ActivityField,
    payload: dict[str, JsonValue],
    field_labels: Mapping[ActivityField, str],
) -> str:
    """Format conflict payload into a safe Vietnamese string with no internal column names or UUIDs."""
    if field not in field_labels:
        raise MissingFieldLabelError(f"Missing Vietnamese label for field: {field.value}")
    label = field_labels[field]
    if not label or not label.strip():
        raise BlankFieldLabelError(f"Blank Vietnamese label for field: {field.value}")

    if field == ActivityField.LOCATION:
        parts: list[str] = []
        if "location_text" in payload:
            lt = payload["location_text"]
            parts.append(f"Địa điểm: {lt if lt is not None else 'Chưa có'}")
        if "campus_code" in payload:
            cc = payload["campus_code"]
            parts.append(f"Cơ sở: {cc if cc is not None else 'Chưa có'}")
        if "online_platform" in payload:
            op = payload["online_platform"]
            parts.append(f"Nền tảng trực tuyến: {op if op is not None else 'Chưa có'}")
        return "; ".join(parts) if parts else "Chưa có"

    if field == ActivityField.START:
        start_iso = payload.get("start_at")
        if start_iso is None:
            return "Chưa có"
        has_time = bool(payload.get("start_has_time", False))
        displayed = _format_vietnam_datetime(start_iso, has_time=has_time)
        return displayed if has_time else displayed + " (cả ngày)"

    if field == ActivityField.SESSIONS:
        sessions_list = payload.get("sessions")
        if not isinstance(sessions_list, list) or not sessions_list:
            return "Không có buổi nào"
        session_lines: list[str] = []
        for idx, s in enumerate(sessions_list, 1):
            if not isinstance(s, dict):
                continue
            s_label = s.get("label") or f"Buổi {idx}"
            s_time = "Chưa có thời gian"
            if s.get("start_at"):
                s_time = _format_vietnam_datetime(
                    s["start_at"], has_time=bool(s.get("start_has_time", False))
                )
            loc_items: list[str] = []
            if s.get("location_text"):
                loc_items.append(str(s["location_text"]))
            if s.get("campus_code"):
                loc_items.append(str(s["campus_code"]))
            loc_str = f" ({', '.join(loc_items)})" if loc_items else ""
            session_lines.append(f"{s_label}: {s_time}{loc_str}")
        return "; ".join(session_lines) if session_lines else "Không có buổi nào"

    if field == ActivityField.FORMAT:
        fmt = payload.get("format")
        if fmt is None:
            return "Chưa có"
        fmt_map = {"offline": "Trực tiếp", "online": "Trực tuyến", "hybrid": "Kết hợp"}
        return fmt_map.get(str(fmt), str(fmt))

    if field == ActivityField.ATTENDANCE:
        att = payload.get("attendance_requirement")
        if att is None:
            return "Chưa có"
        att_map = {
            "all_sessions": "Tham gia tất cả các buổi",
            "any_one_session": "Tham gia một buổi bất kỳ",
            "specific_sessions": "Tham gia buổi theo quy định",
            "unknown": "Chưa rõ yêu cầu tham dự",
        }
        return att_map.get(str(att), str(att))

    if field in (ActivityField.END, ActivityField.REGISTRATION_DEADLINE):
        col = "end_at" if field == ActivityField.END else "registration_deadline"
        dt_val = payload.get(col)
        if dt_val is None:
            return "Chưa có"
        return _format_vietnam_datetime(dt_val)

    if field == ActivityField.TAGS:
        tags = payload.get("tags")
        if not isinstance(tags, list) or not tags:
            return "Không có phân loại"
        return ", ".join(str(t) for t in tags)

    if field == ActivityField.ROLES:
        roles = payload.get("roles_offered")
        if not isinstance(roles, list) or not roles:
            return "Không có vai trò"
        return ", ".join(str(r) for r in roles)

    if field == ActivityField.ELIGIBILITY:
        elig = payload.get("eligibility")
        if isinstance(elig, dict):
            parts = []
            if elig.get("open_to_all_students") is True:
                parts.append("Tất cả sinh viên")
            elif elig.get("open_to_all_students") is False:
                parts.append("Giới hạn sinh viên")
            if elig.get("faculty_codes"):
                parts.append("Khoa: " + ", ".join(str(c) for c in elig["faculty_codes"]))
            if elig.get("unmapped_faculties"):
                parts.append(
                    "Khoa chưa đối chiếu: " + ", ".join(str(c) for c in elig["unmapped_faculties"])
                )
            if elig.get("cohorts"):
                parts.append("Khóa: " + ", ".join(str(c) for c in elig["cohorts"]))
            if elig.get("other_conditions"):
                parts.append(str(elig["other_conditions"]))
            return "; ".join(parts) if parts else "Chưa rõ điều kiện tham gia"
        return format_revision_value(elig)

    if field == ActivityField.EXPLICIT_DRL:
        claims = payload.get("explicit_drl")
        if not isinstance(claims, list) or not claims:
            return "Không có điểm ĐRL nêu rõ"
        drl_parts: list[str] = []
        for c in claims:
            if isinstance(c, dict):
                p_text = c.get("points_text") or (
                    f"{c.get('points_max')}đ" if c.get("points_max") is not None else ""
                )
                cat = c.get("category_text") or ""
                desc = f"{cat}: {p_text}".strip(": ")
                if desc:
                    drl_parts.append(desc)
        return "; ".join(drl_parts) if drl_parts else "Điểm ĐRL nêu rõ"

    # Default scalar fields (TITLE, SUMMARY, ORGANIZER, REGISTRATION_URL, EVIDENCE)
    col_name = next(iter(payload.keys())) if payload else ""
    return format_revision_value(payload.get(col_name))


def _merge_plan_sandbox(
    existing: ActivityDTO,
    new: NormalizedActivity,
    same_url: bool,
    *,
    field_labels: Mapping[ActivityField, str],
) -> _MergePlan:
    """Compute pure candidate merge plan with null-safety and session identity boundaries.

    [pure]
    Evaluates 16 content ActivityField groups (STATUS is never a conflict or in apply).
    Preserves existing user-sourced fields when different-source conflicts arise.
    Under same_url, overwrite applies even if existing field was user-sourced.
    """
    if not isinstance(same_url, bool):
        raise TypeError("same_url must be bool")
    _validate_content(existing)
    _validate_content(new)
    apply: dict[str, JsonValue] = {}
    conflicts: list[FieldConflict] = []
    consumer_gaps_set: list[str] = []

    # 1. LOCATION (location_text, campus_code, online_platform)
    loc_cols = FIELD_COLUMNS[ActivityField.LOCATION]
    loc_changed_cols: list[str] = []
    loc_conflicts: list[str] = []
    loc_fills: list[str] = []

    for col in loc_cols:
        old_val = getattr(existing, col)
        new_val = getattr(new, col)
        if new_val is None:
            # new null keep: propose nothing for this column
            continue
        if old_val == new_val:
            # exact equal: no-op
            continue
        # Changed:
        loc_changed_cols.append(col)
        if old_val is None:
            loc_fills.append(col)
        else:
            loc_conflicts.append(col)

    if loc_changed_cols:
        if same_url:
            # Same URL: overwrite only changed columns, keeping existing unchanged columns
            for col in loc_changed_cols:
                apply[col] = _to_json_value(getattr(new, col))
        else:
            # Different source
            if loc_conflicts:
                # Any conflicting cell in LOCATION causes the entire group to conflict!
                # Apply NONE of the group (including deferred fills).
                source = _get_existing_source(existing, ActivityField.LOCATION)
                exist_delta = {c: _to_json_value(getattr(existing, c)) for c in loc_changed_cols}
                new_delta = {c: _to_json_value(getattr(new, c)) for c in loc_changed_cols}
                conflicts.append(
                    FieldConflict(
                        field=ActivityField.LOCATION,
                        existing=exist_delta,
                        new=new_delta,
                        existing_source=source,
                        existing_display_vi=_format_conflict_display(
                            ActivityField.LOCATION, exist_delta, field_labels
                        ),
                        new_display_vi=_format_conflict_display(
                            ActivityField.LOCATION, new_delta, field_labels
                        ),
                    )
                )
            else:
                # Pure fills only: safe to apply
                for col in loc_fills:
                    apply[col] = _to_json_value(getattr(new, col))

    # 2. START (start_at, start_has_time)
    if new.start_at is None:
        # Coupled rule: if new.start_at is None, keep BOTH old cols regardless of new bool
        pass
    else:
        # Validate IO-33 if date-only:
        if not new.start_has_time:
            _validate_date_only_start(new.start_at)
        elif new.start_at.tzinfo is None or new.start_at.utcoffset() != timedelta(0):
            raise ValueError(f"start_at must be timezone-aware UTC: {new.start_at}")

        if existing.start_at is not None and (
            existing.start_at.tzinfo is None or existing.start_at.utcoffset() != timedelta(0)
        ):
            raise ValueError(f"existing.start_at must be timezone-aware UTC: {existing.start_at}")

        start_equal = (new.start_at == existing.start_at) and (
            new.start_has_time == existing.start_has_time
        )
        if not start_equal:
            if existing.start_at is None:
                # Fill both keys
                apply["start_at"] = _to_json_value(new.start_at)
                apply["start_has_time"] = _to_json_value(new.start_has_time)
            elif same_url:
                # Overwrite both keys
                apply["start_at"] = _to_json_value(new.start_at)
                apply["start_has_time"] = _to_json_value(new.start_has_time)
            else:
                # Different source: conflict includes BOTH keys atomically
                source = _get_existing_source(existing, ActivityField.START)
                exist_start = {
                    "start_at": _to_json_value(existing.start_at),
                    "start_has_time": _to_json_value(existing.start_has_time),
                }
                new_start = {
                    "start_at": _to_json_value(new.start_at),
                    "start_has_time": _to_json_value(new.start_has_time),
                }
                conflicts.append(
                    FieldConflict(
                        field=ActivityField.START,
                        existing=exist_start,
                        new=new_start,
                        existing_source=source,
                        existing_display_vi=_format_conflict_display(
                            ActivityField.START, exist_start, field_labels
                        ),
                        new_display_vi=_format_conflict_display(
                            ActivityField.START, new_start, field_labels
                        ),
                    )
                )

    # 3. SESSIONS
    # Pre-validate session timestamps
    for s in new.sessions:
        if s.start_at is not None:
            if not s.start_has_time:
                _validate_date_only_start(s.start_at)
            elif s.start_at.tzinfo is None or s.start_at.utcoffset() != timedelta(0):
                raise ValueError(f"Session start_at must be timezone-aware UTC: {s.start_at}")
        if s.end_at is not None and (
            s.end_at.tzinfo is None or s.end_at.utcoffset() != timedelta(0)
        ):
            raise ValueError(f"Session end_at must be timezone-aware UTC: {s.end_at}")

    sessions_identical = len(existing.sessions) == len(new.sessions) and all(
        _session_content_tuple(e) == _session_content_tuple(n)
        for e, n in zip(existing.sessions, new.sessions, strict=True)
    )

    if not sessions_identical:
        # SESSIONS changed: construct proposed whole list preserving existing id for exact content matches
        used_old_indices: set[int] = set()
        proposed_sessions: list[dict[str, JsonValue]] = []
        has_unmatched_new = False

        for new_s in new.sessions:
            n_tuple = _session_content_tuple(new_s)
            matched_id: UUID | None = None
            for j, old_s in enumerate(existing.sessions):
                if j not in used_old_indices and _session_content_tuple(old_s) == n_tuple:
                    used_old_indices.add(j)
                    matched_id = old_s.id
                    break
            if matched_id is None:
                has_unmatched_new = True

            proposed_sessions.append(
                {
                    "id": str(matched_id) if matched_id is not None else None,
                    "label": new_s.label,
                    "start_at": _to_json_value(new_s.start_at),
                    "start_has_time": new_s.start_has_time,
                    "end_at": _to_json_value(new_s.end_at),
                    "location_text": new_s.location_text,
                    "campus_code": new_s.campus_code,
                }
            )

        # Check consumer gaps against ActivityEdit
        try:
            ActivityEdit.model_validate({"sessions": proposed_sessions})
        except ValidationError:
            consumer_gaps_set.append(
                "SessionEdit lacks campus_code: cannot roundtrip sessions payload through ActivityEdit"
            )

        if has_unmatched_new or len(used_old_indices) != len(existing.sessions):
            consumer_gaps_set.append(
                "Session additions/removals require DB phase identity reconciliation"
            )

        if same_url:
            apply["sessions"] = proposed_sessions
        else:
            source = _get_existing_source(existing, ActivityField.SESSIONS)
            exist_sessions = {
                "sessions": [
                    {
                        "id": str(s.id),
                        "label": s.label,
                        "start_at": _to_json_value(s.start_at),
                        "start_has_time": s.start_has_time,
                        "end_at": _to_json_value(s.end_at),
                        "location_text": s.location_text,
                        "campus_code": s.campus_code,
                    }
                    for s in existing.sessions
                ]
            }
            new_sessions = {"sessions": proposed_sessions}
            conflicts.append(
                FieldConflict(
                    field=ActivityField.SESSIONS,
                    existing=exist_sessions,
                    new=new_sessions,
                    existing_source=source,
                    existing_display_vi=_format_conflict_display(
                        ActivityField.SESSIONS, exist_sessions, field_labels
                    ),
                    new_display_vi=_format_conflict_display(
                        ActivityField.SESSIONS, new_sessions, field_labels
                    ),
                )
            )

    # 4. The other 13 scalar / composite content fields
    other_fields = (
        (field, FIELD_COLUMNS[field][0])
        for field in CONTENT_FIELDS
        if field not in (ActivityField.LOCATION, ActivityField.START, ActivityField.SESSIONS)
    )

    for field, attr in other_fields:
        old_val = getattr(existing, attr)
        new_val = getattr(new, attr)

        if new_val is None:
            # new null keep
            continue

        if old_val == new_val:
            # exact equal noop
            continue

        # Non-null new value differing from old value
        if old_val is None:
            # existing null new value fill
            apply[attr] = _to_json_value(new_val)
        elif same_url:
            # same URL overwrite even if old was user-sourced
            apply[attr] = _to_json_value(new_val)
        else:
            # different source non-null conflict keep
            source = _get_existing_source(existing, field)
            exist_dict = {attr: _to_json_value(old_val)}
            new_dict = {attr: _to_json_value(new_val)}
            conflicts.append(
                FieldConflict(
                    field=field,
                    existing=exist_dict,
                    new=new_dict,
                    existing_source=source,
                    existing_display_vi=_format_conflict_display(field, exist_dict, field_labels),
                    new_display_vi=_format_conflict_display(field, new_dict, field_labels),
                )
            )

    # 5. Cancellation notice evaluation (STATUS is never in apply or conflicts)
    cancellation_conflict = False
    if new.is_cancellation_notice:
        if not same_url:
            cancellation_conflict = True
        consumer_gaps_set.append(
            "Broad baseline notice field merge: caller must use set_cancelled for status updates (B04 narrow policy not applied)"
        )

    consumer_gaps = tuple(dict.fromkeys(consumer_gaps_set))

    return _MergePlan(
        apply=apply,
        conflicts=conflicts,
        cancellation_conflict=cancellation_conflict,
        consumer_gaps=consumer_gaps,
    )
