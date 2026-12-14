"""Auto-publish rule for articles the app fetched itself (ING-03 option B) and its job gate.

Owner: M9 (tests written by M3) | Layer: test
Pure: `pipeline.auto_publish_refusal_vi` decides from the extraction output; no database, no LLM.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.contracts.enums import ConfidenceLevel, NoticeKind
from app.contracts.extraction import ActivityNotice, NormalizedActivity
from app.modules.ingestion import jobs as ingestion_jobs
from app.modules.ingestion.pipeline import AutoPublishPolicy, auto_publish_refusal_vi

NOW = datetime(2026, 11, 27, 2, 0, tzinfo=UTC)
FUTURE = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
PAST = datetime(2026, 11, 20, 1, 0, tzinfo=UTC)


def activity(**fields: Any) -> NormalizedActivity:
    base: dict[str, Any] = {
        "title": "Hội thảo Kỹ năng phỏng vấn",
        "summary": None,
        "organizer": None,
        "format": "offline",
        "location_text": "Hội trường I",
        "campus_code": None,
        "online_platform": None,
        "start_at": FUTURE,
        "start_has_time": True,
        "end_at": None,
        "sessions": [],
        "attendance_requirement": "unknown",
        "registration_url": None,
        "registration_deadline": None,
        "eligibility": {},
        "roles_offered": [],
        "required_evidence": None,
        "tags": [],
        "explicit_drl": [],
        "is_past_event": False,
        "is_cancellation_notice": False,
        "year_inferred": False,
        "confidence_level": "high",
        "missing_fields": [],
        "warnings": [],
        "uncertain_fields": [],
        "needs_user_confirmation": False,
        "field_evidence": {},
    }
    base.update(fields)
    return NormalizedActivity(**base)


@pytest.mark.parametrize("level", [ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM])
def test_high_and_medium_are_published(level: ConfidenceLevel) -> None:
    """Option B: from medium up, even with uncertain fields (team decision 27/11/2026)."""
    norm = activity(confidence_level=level, needs_user_confirmation=True)
    assert auto_publish_refusal_vi(norm, AutoPublishPolicy(), NOW) is None


def test_low_confidence_routes_to_moderation_by_default_and_refuses_when_disabled() -> None:
    norm = activity(confidence_level=ConfidenceLevel.LOW)
    assert auto_publish_refusal_vi(norm, AutoPublishPolicy(), NOW) is None
    strict = AutoPublishPolicy(route_low_to_moderation=False)
    assert auto_publish_refusal_vi(norm, strict, NOW) == "AI chưa đủ tự tin (mức thấp)."


def test_a_stricter_policy_routes_or_refuses_medium() -> None:
    policy = AutoPublishPolicy(min_confidence=ConfidenceLevel.HIGH, route_low_to_moderation=False)
    norm = activity(confidence_level=ConfidenceLevel.MEDIUM)
    assert auto_publish_refusal_vi(norm, policy, NOW) == "AI chưa đủ tự tin (mức trung bình)."
    assert (
        auto_publish_refusal_vi(norm, AutoPublishPolicy(min_confidence=ConfidenceLevel.HIGH), NOW)
        is None
    )


def test_past_events_are_refused_by_the_llm_flag_or_by_python_dates() -> None:
    by_flag = activity(is_past_event=True)
    by_start = activity(start_at=PAST)
    by_end = activity(start_at=PAST, end_at=datetime(2026, 11, 21, tzinfo=UTC))
    by_deadline = activity(start_at=None, start_has_time=False, registration_deadline=PAST)
    for norm in (by_flag, by_start, by_end, by_deadline):
        assert auto_publish_refusal_vi(norm, AutoPublishPolicy(), NOW) == "Hoạt động đã diễn ra."


def test_an_event_that_started_but_has_not_ended_is_published() -> None:
    norm = activity(start_at=PAST, end_at=FUTURE)
    assert auto_publish_refusal_vi(norm, AutoPublishPolicy(), NOW) is None


def test_cancel_and_postpone_notices_are_never_applied_without_a_person() -> None:
    notice = activity(is_cancellation_notice=True, notice=ActivityNotice(kind=NoticeKind.CANCELLED))
    assert auto_publish_refusal_vi(notice, AutoPublishPolicy(), NOW) == (
        "Thông báo hủy hoặc dời lịch cần người xác nhận."
    )


@pytest.mark.parametrize(
    ("status", "runs"), [("ok", True), ("fake", False), ("replay", False), ("misconfigured", False)]
)
def test_the_job_auto_publishes_only_with_a_real_llm(
    monkeypatch: pytest.MonkeyPatch, status: str, runs: bool
) -> None:
    """Fake or replay answers would fail every new article: the job only lists links then."""
    calls: list[object] = []
    monkeypatch.setattr(ingestion_jobs, "refresh_sources", lambda now: 4)
    monkeypatch.setattr(ingestion_jobs, "llm_status", lambda: status)
    monkeypatch.setattr(
        ingestion_jobs, "auto_publish_new_links", lambda factory: calls.append(factory) or 0
    )
    assert ingestion_jobs.refresh_source_links(NOW) == 4
    assert bool(calls) is runs
