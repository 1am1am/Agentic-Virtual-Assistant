"""The tracker card says "Chưa rõ thời gian" when the activity has no date (Plan 7c F3)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.templating import templates
from app.modules.tracker.evidence import LINK_HINT_VI
from app.web.filters import register_filters
from tests.unit.calendar.conftest import make_activity, vn


def _render(**activity_over) -> str:
    register_filters(templates.env)
    act = make_activity(**activity_over)
    p = SimpleNamespace(
        id=uuid4(),
        status="planned",
        role="participant",
        has_evidence=False,
        activity=act,
        allowed_transitions=[],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    return templates.env.get_template("tracker/item.html").render(
        p=p,
        activity=None,
        status_labels={"planned": "Dự định"},
        role_labels={},
        show_add_to_calendar=False,
        evidence_items=[],
    )


def test_undated_activity_reads_unknown_time() -> None:
    html = _render(start_at=None, start_has_time=False)
    assert "Chưa rõ thời gian" in html
    assert "Chưa rõ giờ" not in html


def test_dated_activity_without_a_time_keeps_the_date_label() -> None:
    html = _render(start_at=vn(2026, 11, 28), start_has_time=False)
    assert "Chưa rõ thời gian" not in html
    assert "28/11/2026" in html


def test_cancelled_activity_hides_duplicate_badge_and_evidence_forms() -> None:
    register_filters(templates.env)
    act = make_activity(status="cancelled", start_at=vn(2026, 11, 28, 9, 0), start_has_time=True)
    p = SimpleNamespace(
        id=uuid4(),
        status="planned",
        role="participant",
        has_evidence=False,
        activity=act,
        allowed_transitions=["withdrawn"],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    html_no_ev = templates.env.get_template("tracker/item.html").render(
        p=p,
        activity=None,
        status_labels={"planned": "Dự định"},
        role_labels={},
        show_add_to_calendar=False,
        evidence_items=[],
        upload_enabled=True,
    )
    assert html_no_ev.count("badge-status-cancelled") == 1
    assert "Bỏ theo dõi" in html_no_ev
    assert "Minh chứng tham gia" not in html_no_ev
    assert "/evidence" not in html_no_ev

    ev = SimpleNamespace(id=uuid4(), kind="note", value="Ảnh điểm danh cũ", size_bytes=None)
    p.status = "attended"
    html_with_ev = templates.env.get_template("tracker/_panel.html").render(
        p=p,
        activity=None,
        status_labels={"planned": "Dự định"},
        role_labels={},
        show_add_to_calendar=False,
        evidence_items=[ev],
        upload_enabled=True,
    )
    assert html_with_ev.count("badge-status-cancelled") == 1
    assert "Minh chứng tham gia" in html_with_ev
    assert "Ảnh điểm danh cũ" in html_with_ev
    assert "/evidence" not in html_with_ev


def test_postponed_missed_and_ended_hide_new_evidence_and_add_to_calendar() -> None:
    from datetime import UTC, datetime

    register_filters(templates.env)
    now_utc = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)

    # Postponed: hides new evidence form & add-to-calendar, marks activity-state="postponed"
    postponed_act = make_activity(
        status="published",
        schedule_postponed=True,
        start_at=vn(2026, 12, 20, 9, 0),
        start_has_time=True,
    )
    p_postponed = SimpleNamespace(
        id=uuid4(),
        status="planned",
        role="participant",
        has_evidence=False,
        activity=postponed_act,
        allowed_transitions=["withdrawn"],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    html_postponed = templates.env.get_template("tracker/item.html").render(
        p=p_postponed,
        activity=None,
        status_labels={"planned": "Dự định"},
        role_labels={},
        show_add_to_calendar=True,
        evidence_items=[],
        now_utc=now_utc,
    )
    assert 'data-activity-state="postponed"' in html_postponed
    assert "Minh chứng tham gia" not in html_postponed
    assert "Thêm lịch thủ công" not in html_postponed

    # Missed: hides evidence
    past_act = make_activity(
        status="published",
        start_at=vn(2026, 12, 10, 9, 0),
        end_at=vn(2026, 12, 10, 11, 0),
        start_has_time=True,
    )
    p_missed = SimpleNamespace(
        id=uuid4(),
        status="missed",
        role="participant",
        has_evidence=False,
        activity=past_act,
        allowed_transitions=["attended"],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    html_missed = templates.env.get_template("tracker/item.html").render(
        p=p_missed,
        activity=None,
        status_labels={"missed": "Vắng mặt", "attended": "Đã tham gia"},
        role_labels={},
        show_add_to_calendar=True,
        evidence_items=[],
        now_utc=now_utc,
    )
    assert "Minh chứng tham gia" not in html_missed
    assert "Thêm lịch thủ công" not in html_missed

    # Ended planned activity: hides add-to-calendar
    p_ended = SimpleNamespace(
        id=uuid4(),
        status="planned",
        role="participant",
        has_evidence=False,
        activity=past_act,
        allowed_transitions=["attended", "missed"],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    html_ended = templates.env.get_template("tracker/_panel.html").render(
        p=p_ended,
        activity=None,
        status_labels={"planned": "Dự định", "attended": "Đã tham gia", "missed": "Vắng mặt"},
        role_labels={},
        show_add_to_calendar=True,
        evidence_items=[],
        is_ended=True,
        now_utc=now_utc,
    )
    assert "Thêm lịch thủ công" not in html_ended
    assert "Minh chứng tham gia" not in html_ended
    row_ended = templates.env.get_template("tracker/item.html").render(
        p=p_ended,
        activity=None,
        status_labels={"planned": "Dự định", "attended": "Đã tham gia", "missed": "Vắng mặt"},
        role_labels={},
        show_add_to_calendar=True,
        evidence_items=[],
        now_utc=now_utc,
    )
    assert 'data-activity-ended="true"' in row_ended


def _render_evidence(template: str, part_status: str, items: bool = True, **activity_over) -> str:
    register_filters(templates.env)
    p = SimpleNamespace(
        id=uuid4(),
        status=part_status,
        role="participant",
        has_evidence=True,
        activity=make_activity(**activity_over),
        allowed_transitions=[],
        selected_session_ids=[],
        conflict=None,
        note=None,
    )
    ev = SimpleNamespace(id=uuid4(), kind="note", value="Ảnh điểm danh cũ", size_bytes=None)
    return templates.env.get_template(template).render(
        p=p,
        activity=None,
        role_labels={},
        show_add_to_calendar=False,
        evidence_items=[ev] if items else [],
        evidence_link_hint=LINK_HINT_VI,
    )


@pytest.mark.parametrize("status", ["interested", "planned", "registered", "missed", "withdrawn"])
def test_evidence_section_hidden_before_attending(status) -> None:
    html = _render_evidence("tracker/_panel.html", status)
    assert "Minh chứng tham gia" not in html
    assert "Ảnh điểm danh cũ" not in html
    assert "/evidence" not in html


def test_attended_shows_form_and_link_hint() -> None:
    html = _render_evidence("tracker/_panel.html", "attended", items=False)
    assert "Minh chứng tham gia" in html
    assert "/evidence?variant=panel" in html
    assert 'id="panel-ev-link-hint-' in html and "https://drive.google.com" in html


@pytest.mark.parametrize(
    "change", [{"status": "cancelled"}, {"status": "published", "schedule_postponed": True}]
)
def test_attended_inactive_activity_is_read_only(change) -> None:
    html = _render_evidence("tracker/_panel.html", "attended", **change)
    assert "Ảnh điểm danh cũ" in html
    assert "nên chưa thêm được minh chứng" in html
    assert "/evidence" not in html


@pytest.mark.parametrize("status", ["confirmed", "not_awarded"])
def test_scored_participation_views_evidence_read_only(status) -> None:
    html = _render_evidence("tracker/_panel.html", status)
    assert "Ảnh điểm danh cũ" in html and "/evidence" not in html
    empty = _render_evidence("tracker/_panel.html", status, items=False)
    assert "Minh chứng tham gia" not in empty


@pytest.mark.parametrize(
    ("status", "shown"),
    [("planned", False), ("attended", True), ("confirmed", True), ("not_awarded", True)],
)
def test_evidence_label_follows_status(status, shown) -> None:
    html = _render_evidence("tracker/item.html", status)
    assert ("<small data-evidence-label>" in html) is shown
    assert ("<small data-evidence-label hidden>" in html) is not shown


def test_link_hint_css_rule_is_kept() -> None:
    css = Path("app/web/static/css/m8.css").read_text(encoding="utf-8")
    assert '.ev-manual:has(select[name="kind"]' in css and ".ev-link-hint" in css


def test_is_participation_ended_respects_missing_end_and_selected_sessions() -> None:
    """BUG 04: ended check handles missing end_at and selected_session_ids cleanly."""
    from datetime import UTC, datetime, timedelta

    from app.modules.tracker.web import _is_participation_ended

    now_utc = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    s_past = SimpleNamespace(
        id=uuid4(),
        start_at=now_utc - timedelta(days=2),
        end_at=now_utc - timedelta(days=2) + timedelta(hours=2),
    )
    s_future = SimpleNamespace(
        id=uuid4(),
        start_at=now_utc + timedelta(days=2),
        end_at=now_utc + timedelta(days=2) + timedelta(hours=2),
    )
    s_open = SimpleNamespace(
        id=uuid4(),
        start_at=now_utc - timedelta(hours=3),
        end_at=None,
    )

    # Single activity with unknown end_at is NOT treated as ended even after start_at
    p_no_end = SimpleNamespace(
        id=uuid4(),
        selected_session_ids=[],
        activity=SimpleNamespace(start_at=now_utc - timedelta(days=1), end_at=None),
    )
    assert _is_participation_ended(p_no_end, None, now_utc) is False

    # Single activity with end_at <= now_utc IS ended
    p_past = SimpleNamespace(
        id=uuid4(),
        selected_session_ids=[],
        activity=SimpleNamespace(
            start_at=now_utc - timedelta(days=2), end_at=now_utc - timedelta(hours=1)
        ),
    )
    assert _is_participation_ended(p_past, None, now_utc) is True

    # Multi-session: selected past session -> ended, even if another session is future
    act_multi = SimpleNamespace(end_at=s_future.end_at, sessions=[s_past, s_future])
    p_sel_past = SimpleNamespace(id=uuid4(), selected_session_ids=[s_past.id], activity=act_multi)
    assert _is_participation_ended(p_sel_past, act_multi, now_utc) is True

    # Multi-session: selected future session -> not ended
    p_sel_future = SimpleNamespace(
        id=uuid4(), selected_session_ids=[s_future.id], activity=act_multi
    )
    assert _is_participation_ended(p_sel_future, act_multi, now_utc) is False

    # Multi-session: selected session without end_at -> not ended
    act_open = SimpleNamespace(end_at=None, sessions=[s_past, s_open])
    p_sel_open = SimpleNamespace(id=uuid4(), selected_session_ids=[s_open.id], activity=act_open)
    assert _is_participation_ended(p_sel_open, act_open, now_utc) is False
