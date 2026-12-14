"""Private extraction validation, lock identity, SAME planning and creation staging.

Baseline candidate projections/date guard and extraction creation; no sandbox B policy.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import datetime
from typing import Any, NoReturn
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, JsonValue, ValidationError

from app.contracts.activity import (
    FIELD_COLUMNS,
    ActivityDTO,
    ActivityEdit,
    DedupFeatures,
    FieldChange,
    FieldConflict,
    SessionDTO,
)
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    ValueSource,
)
from app.contracts.extraction import EligibilityConstraints, NormalizedActivity, NormalizedSession
from app.modules.catalog.dedup import _date_facts_overlap
from app.modules.catalog.embeddings import validate_storage_vector
from app.modules.catalog.fields import initial_field_sources
from app.modules.catalog.merge import (
    _format_conflict_display,
    _session_content_tuple,
    _to_json_value,
    _validate_content,
    _validate_date_only_start,
    _validate_finite_recursive,
)
from app.modules.catalog.storage import _CatalogModelsBundle

_SAME_SCALAR_FIELDS = frozenset(
    {
        ActivityField.TITLE,
        ActivityField.SUMMARY,
        ActivityField.ORGANIZER,
        ActivityField.FORMAT,
        ActivityField.ATTENDANCE,
        ActivityField.REGISTRATION_DEADLINE,
        ActivityField.REGISTRATION_URL,
        ActivityField.EVIDENCE,
    }
)

_PARTICIPANT_ROLE_LABELS: dict[str, str] = {
    "participant": "Người tham gia",
    "volunteer": "Tình nguyện viên",
    "organizer": "Ban tổ chức",
    "competitor": "Thí sinh",
    "other": "Khác",
}
_CLAIM_COMBINATION_LABELS = {
    "and": "Gợi ý kết hợp: Cộng dồn",
    "or": "Gợi ý kết hợp: Chọn một phương án",
}


def _format_same_display(
    field: ActivityField,
    payload: dict[str, JsonValue],
    field_labels: Mapping[ActivityField, str],
    *,
    for_confirmation: bool = False,
) -> str:
    """Show claim bounds and source wording in the submitter's confirmation choices."""
    if field != ActivityField.EXPLICIT_DRL:
        return _format_conflict_display(field, payload, field_labels)
    claims = payload.get("explicit_drl")
    if not isinstance(claims, list) or not claims:
        return _format_conflict_display(field, payload, field_labels)
    displayed_claims = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        description = _format_conflict_display(field, {"explicit_drl": [claim]}, field_labels)
        role = claim.get("applies_to_role")
        if isinstance(role, str):
            description += f" (Áp dụng: {_PARTICIPANT_ROLE_LABELS.get(role, role)})"
        combination = claim.get("combination_hint")
        if isinstance(combination, str) and combination in _CLAIM_COMBINATION_LABELS:
            description += f" ({_CLAIM_COMBINATION_LABELS[combination]})"
        if for_confirmation:
            minimum, maximum = claim.get("points_min"), claim.get("points_max")
            if minimum is not None:
                description += f" (Tối thiểu {str(minimum).removesuffix('.0')} điểm)"
            if maximum is not None:
                description += f" (Tối đa {str(maximum).removesuffix('.0')} điểm)"
            excerpt = claim.get("excerpt")
            if excerpt:
                description += f" (Trích thông báo “{excerpt}”)"
        displayed_claims.append(description)
    return "; ".join(displayed_claims) or _format_conflict_display(field, payload, field_labels)


_FORMAT_SEPARATOR_RE = re.compile(r"\s*[\u2014\u2013\-:]\s*")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_format_text(value: str | None) -> str | None:
    """Pure formatting normalization (Unicode NFC, casefold, dash/colon separators, spaces).

    Never expands abbreviations or alters words; used strictly to avoid spurious conflicts
    from punctuation/whitespace variants such as ``Chuyên đề 1 — X`` vs ``Chuyên đề 1: X``.
    """
    if value is None:
        return None
    nfc = unicodedata.normalize("NFC", value).strip().casefold()
    if not nfc:
        return ""
    unified = _FORMAT_SEPARATOR_RE.sub(" - ", nfc)
    return _WHITESPACE_RE.sub(" ", unified).strip()


def _normalized_session_key(session: Any) -> tuple[Any, ...]:
    """Build an order-independent, format-normalized comparison key for a session."""
    return (
        _normalize_format_text(session.label),
        session.start_at,
        session.start_has_time,
        session.end_at,
        _normalize_format_text(session.location_text),
        session.campus_code.strip().casefold()
        if isinstance(session.campus_code, str)
        else session.campus_code,
    )


def _sessions_equivalent_after_format_normalization(
    existing_sessions: list[SessionDTO],
    incoming_sessions: list[Any],
) -> bool:
    """True when both non-empty session lists form a unique 1-to-1 bijection after format normalization.

    Preserves exact dates/times/campus_code and requires every session key in ``existing``
    (and ``incoming``) to be unique so ambiguous pairs always fall back to confirmation.
    """
    if not existing_sessions or len(existing_sessions) != len(incoming_sessions):
        return False
    old_keys = [_normalized_session_key(s) for s in existing_sessions]
    new_keys = [_normalized_session_key(s) for s in incoming_sessions]
    # Require distinct keys on both sides so every session maps uniquely 1-to-1.
    if len(set(old_keys)) != len(old_keys) or len(set(new_keys)) != len(new_keys):
        return False
    return set(old_keys) == set(new_keys)


def _plan_scalar_same(
    existing: ActivityDTO,
    incoming: NormalizedActivity,
    *,
    same_url: bool,
    field_labels: Mapping[ActivityField, str],
) -> tuple[ActivityDTO, list[FieldChange], list[FieldConflict], list[FieldChange]]:
    """Plan merges for scalar and representable grouped fields, including sessions.

    Null incoming values keep old values. Collections, unknown enum values and
    strings retain their literal meaning; no abbreviation expansion or AI calls
    are performed. For different-source sessions: empty incoming keeps existing,
    empty existing fills from incoming, unique 1-to-1 format-equivalent lists
    keep existing IDs/order without conflict, and differing non-empty lists emit
    a FieldConflict without mutating existing sessions.
    """
    payload = existing.model_dump(mode="python")
    changes, conflicts, displays = [], [], []
    for field, columns in FIELD_COLUMNS.items():
        if field == ActivityField.STATUS:
            continue
        if field not in existing.field_sources:
            raise ValueError(f"Missing field provenance: {field.value}")
        if field == ActivityField.SESSIONS:
            old_tuples = [_session_content_tuple(s) for s in existing.sessions]
            new_tuples = [_session_content_tuple(s) for s in incoming.sessions]
            if old_tuples == new_tuples:
                continue
            if not same_url:
                if not incoming.sessions:
                    continue
                if existing.sessions:
                    if _sessions_equivalent_after_format_normalization(
                        existing.sessions, incoming.sessions
                    ):
                        continue
                    old_json = _to_json_value(existing.sessions)
                    new_json = _to_json_value(incoming.sessions)
                    conflicts.append(
                        FieldConflict(
                            field=ActivityField.SESSIONS,
                            existing=old_json,
                            new=new_json,
                            existing_source=existing.field_sources[ActivityField.SESSIONS],
                            existing_display_vi=_format_conflict_display(
                                ActivityField.SESSIONS, {"sessions": old_json}, field_labels
                            ),
                            new_display_vi=_format_conflict_display(
                                ActivityField.SESSIONS, {"sessions": new_json}, field_labels
                            ),
                        )
                    )
                    continue
            used_old_indices: set[int] = set()
            projected_sessions: list[SessionDTO] = []
            for inc in incoming.sessions:
                inc_tuple = _session_content_tuple(inc)
                matched_id: UUID | None = None
                for idx, old in enumerate(existing.sessions):
                    if idx not in used_old_indices and _session_content_tuple(old) == inc_tuple:
                        matched_id = old.id
                        used_old_indices.add(idx)
                        break
                session_id = matched_id if matched_id is not None else uuid4()
                projected_sessions.append(
                    SessionDTO(
                        id=session_id,
                        label=inc.label,
                        start_at=inc.start_at,
                        start_has_time=inc.start_has_time,
                        end_at=inc.end_at,
                        location_text=inc.location_text,
                        campus_code=inc.campus_code,
                    )
                )
            old_json = _to_json_value(existing.sessions)
            new_json = _to_json_value(projected_sessions)
            old_display = _format_conflict_display(
                ActivityField.SESSIONS, {"sessions": old_json}, field_labels
            )
            new_display = _format_conflict_display(
                ActivityField.SESSIONS, {"sessions": new_json}, field_labels
            )
            payload["sessions"] = [s.model_dump(mode="python") for s in projected_sessions]
            payload["field_sources"][ActivityField.SESSIONS] = ValueSource.AI
            changes.append(FieldChange(field=ActivityField.SESSIONS, old=old_json, new=new_json))
            displays.append(
                FieldChange(field=ActivityField.SESSIONS, old=old_display, new=new_display)
            )
            continue
        old = {column: getattr(existing, column) for column in columns}
        new = {column: getattr(incoming, column) for column in columns}
        if field == ActivityField.START and incoming.start_at is None:
            continue  # The precision flag belongs to the supplied start value.
        differs = any(value is not None and value != old[column] for column, value in new.items())
        if not differs:
            continue
        if field not in _SAME_SCALAR_FIELDS:
            effective = {
                column: old[column] if value is None else value for column, value in new.items()
            }
            old_json, effective_json = _to_json_value(old), _to_json_value(effective)
            # START's precision is coupled to its date, not an independent
            # non-null value that can prevent filling a genuinely missing date.
            conflicting = (
                old["start_at"] is not None
                if field == ActivityField.START
                else any(
                    value is not None and old[column] is not None and value != old[column]
                    for column, value in new.items()
                )
            )
            if not same_url and conflicting:
                incoming_json = _to_json_value(new)
                conflicts.append(
                    FieldConflict(
                        field=field,
                        existing=old_json if len(columns) > 1 else old_json[columns[0]],
                        new=incoming_json if len(columns) > 1 else incoming_json[columns[0]],
                        existing_source=existing.field_sources[field],
                        existing_display_vi=_format_same_display(
                            field, old_json, field_labels, for_confirmation=True
                        ),
                        new_display_vi=_format_same_display(
                            field, effective_json, field_labels, for_confirmation=True
                        ),
                    )
                )
                continue
            payload.update(deepcopy(effective))
            payload["field_sources"][field] = ValueSource.AI
            changes.append(
                FieldChange(
                    field=field,
                    old=old_json if len(columns) > 1 else old_json[columns[0]],
                    new=effective_json if len(columns) > 1 else effective_json[columns[0]],
                )
            )
            displays.append(
                FieldChange(
                    field=field,
                    old=_format_same_display(field, old_json, field_labels),
                    new=_format_same_display(field, effective_json, field_labels),
                )
            )
            continue
        column = columns[0]
        old_value, new_value = old[column], new[column]
        old_json, new_json = _to_json_value(old_value), _to_json_value(new_value)
        old_display = _format_conflict_display(field, {column: old_json}, field_labels)
        new_display = _format_conflict_display(field, {column: new_json}, field_labels)
        if old_value is None or same_url:
            payload[column] = deepcopy(new_value)
            payload["field_sources"][field] = ValueSource.AI
            changes.append(FieldChange(field=field, old=old_json, new=new_json))
            displays.append(FieldChange(field=field, old=old_display, new=new_display))
        else:
            conflicts.append(
                FieldConflict(
                    field=field,
                    existing=old_json,
                    new=new_json,
                    existing_source=existing.field_sources[field],
                    existing_display_vi=old_display,
                    new_display_vi=new_display,
                )
            )
    projected = ActivityDTO.model_validate(payload)
    _validate_finite_recursive(projected)
    _validate_content(projected)
    _validate_candidate_dates(payload)
    for session_dto in projected.sessions:
        _validate_candidate_dates(session_dto.model_dump(mode="python"))
    return projected, changes, conflicts, displays


def _validate_unavailable_errors(errors: tuple[type[Exception], ...]) -> None:
    """Reject broad, interrupt and programming catch types before any processing."""
    if not isinstance(errors, tuple) or not errors:
        raise TypeError("unavailable_errors must be a nonempty tuple of custom exception types")
    for error in errors:
        if not isinstance(error, type) or not issubclass(error, Exception):
            raise TypeError("unavailable_errors must contain custom Exception subclasses")
        if (
            error is Exception
            or error.__module__ == "builtins"
            or issubclass(
                error,
                (
                    TypeError,
                    ValueError,
                    LookupError,
                    AttributeError,
                    NameError,
                    AssertionError,
                    SyntaxError,
                    MemoryError,
                    RecursionError,
                ),
            )
        ):
            raise ValueError("Broad or programming exception cannot mean gateway unavailable")


def _field_for_attribute(name: str) -> ActivityField | None:
    if name == "sessions":
        return ActivityField.SESSIONS
    return next((field for field, columns in FIELD_COLUMNS.items() if name in columns), None)


def _detached_payload(value: Any) -> Any:
    """Rebuild nested models as data so Pydantic cannot trust corrupted instances."""
    if isinstance(value, BaseModel):
        return {
            name: _detached_payload(value.__dict__[name])
            for name in type(value).model_fields
            if name in value.__dict__
        }
    if isinstance(value, list):
        return [_detached_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: _detached_payload(item) for key, item in value.items()}
    return deepcopy(value)


def _validated_extraction(
    activity: NormalizedActivity,
    error_factory: Callable[[str, dict[str, str]], Exception],
) -> NormalizedActivity:
    """Validate a detached strict DTO, UTC/date-only facts and explicit chronology."""

    def invalid(message: str, field: ActivityField | None = None) -> NoReturn:
        error = error_factory(message, {field.value: message} if field else {})
        if not isinstance(error, Exception):
            raise TypeError("validation_error_factory must return an exception")
        raise error

    if not isinstance(activity, NormalizedActivity):
        raise TypeError("activity must be NormalizedActivity")
    payload = _detached_payload(activity)
    for name, value in payload.items():
        try:
            _validate_finite_recursive(value)
        except ValueError:
            invalid("Giá trị hoặc múi giờ hoạt động chưa hợp lệ.", _field_for_attribute(name))
    try:
        clean = NormalizedActivity.model_validate(payload, strict=True)
    except ValidationError as exc:
        loc = exc.errors()[0]["loc"]
        invalid(
            "Dữ liệu hoạt động chưa hợp lệ.", _field_for_attribute(str(loc[0])) if loc else None
        )
    if not clean.title.strip():
        invalid("Tên hoạt động không được để trống.", ActivityField.TITLE)
    for item in (clean, *clean.sessions):
        field = ActivityField.START if item is clean else ActivityField.SESSIONS
        try:
            if item.start_at is not None and not item.start_has_time:
                _validate_date_only_start(item.start_at)
        except ValueError:
            invalid("Thời gian hoạt động chưa hợp lệ.", field)
        if item.start_at is not None and item.end_at is not None and item.end_at < item.start_at:
            invalid(
                "Thời gian kết thúc không được trước thời gian bắt đầu.",
                ActivityField.END if item is clean else ActivityField.SESSIONS,
            )
    return clean


def _validated_manual(
    edit: ActivityEdit,
    error_factory: Callable[[str, dict[str, str]], Exception],
) -> NormalizedActivity:
    """Detach and validate manual content without extraction or clearing other rows.

    Omitted precision is the schema's False (date-only); explicit None remains
    the P05 validation gate. Nullable scalar values stay None. Nullable collection
    clears become empty and attendance becomes UNKNOWN, as with accepted edits.
    HIGH describes form confidence, independently from USER provenance/DRL basis.
    """

    def invalid(message: str, field: ActivityField | None = None) -> NoReturn:
        error = error_factory(message, {field.value: message} if field else {})
        if not isinstance(error, Exception):
            raise TypeError("validation_error_factory must return an exception")
        raise error

    if not isinstance(edit, ActivityEdit):
        raise TypeError("edit must be ActivityEdit")
    payload = _detached_payload(edit)
    for name, value in payload.items():
        try:
            _validate_finite_recursive(value)
        except ValueError:
            invalid("Giá trị hoặc múi giờ hoạt động chưa hợp lệ.", _field_for_attribute(name))
    try:
        clean = ActivityEdit.model_validate(payload, strict=True)
    except ValidationError as exc:
        loc = exc.errors()[0]["loc"]
        invalid(
            "Dữ liệu hoạt động chưa hợp lệ.", _field_for_attribute(str(loc[0])) if loc else None
        )
    supplied = edit.model_fields_set
    if "title" not in supplied or clean.title is None or not clean.title.strip():
        invalid("Tên hoạt động không được để trống.", ActivityField.TITLE)
    if "start_at" not in supplied or clean.start_at is None:
        invalid("Hãy nhập ngày bắt đầu hoạt động.", ActivityField.START)
    if "start_has_time" in supplied and clean.start_has_time is None:
        invalid("Hãy chọn rõ có giờ hoặc chỉ có ngày.", ActivityField.START)
    if any(session.id is not None for session in clean.sessions or []):
        invalid("Không thể dùng buổi học có sẵn khi tạo hoạt động mới.", ActivityField.SESSIONS)
    defaults = {
        "start_has_time": False,
        "attendance_requirement": AttendanceRequirement.UNKNOWN,
        "eligibility": EligibilityConstraints(),
        "roles_offered": [],
        "tags": [],
        "explicit_drl": [],
    }
    content = {}
    for name in ActivityEdit.model_fields:
        if name == "sessions":
            continue
        value = getattr(clean, name) if name in supplied else None
        content[name] = deepcopy(defaults[name] if value is None and name in defaults else value)
    content["sessions"] = [
        NormalizedSession(**session.model_dump(exclude={"id"}), campus_code=None)
        for session in (clean.sessions or [])
        if "sessions" in supplied
    ]
    normalized = NormalizedActivity(
        **content,
        is_past_event=False,
        is_cancellation_notice=False,
        year_inferred=False,
        confidence_level=ConfidenceLevel.HIGH,
        missing_fields=[],
        warnings=[],
        uncertain_fields=[],
        needs_user_confirmation=False,
        field_evidence={},
    )
    return _validated_extraction(normalized, error_factory)


def _new_manual_row(
    models: _CatalogModelsBundle,
    activity: NormalizedActivity,
    *,
    raw_id: UUID | None,
    submitter_id: UUID,
    pending: bool,
    embedding: list[float] | None,
    timestamp: datetime,
    initial_status: ActivityStatus | None = None,
) -> Any:
    """Prepare a new USER row and fresh children before any Session mutation.

    There is no fetched announcement URL or retrieval in this API. Optional raw
    linkage carries its actual FK with url=None. It never changes AI provenance
    after staging and never creates an initial content revision.
    """
    excluded = {
        "sessions",
        "needs_user_confirmation",
        "is_past_event",
        "is_cancellation_notice",
        "notice",  # contracts 1.3.1: not stored; M6 uses it to find the target activity
    }
    payload = {}
    for name in NormalizedActivity.model_fields.keys() - excluded:
        value = getattr(activity, name)
        payload[name] = value if isinstance(value, datetime) else _to_json_value(value)
    activity_id = uuid4()
    resolved_status = (
        ActivityStatus.PENDING_CONFIRMATION
        if pending
        else (initial_status or ActivityStatus.PUBLISHED)
    )
    row = models.Activity(
        **payload,
        id=activity_id,
        status=resolved_status.value,
        reject_reason=None,
        merged_into_id=None,
        created_by=submitter_id,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=None,
        embedding=deepcopy(embedding),
        last_retrieved_at=None,
        created_at=timestamp,
        updated_at=timestamp,
        field_sources=_to_json_value(initial_field_sources(ValueSource.USER)),
    )
    row.sessions = [
        models.ActivitySession(
            **session.model_dump(mode="python"),
            id=uuid4(),
            activity_id=activity_id,
            position=position,
        )
        for position, session in enumerate(activity.sessions)
    ]
    row.source_links = (
        []
        if raw_id is None
        else [
            models.ActivitySourceLink(
                id=uuid4(),
                activity_id=activity_id,
                raw_announcement_id=raw_id,
                url=None,
                first_seen_at=timestamp,
                last_seen_at=timestamp,
            )
        ]
    )
    return row


def _creation_lock_key(canonical_url: str | None, title: str, start_at: datetime | None) -> int:
    """Stable signed int64; equal URL keys or normalized title/local-day keys serialize.

    This is only same-key serialization, not global or cross-source deduplication.
    """
    if canonical_url is not None:
        identity = ["url", canonical_url]
    else:
        day = (
            start_at.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
            if start_at
            else None
        )
        identity = [
            "title-day",
            " ".join(unicodedata.normalize("NFC", title).casefold().split()),
            day,
        ]
    encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return int.from_bytes(
        hashlib.sha256(b"catalog-upsert-v1\0" + encoded).digest()[:8], byteorder="big", signed=True
    )


def _new_extraction_row(
    models: _CatalogModelsBundle,
    activity: NormalizedActivity,
    *,
    raw_id: UUID,
    submitter_id: UUID | None,
    canonical_url: str | None,
    embedding: list[float] | None,
    timestamp: datetime,
    initial_status: ActivityStatus | None = None,
) -> Any:
    """Prepare owned parent and cascading children, all with explicit identity/time.

    No database operations. Every JSON/list payload is independently owned.
    """
    excluded = {
        "sessions",
        "needs_user_confirmation",
        "is_past_event",
        "is_cancellation_notice",
        "notice",  # contracts 1.3.1: not stored; M6 uses it to find the target activity
    }
    payload = {}
    for name in NormalizedActivity.model_fields.keys() - excluded:
        value = getattr(activity, name)
        payload[name] = value if isinstance(value, datetime) else _to_json_value(value)
    activity_id = uuid4()
    status = (
        ActivityStatus.PENDING_CONFIRMATION
        if activity.needs_user_confirmation
        else (initial_status or ActivityStatus.PUBLISHED)
    )
    row = models.Activity(
        **payload,
        id=activity_id,
        status=status.value,
        reject_reason=None,
        merged_into_id=None,
        created_by=submitter_id,
        confirmed_by=None,
        confirmed_at=None,
        canonical_url=canonical_url,
        embedding=deepcopy(embedding),
        last_retrieved_at=timestamp,
        created_at=timestamp,
        updated_at=timestamp,
        field_sources=_to_json_value(initial_field_sources(ValueSource.AI)),
    )
    row.sessions = [
        models.ActivitySession(
            **session.model_dump(mode="python"),
            id=uuid4(),
            activity_id=activity_id,
            position=position,
        )
        for position, session in enumerate(activity.sessions)
    ]
    row.source_links = [
        models.ActivitySourceLink(
            id=uuid4(),
            activity_id=activity_id,
            raw_announcement_id=raw_id,
            url=canonical_url,
            first_seen_at=timestamp,
            last_seen_at=timestamp,
        )
    ]
    return row


# Only baseline scoring facts, identity and date precision, no M5/source metadata.
_CANDIDATE_COLUMNS = (
    "id",
    "status",
    "created_by",
    "title",
    "summary",
    "organizer",
    "start_at",
    "start_has_time",
    "end_at",
    "location_text",
    "campus_code",
    "online_platform",
    "canonical_url",
    "embedding",
)
_CANDIDATE_SESSION_COLUMNS = (
    "id",
    "activity_id",
    "position",
    "start_at",
    "start_has_time",
    "end_at",
)


class _CandidateChronologyError(ValueError):
    """Stored candidate has end_at earlier than start_at."""


def _validate_candidate_dates(payload: dict[str, Any]) -> None:
    """Validate loaded UTC/start precision/chronology without inference."""
    start, end, timed = payload["start_at"], payload["end_at"], payload["start_has_time"]
    if not isinstance(timed, bool):
        raise ValueError("Malformed candidate start_has_time")
    for value in (start, end):
        if value is not None:
            if not isinstance(value, datetime):
                raise ValueError("Malformed candidate datetime")
            _validate_finite_recursive(value)
    if start is not None and not timed:
        _validate_date_only_start(start)
    if start is not None and end is not None and end < start:
        raise _CandidateChronologyError("Candidate end precedes start")


def _stored_candidate_vector(value: Any) -> list[float] | None:
    """Detach installed list output or a numpy ndarray's explicit float buffer.

    Installed pgvector here returns list[float]. Other driver versions can return
    numpy.ndarray; its buffer is read without importing/installing numpy.
    Arbitrary iterables and objects with a tolist method are not coerced.
    """
    if value is None:
        return None
    if type(value).__module__ == "numpy" and type(value).__name__ == "ndarray":
        buffer = memoryview(value)
        if buffer.ndim != 1 or buffer.format not in ("f", "d"):
            raise ValueError("Candidate ndarray must be a one-dimensional float buffer")
        value = buffer.tolist()
    return validate_storage_vector(value)


def _candidate_features(payload: dict[str, Any], starts: list[datetime]) -> DedupFeatures:
    """Build strict detached baseline facts from a visible owned snapshot."""
    _validate_candidate_dates(payload)
    feature_payload = {
        name: payload[name]
        for name in DedupFeatures.model_fields
        if name not in ("activity_id", "session_starts", "embedding")
    }
    feature_payload.update(
        activity_id=payload["id"],
        session_starts=list(starts),
        embedding=_stored_candidate_vector(payload["embedding"]),
    )
    features = DedupFeatures.model_validate(feature_payload, strict=True)
    if not features.title.strip():
        raise ValueError("Candidate title must be nonblank")
    _validate_finite_recursive(features)
    return features


def _baseline_dates_disjoint(a: DedupFeatures, b: DedupFeatures) -> bool:
    """Known local days >1 apart prohibit SAME, unless explicit overall ranges overlap.

    Session starts take precedence over overall starts. Missing facts cannot prove
    disjointness; adjacent days (date score zero) are not disjoint here.
    No inferred duration or continuous interval between sessions is introduced.
    """
    if (
        a.start_at is not None
        and b.start_at is not None
        and (a.end_at is not None or b.end_at is not None)
        and _date_facts_overlap((a.start_at, a.end_at), (b.start_at, b.end_at))
    ):
        return False
    left = a.session_starts or ([a.start_at] if a.start_at is not None else [])
    right = b.session_starts or ([b.start_at] if b.start_at is not None else [])
    if not left or not right:
        return False
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    return (
        min(
            abs((x.astimezone(zone).date() - y.astimezone(zone).date()).days)
            for x in left
            for y in right
        )
        > 1
    )
