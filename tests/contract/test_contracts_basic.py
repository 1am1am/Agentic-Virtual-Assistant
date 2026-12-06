"""Contracts 1.3.1 (T1.2 + notice change): imports, enum values, frozen/forbid policy, field maps, JSON round trips.

Enum values come from docs/03 §2 and IO rules §12.1 (a snapshot: change it only together with
the docs). The tests need no database, network or secrets.
"""

import importlib
import inspect
import json
import pkgutil
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from pydantic import BaseModel, ValidationError

import app.contracts as contracts
from app.contracts import activity as act
from app.contracts import calendar as cal
from app.contracts import (
    common,
    drl,
    enums,
    events,
    extraction,
    ingestion,
    notifications,
    profile,
    recommendation,
    tracker,
    verification,
)
from app.contracts.enums import ActivityField

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 16, 1, 0, tzinfo=UTC)

# The only DTOs docs/03 marks "not frozen" (they keep extra="forbid").
NOT_FROZEN = {"ActivityEdit", "ConfirmationAnswer", "ProfileUpdate", "TransitionRequest"}

EXPECTED_ENUMS: dict[str, dict[str, str]] = {
    "InputType": {"TEXT": "text", "URL": "url", "POSTER": "poster"},
    "FetchStatus": {
        "NOT_APPLICABLE": "not_applicable",
        "OK": "ok",
        "FAILED": "failed",
        "UNSUPPORTED": "unsupported",
        "BLOCKED": "blocked",
    },
    "RawStatus": {
        "RECEIVED": "received",
        "PROCESSING": "processing",
        "DONE": "done",
        "FAILED": "failed",
    },
    "ActivityFormat": {"OFFLINE": "offline", "ONLINE": "online", "HYBRID": "hybrid"},
    "ActivityStatus": {
        "DRAFT": "draft",
        "PENDING_CONFIRMATION": "pending_confirmation",
        "PENDING_REVIEW": "pending_review",
        "PUBLISHED": "published",
        "REJECTED": "rejected",
        "CANCELLED": "cancelled",
    },
    "RejectReason": {
        "NOT_ACTIVITY": "not_activity",
        "EXPIRED": "expired",
        "MERGED": "merged",
        "ADMIN_REJECTED": "admin_rejected",
    },
    "AttendanceRequirement": {
        "ALL_SESSIONS": "all_sessions",
        "ANY_ONE_SESSION": "any_one_session",
        "SPECIFIC_SESSIONS": "specific_sessions",
        "UNKNOWN": "unknown",
    },
    "ParticipantRole": {
        "PARTICIPANT": "participant",
        "VOLUNTEER": "volunteer",
        "ORGANIZER": "organizer",
        "COMPETITOR": "competitor",
        "OTHER": "other",
    },
    "ConfidenceLevel": {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"},
    "ValueSource": {"AI": "ai", "USER": "user"},
    "ActivityField": {
        "TITLE": "title",
        "SUMMARY": "summary",
        "ORGANIZER": "organizer",
        "FORMAT": "format",
        "LOCATION": "location",
        "START": "start",
        "END": "end",
        "SESSIONS": "sessions",
        "ATTENDANCE": "attendance_requirement",
        "REGISTRATION_DEADLINE": "registration_deadline",
        "REGISTRATION_URL": "registration_url",
        "ELIGIBILITY": "eligibility",
        "ROLES": "roles_offered",
        "EVIDENCE": "required_evidence",
        "TAGS": "tags",
        "EXPLICIT_DRL": "explicit_drl",
        "STATUS": "status",
    },
    "DRLBasis": {"EXPLICIT": "explicit", "ESTIMATED": "estimated", "UNKNOWN": "unknown"},
    "OverallBasis": {
        "EXPLICIT": "explicit",
        "ESTIMATED": "estimated",
        "MIXED": "mixed",
        "UNKNOWN": "unknown",
    },
    "OrganizerLevel": {
        "UNIVERSITY": "university",
        "FACULTY": "faculty",
        "CLASS": "class",
        "EXTERNAL": "external",
        "UNKNOWN": "unknown",
    },
    "ScoreSource": {
        "SELF_REPORTED": "self_reported",
        "SYSTEM_ESTIMATED": "system_estimated",
        "OFFICIAL": "official",
    },
    "ParticipationStatus": {
        "INTERESTED": "interested",
        "PLANNED": "planned",
        "REGISTERED": "registered",
        "ATTENDED": "attended",
        "CONFIRMED": "confirmed",
        "NOT_AWARDED": "not_awarded",
        "WITHDRAWN": "withdrawn",
        "MISSED": "missed",
    },
    "ConflictStatus": {
        "NO_CONFLICT": "no_conflict",
        "PARTIAL": "partial",
        "CONFLICT": "conflict",
        "UNKNOWN": "unknown",
    },
    "EligibilityStatus": {"ELIGIBLE": "eligible", "INELIGIBLE": "ineligible", "UNKNOWN": "unknown"},
    "DuplicateDecision": {"SAME": "same", "POSSIBLE": "possible", "DIFFERENT": "different"},
    "VerificationTaskType": {
        "UNCERTAIN_FIELDS": "uncertain_fields",
        "POSSIBLE_DUPLICATE": "possible_duplicate",
        "CONFLICTING_UPDATE": "conflicting_update",
        "REPORT_RESOLUTION": "report_resolution",
    },
    "TaskStatus": {"OPEN": "open", "ANSWERED": "answered", "EXPIRED": "expired"},
    "FeedbackKind": {"WRONG": "wrong", "CORRECT": "correct"},
    "RevisionReason": {
        "MERGE": "merge",
        "REFETCH": "refetch",
        "USER_CONFIRMATION": "user_confirmation",
        "CONFLICT_RESOLUTION": "conflict_resolution",
        "REPORT_CORRECTION": "report_correction",
        "SUBMITTER_EDIT": "submitter_edit",
        "CANCELLATION": "cancellation",
        "ADMIN_MODERATION": "admin_moderation",
    },
    "NotificationType": {
        "REMINDER_DEADLINE": "reminder_deadline",
        "REMINDER_START": "reminder_start",
        "ACTIVITY_CHANGED": "activity_changed",
        "TIME_UNKNOWN": "time_unknown",
        "VERIFICATION_NEEDED": "verification_needed",
        "REPORT_RECEIVED": "report_received",
        "MODERATION_DECISION": "moderation_decision",
    },
    "PipelineOutcomeKind": {
        "CREATED_PUBLISHED": "created_published",
        "PENDING_REVIEW": "pending_review",
        "NEEDS_CONFIRMATION": "needs_confirmation",
        "MERGED": "merged",
        "MERGED_NEEDS_CONFIRMATION": "merged_needs_confirmation",
        "NOT_ACTIVITY": "not_activity",
        "REUSED_PREVIOUS": "reused_previous",
        "FAILED": "failed",
        "NOTICE_TARGET_NOT_FOUND": "notice_target_not_found",
    },
    "CalendarStatus": {"ACTIVE": "active", "EXPIRED": "expired", "REVOKED": "revoked"},
    "ActivityTag": {
        "VOLUNTEER": "volunteer",
        "COMMUNITY_SERVICE": "community_service",
        "ACADEMIC_SEMINAR": "academic_seminar",
        "WORKSHOP_SKILLS": "workshop_skills",
        "COMPETITION_ACADEMIC": "competition_academic",
        "COMPETITION_SPORTS": "competition_sports",
        "SPORTS": "sports",
        "ARTS_CULTURE": "arts_culture",
        "POLITICAL_EDUCATION": "political_education",
        "YOUTH_UNION": "youth_union",
        "CAREER": "career",
        "BLOOD_DONATION": "blood_donation",
        "ENVIRONMENT": "environment",
        "SURVEY_OR_ONLINE_TEST": "survey_or_online_test",
        "CLUB_ACTIVITY": "club_activity",
        "OTHER": "other",
    },
    "ExtractionStatus": {
        "OK": "ok",
        "NOT_ACTIVITY": "not_activity",
        "INVALID": "invalid",
        "FAILED": "failed",
    },
    "LLMPurpose": {
        "EXTRACTION": "extraction",
        "DRL_TAGGER": "drl_tagger",
        "EMBEDDING": "embedding",
        "REGULATION_DRAFT": "regulation_draft",
        "POSTER": "poster",
        "TIMETABLE": "timetable",
        "CHANGE_SUMMARY": "change_summary",
    },
    "LLMCallStatus": {
        "OK": "ok",
        "INVALID_OUTPUT": "invalid_output",
        "ERROR": "error",
        "TIMEOUT": "timeout",
        "RATE_LIMITED": "rate_limited",
    },
    "FeedbackStatus": {"OPEN": "open", "APPLIED": "applied", "KEPT": "kept"},
    "RegulationStatus": {"DRAFT": "draft", "ACTIVE": "active", "ARCHIVED": "archived"},
    "TermScope": {"SEMESTER": "semester", "SCHOOL_YEAR": "school_year"},
    "BusySlotKind": {"WEEKLY": "weekly", "ONE_OFF": "one_off"},
    "BusySlotSource": {"MANUAL": "manual", "TIMETABLE_IMPORT": "timetable_import"},
    "EvidenceKind": {"NOTE": "note", "LINK": "link", "FILE": "file"},
    "IntervalKind": {"CLASS": "class", "BUSY": "busy", "GOOGLE": "google", "ACTIVITY": "activity"},
    "ScoreStage": {"PLANNED": "planned", "ATTENDED": "attended"},
    "UncertaintyCode": {
        "MISSING": "missing",
        "YEAR_INFERRED": "year_inferred",
        "DATE_UNPARSEABLE": "date_unparseable",
        "END_BEFORE_START": "end_before_start",
        "EXCERPT_NOT_FOUND": "excerpt_not_found",
        "CONTRADICTORY_VALUES": "contradictory_values",
        "POINTS_OVER_CATEGORY_MAX": "points_over_category_max",
        "CATEGORY_UNMAPPED": "category_unmapped",
        "CAMPUS_UNMAPPED": "campus_unmapped",
    },
    "WarningCode": {
        "TITLE_MISSING": "title_missing",
        "TOO_MANY_ACTIVITIES": "too_many_activities",
        "TEXT_TRUNCATED": "text_truncated",
        "YEAR_INFERRED": "year_inferred",
        "DATE_UNPARSEABLE": "date_unparseable",
        "CONTRADICTORY_VALUES": "contradictory_values",
        "END_SWAPPED": "end_swapped",
        "END_DROPPED": "end_dropped",
        "SESSION_OUTSIDE_RANGE": "session_outside_range",
        "DEADLINE_AFTER_START": "deadline_after_start",
        "POINTS_INVALID": "points_invalid",
        "POINTS_OVER_CATEGORY_MAX": "points_over_category_max",
        "CATEGORY_UNMAPPED": "category_unmapped",
        "EXCERPT_NOT_FOUND": "excerpt_not_found",
        "TAG_DROPPED": "tag_dropped",
        "CAMPUS_UNMAPPED": "campus_unmapped",
        "FACULTY_UNMAPPED": "faculty_unmapped",
        "URL_INVALID": "url_invalid",
    },
    "NoticeKind": {
        "NONE": "none",
        "CANCELLED": "cancelled",
        "POSTPONED": "postponed",
        "UNCLEAR": "unclear",
    },
    "NoticeAction": {"KEEP": "keep", "CANCEL": "cancel", "POSTPONE": "postpone"},
}


def _uid(n: int) -> UUID:
    return UUID(int=n)


def _contract_modules() -> list[Any]:
    return [
        importlib.import_module(f"app.contracts.{m.name}")
        for m in pkgutil.iter_modules(contracts.__path__)
    ]


def _contract_models() -> list[type[BaseModel]]:
    """Every BaseModel class defined in app/contracts (not re-exported ones)."""
    found: list[type[BaseModel]] = []
    for module in _contract_modules():
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, BaseModel) and cls.__module__ == module.__name__:
                found.append(cls)
    return found


# --- Imports and version -----------------------------------------------------------------------


def test_version_is_1_3_2() -> None:
    assert contracts.CONTRACTS_VERSION == "1.3.2"


def test_every_contract_module_imports() -> None:
    names = {m.__name__.rsplit(".", 1)[-1] for m in _contract_modules()}
    assert names == {
        "activity",
        "calendar",
        "common",
        "drl",
        "enums",
        "events",
        "extraction",
        "ingestion",
        "notifications",
        "profile",
        "recommendation",
        "tracker",
        "verification",
    }


# --- Enums -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(EXPECTED_ENUMS))
def test_enum_members_equal_the_docs(name: str) -> None:
    cls = getattr(enums, name)
    assert issubclass(cls, enums.StrEnum)
    assert {m.name: m.value for m in cls} == EXPECTED_ENUMS[name]


def test_no_enum_outside_the_docs() -> None:
    in_code = {
        n for n, c in vars(enums).items() if inspect.isclass(c) and issubclass(c, enums.StrEnum)
    } - {"StrEnum"}
    assert in_code == set(EXPECTED_ENUMS)


def test_activity_field_has_the_17_documented_values() -> None:
    assert len(ActivityField) == 17
    assert ActivityField.ATTENDANCE == "attendance_requirement"  # StrEnum equals its string


# --- Frozen / extra="forbid" -------------------------------------------------------------------


def test_every_contract_model_forbids_extra_fields() -> None:
    offenders = [m.__name__ for m in _contract_models() if m.model_config.get("extra") != "forbid"]
    assert offenders == []


def test_only_the_four_input_dtos_are_not_frozen() -> None:
    not_frozen = {m.__name__ for m in _contract_models() if not m.model_config.get("frozen")}
    assert not_frozen == NOT_FROZEN


def test_frozen_dto_rejects_assignment_and_unknown_fields() -> None:
    suggestion = common.Suggestion(value="9h", users=2)
    with pytest.raises(ValidationError):
        suggestion.users = 3
    with pytest.raises(ValidationError):
        common.Suggestion(value="9h", users=2, extra_field=1)


def test_not_frozen_dto_accepts_assignment_but_forbids_unknown_fields() -> None:
    edit = act.ActivityEdit(title="Cũ")
    edit.title = "Mới"
    assert edit.title == "Mới"
    with pytest.raises(ValidationError):
        act.ActivityEdit(unknown=1)


def test_activity_edit_tracks_fields_set_including_explicit_none() -> None:
    assert act.ActivityEdit().model_fields_set == set()
    assert act.ActivityEdit(title=None, tags=["sports"]).model_fields_set == {"title", "tags"}


# --- Decisions made in T1.2 --------------------------------------------------------------------


def test_activity_card_extras_lives_in_recommendation_not_activity() -> None:
    assert hasattr(recommendation, "ActivityCardExtras")
    assert not hasattr(act, "ActivityCardExtras")


def test_domain_event_occurred_at_is_filled_later_by_publish() -> None:
    event = events.RegulationActivated(regulation_version_id=_uid(1))
    assert event.occurred_at is None
    stamped = event.model_copy(update={"occurred_at": NOW})
    assert stamped.occurred_at == NOW and event.occurred_at is None
    assert issubclass(events.ActivityChanged, events.DomainEvent)


def test_page_is_a_generic_one_based_container() -> None:
    page = common.Page[common.Suggestion](
        items=[{"value": "a", "users": 1}], total=1, page=1, page_size=20
    )
    assert isinstance(page.items[0], common.Suggestion)


# --- Field maps (IO rules §4) ------------------------------------------------------------------


def test_activity_fields_yaml_has_exactly_the_enum_values() -> None:
    path = REPO_ROOT / "data" / "vocab" / "activity_fields.yaml"
    labels = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(labels) == {f.value for f in ActivityField}
    assert len(labels) == 17
    assert all(isinstance(v, str) and v.strip() for v in labels.values())


@pytest.mark.parametrize("mapping", [act.FIELD_COLUMNS, act.LLM_FIELD_KEYS], ids=["columns", "llm"])
def test_field_mappings_cover_every_activity_field(mapping: Any) -> None:
    assert set(mapping) == set(ActivityField)
    assert all(isinstance(k, ActivityField) for k in mapping)
    assert all(
        isinstance(v, tuple) and v and all(isinstance(c, str) for c in v) for v in mapping.values()
    )


@pytest.mark.parametrize(
    "fields", [act.SIGNIFICANT_FIELDS, act.DRL_RELEVANT_FIELDS], ids=["significant", "drl"]
)
def test_field_sets_only_hold_activity_fields(fields: frozenset[ActivityField]) -> None:
    assert isinstance(fields, frozenset)
    assert fields <= set(ActivityField)
    assert all(isinstance(f, ActivityField) for f in fields)


def test_field_maps_have_the_documented_content() -> None:
    assert act.FIELD_COLUMNS[ActivityField.LOCATION] == (
        "location_text",
        "campus_code",
        "online_platform",
    )
    assert act.FIELD_COLUMNS[ActivityField.START] == ("start_at", "start_has_time")
    assert act.FIELD_COLUMNS[ActivityField.SESSIONS] == ("activity_sessions",)  # a table
    assert act.LLM_FIELD_KEYS[ActivityField.TAGS] == ("activity_tags",)
    assert act.LLM_FIELD_KEYS[ActivityField.STATUS] == ("is_cancellation_notice", "notice")
    assert {f.value for f in act.SIGNIFICANT_FIELDS} == {
        "start", "end", "sessions", "location", "format", "registration_deadline",
        "registration_url", "status", "explicit_drl",
    }  # fmt: skip
    assert {f.value for f in act.DRL_RELEVANT_FIELDS} == {
        "explicit_drl", "tags", "roles_offered", "organizer", "format", "summary", "title",
    }  # fmt: skip


def test_field_maps_are_read_only() -> None:
    with pytest.raises(TypeError):
        act.FIELD_COLUMNS[ActivityField.TITLE] = ("x",)  # type: ignore[index]
    with pytest.raises(TypeError):
        act.LLM_FIELD_KEYS[ActivityField.TITLE] = ("x",)  # type: ignore[index]


def test_llm_keys_exist_in_the_llm_schema_and_columns_in_the_activity_dto() -> None:
    llm_keys = {k for keys in act.LLM_FIELD_KEYS.values() for k in keys}
    assert llm_keys <= set(extraction.LLMActivity.model_fields)
    columns = {c for cols in act.FIELD_COLUMNS.values() for c in cols} - {"activity_sessions"}
    assert columns <= set(act.ActivityDTO.model_fields)


# --- JSON round trips (one per key DTO) --------------------------------------------------------


def _summary() -> dict[str, Any]:
    return {
        "id": _uid(10), "title": "Hiến máu nhân đạo", "summary": None, "organizer": "Đoàn trường",
        "format": "offline", "campus_code": "NVC", "start_at": NOW, "start_has_time": True,
        "end_at": None, "registration_deadline": None, "tags": ["blood_donation"],
        "status": "published", "overall_basis": "estimated",
    }  # fmt: skip


def _activity_dto() -> act.ActivityDTO:
    return act.ActivityDTO.model_validate(
        {
            **_summary(),
            "location_text": "Sảnh A", "online_platform": None,
            "sessions": [{"id": _uid(11), "label": "Sáng", "start_at": NOW, "start_has_time": True,
                          "end_at": None, "location_text": None, "campus_code": None}],
            "attendance_requirement": "any_one_session", "registration_url": None,
            "eligibility": {"open_to_all_students": True}, "roles_offered": ["participant"],
            "required_evidence": None,
            "explicit_drl": [{"category_text": None, "points_text": "5 điểm", "points_min": 5,
                              "points_max": 5, "applies_to_role": None, "combination_hint": None,
                              "excerpt": "5 điểm rèn luyện"}],
            "confidence_level": "medium", "missing_fields": ["end"],
            "warnings": [{"field": None, "code": "year_inferred", "message_vi": "Năm được suy ra."}],
            "uncertain_fields": [{"field": "start", "code": "year_inferred", "message_vi": "Kiểm tra năm."}],
            "year_inferred": True, "field_evidence": {"title": "Hiến máu nhân đạo"},
            "field_sources": {"title": "ai", "start": "user"}, "created_by": _uid(1),
            "confirmed_by": None, "confirmed_at": None, "canonical_url": None,
            "source_urls": ["https://example.org/a"], "created_at": NOW, "updated_at": NOW,
        }
    )  # fmt: skip


def _normalized_activity() -> extraction.NormalizedActivity:
    return extraction.NormalizedActivity.model_validate(
        {
            "title": "Hiến máu", "summary": None, "organizer": None, "format": None,
            "location_text": None, "campus_code": None, "online_platform": None,
            "start_at": NOW, "start_has_time": False, "end_at": None,
            "sessions": [{"label": None, "start_at": NOW, "start_has_time": False, "end_at": None,
                          "location_text": None, "campus_code": None}],
            "attendance_requirement": "unknown", "registration_url": None,
            "registration_deadline": None, "eligibility": {}, "roles_offered": [],
            "required_evidence": None, "tags": [], "explicit_drl": [], "is_past_event": False,
            "is_cancellation_notice": False, "year_inferred": True, "confidence_level": "low",
            "missing_fields": ["end"], "warnings": [], "uncertain_fields": [],
            "needs_user_confirmation": True, "field_evidence": {"attendance_requirement": "…"},
        }
    )  # fmt: skip


def _llm_output() -> extraction.ExtractionOutputLLM:
    return extraction.ExtractionOutputLLM.model_validate(
        {
            "is_activity": True, "detection_reason": "Có thời gian và địa điểm",
            "activities": [{
                "title": "Hiến máu", "summary": None, "organizer": None, "format": "offline",
                "location_text": None, "campus_hint": None, "online_platform": None,
                "overall_start": "XXXX-12-05T08:00", "overall_end": None,
                "sessions": [{"label": None, "start": None, "end": None, "location_text": None}],
                "attendance_requirement": "unknown", "registration_url": None,
                "registration_deadline": None,
                "eligibility": {"open_to_all_students": None, "faculties": [], "cohorts": [],
                                "other_conditions": None},
                "roles_offered": ["volunteer"], "required_evidence": None,
                "explicit_drl": [{"category_text": None, "points_text": "5 điểm", "points_min": 5,
                                  "points_max": 5, "applies_to_role": "volunteer",
                                  "combination_hint": "or", "excerpt": "5 điểm"}],
                "activity_tags": ["blood_donation"], "is_past_event": False,
                "is_cancellation_notice": False, "ambiguities": [],
                "field_evidence": {"title": None, "overall_start": None, "location_text": None},
            }],
        }
    )  # fmt: skip


def _conflict_result() -> Any:
    return profile.ConflictResult(
        status="partial", feasible_session_ids=[_uid(11)], conflicting_session_ids=[],
        conflicts_with=[{"kind": "class", "label": "CTDL"}, {"kind": "google", "label": None}],
        message_vi="Trùng một buổi.",
    )  # fmt: skip


def _useful_gain() -> drl.UsefulGain:
    return drl.UsefulGain(
        min=0, max=5, by_category={"C1": {"min": 0, "max": 5}}, full_categories=[], uncertain=True
    )


def _regulation() -> drl.RegulationDTO:
    return drl.RegulationDTO.model_validate(
        {
            "id": _uid(20), "code": "TEST", "name": "Quy chế thử", "is_test_fixture": True,
            "term_scope": "semester",
            "categories": [{"code": "C1", "name": "Học tập", "max_points": 25, "position": 1}],
            "rules": [{"id": _uid(21), "code": "R1", "category_code": "C1", "description": "d",
                       "conditions": {"features_any": ["volunteer"], "roles_any": ["volunteer"]},
                       "points_min": 1, "points_max": 3, "per_term_cap": None, "citation": "Điều 1",
                       "source_text": "…", "specificity": 2}],
            "features": ["volunteer"],
        }
    )  # fmt: skip


def _evaluation() -> drl.EvaluationDTO:
    return drl.EvaluationDTO.model_validate(
        {
            "id": _uid(30), "activity_id": _uid(10), "regulation_version_id": _uid(20),
            "regulation_code": "TEST", "is_test_regulation": True,
            "evaluator_version": "rules-1.2.0+drl_tagger/v2", "overall_basis": "estimated",
            "drl_features": ["volunteer"], "organizer_level": "faculty",
            "options": [{"category_code": "C1", "category_name": "Học tập", "basis": "estimated",
                         "points_min": 1, "points_max": 3, "role_condition": None,
                         "combination_group": 0, "confidence": "medium", "rule_code": "R1",
                         "citation": "Điều 1", "explanation": "Theo quy chế.",
                         "evidence_excerpt": None}],
            "created_at": NOW,
        }
    )  # fmt: skip


def _recommendation_list() -> Any:
    return recommendation.RecommendationList.model_validate(
        {
            "items": [{
                "activity": _summary(), "rank_score": 0.7,
                "components": {"drl": 1, "preference": 0.5, "schedule": 1, "location": 1,
                               "urgency": 0.3, "certainty": 0.6},
                "useful_gain": _useful_gain(), "conflict": _conflict_result(),
                "eligibility": {"status": "unknown", "reasons_vi": []},
                "reasons_vi": ["Phù hợp mục tiêu."], "warnings_vi": [],
            }],
            "target_reached": False, "calendar_connected": True, "generated_at": NOW,
        }
    )  # fmt: skip


def _participation() -> tracker.ParticipationDTO:
    return tracker.ParticipationDTO.model_validate(
        {
            "id": _uid(40), "activity": _summary(), "status": "planned", "role": "participant",
            "selected_session_ids": [_uid(11)], "has_evidence": False,
            "status_history": [{"status": "interested", "at": NOW}, {"status": "planned", "at": NOW}],
            "note": None, "allowed_transitions": ["registered", "withdrawn"],
            "conflict": _conflict_result(), "created_at": NOW, "updated_at": NOW,
        }
    )  # fmt: skip


def _verification_task() -> Any:
    return verification.VerificationTaskDTO.model_validate(
        {
            "id": _uid(50), "type": "report_resolution", "user_id": _uid(1),
            "activity_id": _uid(10), "candidate_activity_id": None, "raw_announcement_id": None,
            "payload": {"report_field": "start", "suggestions": [{"value": "9h", "users": 2}]},
            "status": "open", "created_at": NOW, "expires_at": NOW,
        }
    )  # fmt: skip


def _confirmation_view() -> Any:
    return verification.ConfirmationView(
        activity=_activity_dto(), source_text="Thông báo…", source_url=None,
        tasks=[_verification_task()], candidate=None,
    )  # fmt: skip


def _confirmation_answer() -> Any:
    return verification.ConfirmationAnswer(
        duplicate_choice="same", confirmed_fields=["title"], field_choices={"start": "new"}
    )


def _upsert_outcome() -> act.UpsertOutcome:
    conflict = act.FieldConflict(
        field="title", existing={"a": [1, None]}, new="Tên mới", existing_source="ai",
        existing_display_vi="Tên cũ", new_display_vi="Tên mới",
    )  # fmt: skip
    return act.UpsertOutcome(
        decision="possible", activity_id=_uid(10), created=True, status="pending_confirmation",
        candidate_activity_id=_uid(12),
        similarity={"semantic": 0.9, "fuzzy_title": 0.8, "date": 1, "organizer": 0.5,
                    "location": 0.5, "url": 0, "total": 0.8},
        changed_fields=["start"], conflicts=[conflict], cancellation_conflict=False,
        needs_user_confirmation=True,
    )  # fmt: skip


def _revision() -> act.RevisionDTO:
    change = act.FieldChange(field="start", old=None, new="2026-12-05T08:00:00+00:00")
    return act.RevisionDTO(
        id=_uid(60), changes=[change], value_source="user", is_significant=True,
        drl_relevant=False, change_summary=None, reason="merge", created_at=NOW,
    )  # fmt: skip


def _notification() -> notifications.NotificationDTO:
    change = act.FieldChange(field="start", old=None, new="x")
    return notifications.NotificationDTO(
        id=_uid(70), type="activity_changed", activity_id=_uid(10), title_vi="Có thay đổi",
        message_vi="Giờ bắt đầu đã đổi.", due_at=NOW, read=False,
        payload=notifications.NotificationPayload(field="start", changes=[change], revision_id=_uid(60)),
    )  # fmt: skip


def _profile_dto() -> Any:
    return profile.ProfileDTO(
        user_id=_uid(1), faculty_code=None, cohort="K22", preferred_campus_codes=["NVC"],
        preferred_formats=["online"], interest_tags=["volunteer"], current_term_id=None,
        onboarding_completed=False,
    )  # fmt: skip


def _busy_slot() -> Any:
    return profile.BusySlotDTO(
        id=_uid(80), term_id=_uid(81), kind="weekly", weekday=0, start_time=time(7, 30),
        end_time=time(9, 0), start_at=None, end_at=None, label="CTDL", source="manual",
    )  # fmt: skip


def _calendar_connection() -> Any:
    return cal.CalendarConnectionDTO(
        user_id=_uid(1), status="active", calendar_ids=["primary"], last_synced_at=NOW,
        busy_interval_count=3, can_select_calendars=False,
    )  # fmt: skip


def _snapshot() -> drl.ParticipationSnapshot:
    return drl.ParticipationSnapshot(
        participation_id=_uid(40), user_id=_uid(1), term_id=_uid(81), activity_id=_uid(10),
        status="confirmed", role="participant", evaluation_id=None,
        official_points=[{"category_code": "C1", "points": 3}],
    )  # fmt: skip


def _score_entry() -> drl.ScoreEntryDTO:
    return drl.ScoreEntryDTO(
        id=_uid(90), term_id=_uid(81), category_code="C1", source_type="system_estimated",
        points=2, points_max=3, participation_id=None, superseded=False, note=None, stage="planned",
    )  # fmt: skip


def _submission() -> Any:
    return ingestion.SubmissionDTO(
        raw_announcement_id=_uid(100), status="done", fetch_status="not_applicable",
        fetch_error_vi=None,
        outcomes=[ingestion.PipelineOutcome(kind="created_published", activity_id=_uid(10), message_vi="Xong.")],
    )  # fmt: skip


def _raw_announcement() -> Any:
    return ingestion.RawAnnouncementDTO(
        id=_uid(100), input_type="text", submitted_by=None, url=None, raw_text="Thông báo",
        content_hash=None, reference_date=date(2026, 11, 16), fetch_status="not_applicable",
        status="received",
    )  # fmt: skip


def _extraction_result() -> extraction.ExtractionResult:
    return extraction.ExtractionResult(
        raw_announcement_id=_uid(100), extraction_run_id=None, prompt_version="extraction/v3",
        status="ok", is_activity=True, detection_reason=None, activities=[_normalized_activity()],
    )  # fmt: skip


KEY_DTOS: dict[str, Any] = {
    "Page[Suggestion]": lambda: common.Page[common.Suggestion](
        items=[common.Suggestion(value="a", users=1)], total=1, page=1, page_size=20
    ),
    "CurrentUser": lambda: common.CurrentUser(id=_uid(1), email="a@example.org", display_name=None),
    "Interval": lambda: common.Interval(start=NOW, end=NOW, kind="busy", label="Họp"),
    "ExtractionOutputLLM": _llm_output,
    "NormalizedActivity": _normalized_activity,
    "ExtractionResult": _extraction_result,
    "RawAnnouncementDTO": _raw_announcement,
    "SubmissionDTO": _submission,
    "ActivityDTO": _activity_dto,
    "UpsertOutcome": _upsert_outcome,
    "RevisionDTO": _revision,
    "VerificationTaskDTO": _verification_task,
    "ConfirmationView": _confirmation_view,
    "ConfirmationAnswer": _confirmation_answer,
    "RegulationDTO": _regulation,
    "EvaluationDTO": _evaluation,
    "UsefulGain": _useful_gain,
    "ScoreEntryDTO": _score_entry,
    "ParticipationSnapshot": _snapshot,
    "ProfileDTO": _profile_dto,
    "BusySlotDTO": _busy_slot,
    "ConflictResult": _conflict_result,
    "CalendarConnectionDTO": _calendar_connection,
    "RecommendationList": _recommendation_list,
    "ParticipationDTO": _participation,
    "TransitionRequest": lambda: tracker.TransitionRequest(
        to_status="confirmed", official_points=[{"category_code": "C1", "points": 3}]
    ),
    "NotificationDTO": _notification,
    "ActivityChanged": lambda: events.ActivityChanged(
        activity_id=_uid(10), revision_id=_uid(60), changed_fields=["start"],
        changes=[act.FieldChange(field="start", old=None, new="x")], significant=True,
        drl_relevant=False, summary_vi=None, actor_user_id=None, occurred_at=NOW,
    ),
    "UserContextChanged": lambda: events.UserContextChanged(user_id=_uid(1), reason="scores"),
}  # fmt: skip


@pytest.mark.parametrize("name", sorted(KEY_DTOS))
def test_json_round_trip(name: str) -> None:
    obj = KEY_DTOS[name]()
    data = obj.model_dump(mode="json")
    json.dumps(data)  # must be plain JSON: no UUID, datetime or enum objects left
    again = type(obj).model_validate(data)
    assert again == obj
    assert again.model_dump(mode="json") == data


def test_field_change_and_conflict_values_must_be_plain_json() -> None:
    nested = {"a": [1, "x", None, True]}
    assert act.FieldChange(field="tags", old=nested, new=None).old == nested
    with pytest.raises(ValidationError):
        act.FieldChange(field="start", old=NOW, new=None)  # a datetime is not a JsonValue
    with pytest.raises(ValidationError):
        act.FieldConflict(
            field="start",
            existing=NOW,
            new="x",
            existing_source="ai",
            existing_display_vi="a",
            new_display_vi="b",
        )


def test_activity_edit_round_trip_keeps_only_the_fields_that_were_set() -> None:
    edit = act.ActivityEdit(title=None, tags=["sports"], start_at=NOW)
    data = edit.model_dump(mode="json", exclude_unset=True)
    assert set(data) == {"title", "tags", "start_at"}
    again = act.ActivityEdit.model_validate(data)
    assert again == edit
    assert again.model_fields_set == edit.model_fields_set
