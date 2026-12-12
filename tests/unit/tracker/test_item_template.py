"""The tracker card says "Chưa rõ thời gian" when the activity has no date (Plan 7c F3)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from app.core.templating import templates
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
