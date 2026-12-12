"""Unit tests for revision history public read and Vietnamese safe-rendered partial (M6-015).

Tests:
- Exact public list_revisions(db, activity_id: UUID) signature and export invariance.
- Private _select_activity_revisions query builder compilation, bound parameters,
  proper DESC ordering (created_at DESC, id DESC), and table isolation (owned tables only).
- Fail-closed parent visibility: missing, pending_confirmation, draft, and rejected parent
  activities raise configured NotFoundError before any revision SQL is executed.
- Dirty identity map protection: modified parent status or id raises NotFoundError.
- Published and cancelled parent activities succeed without loading sessions, URLs,
  M5 basis view, or embedding.
- Scope guard: foreign revision activity_id raises ValueError.
- Detached DTO output (tested in both directions) and error propagation without commit or flush.
- Template rendering: Vietnamese heading, empty state, vn_datetime and field_label simulation,
  source badges, safe bounded Vietnamese fallback for composite values without leaking UUIDs
  or internal keys, and XSS autoescape without |safe.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import jinja2
import pytest
import yaml
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

import app.modules.catalog.search as catalog_search
import app.modules.catalog.service as catalog_service
from app.contracts.activity import FieldChange, RevisionDTO
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    RevisionReason,
    ValueSource,
)
from tests.unit.catalog import test_read_projection as fixtures

TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "app" / "web" / "templates"
VOCAB_PATH = Path(__file__).resolve().parents[3] / "data" / "vocab" / "activity_fields.yaml"

assert VOCAB_PATH.is_file(), f"Authoritative vocab file not found: {VOCAB_PATH}"
with VOCAB_PATH.open("r", encoding="utf-8") as _f:
    VOCAB_LABELS: dict[str, str] = yaml.safe_load(_f)


class SimulatedNotFound(Exception):
    message_vi = "Không tìm thấy hoạt động"
    code = "NOT_FOUND"


class ScriptedRows:
    def __init__(self, rows: Sequence[Any]) -> None:
        self.rows = list(rows)

    def all(self) -> list[Any]:
        return list(self.rows)

    def one_or_none(self) -> Any:
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None


class ScriptedSession:
    """Record actual compiled statements; return explicit fixtures, not SQL execution."""

    def __init__(
        self,
        steps: Sequence[tuple[str, Sequence[Any]]],
        *,
        fail_at: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[str, Select[Any], str, dict[str, Any]]] = []
        self.fail_at = fail_at
        self.error = error

    def _next(self, method: str, stmt: Any) -> ScriptedRows:
        assert isinstance(stmt, Select), "Read API attempted a non-SELECT statement"
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.calls.append((method, stmt, str(compiled), compiled.params))
        if len(self.calls) == self.fail_at:
            assert self.error is not None
            raise self.error
        expected, rows = self.steps.pop(0)
        assert method == expected
        return ScriptedRows(rows)

    def scalars(self, stmt: Any) -> ScriptedRows:
        return self._next("scalars", stmt)

    def execute(self, stmt: Any) -> ScriptedRows:
        return self._next("execute", stmt)

    def commit(self) -> None:
        raise AssertionError("Read API committed the caller transaction")

    def flush(self) -> None:
        raise AssertionError("Read API explicitly flushed the caller transaction")


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(catalog_service, "_read_runtime", None)
    return fixtures.orm_bundle.__wrapped__()


def bind(models: Any, *, error_factory: Any = SimulatedNotFound) -> Any:
    return catalog_service._bind_catalog_reads(
        models, not_found_error_factory=error_factory, use_drl_filter_view=False
    )


# --- 1. API Signature and Export Invariants ---------------------------------------------------


def test_public_api_signature_and_identity() -> None:
    """list_revisions is exported in catalog_service.__all__ with exact pure signature."""
    assert "list_revisions" in catalog_service.__all__
    sig = inspect.signature(catalog_service.list_revisions)
    assert list(sig.parameters) == ["db", "activity_id"]
    # No viewer_user_id or other auth parameters in public list_revisions signature
    assert "viewer_user_id" not in sig.parameters

    # Query builder in search.py is private and not exported in catalog_service.__all__
    assert hasattr(catalog_search, "_select_activity_revisions")
    assert "_select_activity_revisions" not in catalog_service.__all__
    assert not any(name.startswith("_") for name in catalog_service.__all__)


# --- 2. Query Builder SQL Compilation and Table Isolation -------------------------------------


def test_select_activity_revisions_compilation_and_ordering(models: Any) -> None:
    """_select_activity_revisions builds ordered child query referencing only owned table."""
    activity_id = uuid4()
    stmt = catalog_search._select_activity_revisions(models, activity_id)
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    params = compiled.params

    # Reference only owned activity_revisions table
    assert [t.name for t in stmt.get_final_froms()] == ["activity_revisions"]
    assert "FROM activity_revisions" in sql
    assert "JOIN" not in sql
    assert "users" not in sql
    assert "raw_announcements" not in sql

    # Scoped by activity_id parameter
    assert "WHERE activity_revisions.activity_id = " in sql
    assert activity_id in params.values()

    # Ordered deterministically by newest created_at DESC, then id DESC
    assert "ORDER BY activity_revisions.created_at DESC, activity_revisions.id DESC" in sql


def test_select_activity_revisions_rejects_none(models: Any) -> None:
    """None activity_id is rejected with ValueError."""
    with pytest.raises(ValueError, match="activity_id is required"):
        catalog_search._select_activity_revisions(models, None)  # type: ignore[arg-type]


# --- 3. Runtime Binding Invariants -----------------------------------------------------------


def test_unbound_runtime_fails_closed() -> None:
    """Calling list_revisions before platform runtime binding raises RuntimeError."""
    db = ScriptedSession([])
    with pytest.raises(RuntimeError, match="M1 platform binding"):
        catalog_service.list_revisions(db, uuid4())


# --- 4. Parent Authorization & Fail-Closed Visibility -----------------------------------------


def test_missing_parent_fails_closed_without_revision_sql(models: Any) -> None:
    """Missing activity raises NotFoundError; zero revision queries executed."""
    bind(models)
    activity_id = uuid4()
    db = ScriptedSession([("scalars", [])])

    with pytest.raises(SimulatedNotFound) as exc_info:
        catalog_service.list_revisions(db, activity_id)

    assert exc_info.value.message_vi == "Không tìm thấy hoạt động"
    assert len(db.calls) == 1
    assert "activities" in db.calls[0][2]
    assert "activity_revisions" not in db.calls[0][2]


@pytest.mark.parametrize(
    "status",
    [
        ActivityStatus.PENDING_CONFIRMATION,
        ActivityStatus.DRAFT,
        ActivityStatus.REJECTED,
    ],
)
def test_private_parent_statuses_fail_closed_without_revision_sql(
    models: Any, status: ActivityStatus
) -> None:
    """Pending, draft, and rejected activities raise NotFoundError; revision SQL is never run.

    Documented: list_revisions has no viewer context and fails closed to viewer=None.
    Owner-pending revision history cannot be exposed via this API.
    """
    bind(models)
    activity_id = uuid4()
    # Even if created_by matches some user, viewer is None so it's not visible
    parent_row = fixtures._make_valid_orm_activity(
        models, id=activity_id, status=status.value, created_by=uuid4()
    )
    db = ScriptedSession([("scalars", [parent_row])])

    with pytest.raises(SimulatedNotFound):
        catalog_service.list_revisions(db, activity_id)

    assert len(db.calls) == 1
    assert "activity_revisions" not in db.calls[0][2]


def test_dirty_identity_map_parent_fails_closed(models: Any) -> None:
    """Parent row with mismatched ID or dirty unreadable status fails closed before revision SQL."""
    bind(models)
    activity_id = uuid4()
    # Row in identity map has status changed to draft
    dirty_parent = fixtures._make_valid_orm_activity(models, id=activity_id, status="draft")
    db = ScriptedSession([("scalars", [dirty_parent])])

    with pytest.raises(SimulatedNotFound):
        catalog_service.list_revisions(db, activity_id)

    assert len(db.calls) == 1
    assert "activity_revisions" not in db.calls[0][2]


def test_dirty_identity_map_wrong_id_fails_closed(models: Any) -> None:
    """Parent row with wrong ID in identity map fails closed."""
    bind(models)
    requested_id = uuid4()
    wrong_row = fixtures._make_valid_orm_activity(models, id=uuid4(), status="published")
    db = ScriptedSession([("scalars", [wrong_row])])

    with pytest.raises(SimulatedNotFound):
        catalog_service.list_revisions(db, requested_id)

    assert len(db.calls) == 1
    assert "activity_revisions" not in db.calls[0][2]


# --- 5. Successful Revision Read & Detached Projections ---------------------------------------


@pytest.mark.parametrize("status", [ActivityStatus.PUBLISHED, ActivityStatus.CANCELLED])
def test_published_and_cancelled_parent_allow_revision_query(
    models: Any, status: ActivityStatus
) -> None:
    """Published and cancelled parent activities successfully read revisions without extra queries."""
    bind(models)
    activity_id = uuid4()
    parent_row = fixtures._make_valid_orm_activity(models, id=activity_id, status=status.value)
    rev_orm = fixtures._make_valid_orm_revision(models, activity_id)

    db = ScriptedSession([("scalars", [parent_row]), ("scalars", [rev_orm])])
    results = catalog_service.list_revisions(db, activity_id)

    assert len(results) == 1
    assert isinstance(results[0], RevisionDTO)
    assert results[0].id == rev_orm.id

    # Verify query patterns
    assert len(db.calls) == 2
    # 1. Parent query defers embedding and does not join
    parent_call = db.calls[0]
    assert parent_call[1].get_final_froms()[0].name == "activities"
    assert "activities.embedding" not in parent_call[2]
    # No sessions, source links, or M5 basis view loaded
    assert "activity_sessions" not in parent_call[2]
    assert "activity_source_links" not in parent_call[2]
    assert "activity_drl_filter" not in parent_call[2]

    # 2. Revisions query scoped to activity_id
    rev_call = db.calls[1]
    assert rev_call[1].get_final_froms()[0].name == "activity_revisions"
    assert activity_id in rev_call[3].values()


def test_empty_revision_history_returns_empty_list(models: Any) -> None:
    """Published parent with no revisions returns empty list without per-row queries."""
    bind(models)
    activity_id = uuid4()
    parent_row = fixtures._make_valid_orm_activity(models, id=activity_id, status="published")

    db = ScriptedSession([("scalars", [parent_row]), ("scalars", [])])
    results = catalog_service.list_revisions(db, activity_id)

    assert results == []
    assert len(db.calls) == 2


def test_multiple_revisions_ordering_and_two_way_detachment(models: Any) -> None:
    """Multiple revisions preserve query order, nested FieldChange data, and two-way detached copies."""
    bind(models)
    activity_id = uuid4()
    parent_row = fixtures._make_valid_orm_activity(models, id=activity_id, status="published")

    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    earlier = datetime(2026, 11, 19, 8, 30, 0, tzinfo=UTC)

    rev1 = fixtures._make_valid_orm_revision(
        models,
        activity_id,
        created_at=now,
        change_summary="Cập nhật tiêu đề",
        value_source="user",
        is_significant=True,
        drl_relevant=True,
        reason="submitter_edit",
        changes=[
            {"field": "title", "old": "Tên cũ", "new": "Tên mới"},
            {"field": "summary", "old": "Mô tả cũ", "new": "Mô tả mới"},
        ],
    )
    rev2 = fixtures._make_valid_orm_revision(
        models,
        activity_id,
        created_at=earlier,
        change_summary=None,
        value_source="ai",
        is_significant=False,
        drl_relevant=False,
        reason="refetch",
        changes=[{"field": "organizer", "old": None, "new": "Đoàn trường"}],
    )

    db = ScriptedSession([("scalars", [parent_row]), ("scalars", [rev1, rev2])])
    results = catalog_service.list_revisions(db, activity_id)

    assert len(results) == 2
    # Newest first as returned by ordered query
    assert results[0].id == rev1.id
    assert results[0].change_summary == "Cập nhật tiêu đề"
    assert results[0].value_source == ValueSource.USER
    assert results[0].is_significant is True
    assert results[0].drl_relevant is True
    assert results[0].reason == RevisionReason.SUBMITTER_EDIT
    assert len(results[0].changes) == 2
    assert results[0].changes[0].field == ActivityField.TITLE
    assert results[0].changes[0].old == "Tên cũ"
    assert results[0].changes[0].new == "Tên mới"
    assert results[0].changes[1].field == ActivityField.SUMMARY

    assert results[1].id == rev2.id
    assert results[1].change_summary is None
    assert results[1].value_source == ValueSource.AI
    assert results[1].reason == RevisionReason.REFETCH
    assert len(results[1].changes) == 1
    assert results[1].changes[0].field == ActivityField.ORGANIZER
    assert results[1].changes[0].old is None
    assert results[1].changes[0].new == "Đoàn trường"

    # DTO copies detached: changes in returned object do not alter ORM entity
    assert not hasattr(results[0], "changed_by")
    assert not hasattr(results[0], "source_raw_announcement_id")

    # Two-way detachment verification:
    # 1. Mutate ORM entity after projection -> returned DTO must remain unchanged
    rev1.changes.append({"field": "tags", "old": [], "new": ["moi"]})
    assert len(results[0].changes) == 2

    # 2. Mutate returned DTO changes container -> ORM entity must remain unchanged
    mutated_dto_changes = results[0].changes
    mutated_dto_changes.append(
        FieldChange(field=ActivityField.STATUS, old="draft", new="published")
    )
    assert len(rev1.changes) == 3
    assert not any(c.get("field") == "status" for c in rev1.changes if isinstance(c, dict))


def test_foreign_revision_scope_guard(models: Any) -> None:
    """Revision with foreign activity_id raises ValueError before projection."""
    bind(models)
    activity_id = uuid4()
    foreign_id = uuid4()
    parent_row = fixtures._make_valid_orm_activity(models, id=activity_id, status="published")
    foreign_rev = fixtures._make_valid_orm_revision(models, foreign_id)

    db = ScriptedSession([("scalars", [parent_row]), ("scalars", [foreign_rev])])
    with pytest.raises(ValueError, match="outside the visible activity scope"):
        catalog_service.list_revisions(db, activity_id)


def test_driver_errors_propagate_without_commit(models: Any) -> None:
    """Database driver failures propagate immediately without swallowing or committing."""
    bind(models)
    activity_id = uuid4()
    parent_row = fixtures._make_valid_orm_activity(models, id=activity_id, status="published")
    error = RuntimeError("Simulated DB driver disconnect")

    db = ScriptedSession(
        [("scalars", [parent_row]), ("scalars", [])],
        fail_at=2,
        error=error,
    )
    with pytest.raises(RuntimeError) as exc_info:
        catalog_service.list_revisions(db, activity_id)
    assert exc_info.value is error


# --- 6. Template Rendering Tests -------------------------------------------------------------


class FilterSpy:
    """Simulation double for vn_datetime and field_label Jinja filters."""

    def __init__(self) -> None:
        self.calls_datetime: list[Any] = []
        self.calls_field_label: list[Any] = []

    def vn_datetime(self, value: Any) -> str:
        self.calls_datetime.append(value)
        if isinstance(value, datetime):
            return value.strftime("%d/%m/%Y %H:%M")
        return str(value)

    def field_label(self, value: Any) -> str:
        self.calls_field_label.append(value)
        key = value.value if hasattr(value, "value") else str(value)
        return VOCAB_LABELS.get(key, "Thông tin khác")


def make_jinja_env() -> tuple[jinja2.Environment, FilterSpy]:
    """Create Jinja2 environment loading catalog templates with autoescape and simulated filters."""
    loader = jinja2.FileSystemLoader(TEMPLATES_DIR)
    env = jinja2.Environment(
        loader=loader,
        autoescape=True,
        undefined=jinja2.StrictUndefined,
    )
    spy = FilterSpy()
    env.filters["vn_datetime"] = spy.vn_datetime
    env.filters["field_label"] = spy.field_label
    return env, spy


def test_template_empty_state() -> None:
    """Empty revisions list renders Vietnamese heading and empty state message."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")
    html = tmpl.render(revisions=[])

    assert "Lịch sử chỉnh sửa" in html
    assert "Chưa có chỉnh sửa." in html
    assert '<ol class="revisions-list">' not in html


def test_template_with_summary_and_source_labels() -> None:
    """Renders change_summary, source badges (AI vs User), and significant/DRL badges."""
    env, spy = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    now = datetime(2026, 11, 20, 14, 30, 0, tzinfo=UTC)
    rev_user = RevisionDTO(
        id=uuid4(),
        changes=[FieldChange(field=ActivityField.TITLE, old="Tiêu đề cũ", new="Tiêu đề mới")],
        value_source=ValueSource.USER,
        is_significant=True,
        drl_relevant=True,
        change_summary="Người dùng cập nhật thông tin tiêu đề.",
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=now,
    )
    rev_ai = RevisionDTO(
        id=uuid4(),
        changes=[],
        value_source=ValueSource.AI,
        is_significant=False,
        drl_relevant=False,
        change_summary="AI đồng bộ lại từ bài đăng gốc.",
        reason=RevisionReason.REFETCH,
        created_at=now,
    )

    html = tmpl.render(revisions=[rev_user, rev_ai])

    # Heading and times
    assert "Lịch sử chỉnh sửa" in html
    assert "20/11/2026 14:30" in html
    assert len(spy.calls_datetime) == 2

    # User source label and badges
    assert "Người dùng xác nhận" in html
    assert "field-source-user" in html
    assert "Thay đổi quan trọng" in html
    assert "Ảnh hưởng điểm rèn luyện" in html
    assert "Người dùng cập nhật thông tin tiêu đề." in html

    # AI source label
    assert "AI trích xuất" in html
    assert "field-source-ai" in html
    assert "AI đồng bộ lại từ bài đăng gốc." in html


def test_template_admin_approval_is_not_a_user_confirmation() -> None:
    env, _ = make_jinja_env()
    revision = RevisionDTO(
        id=uuid4(),
        changes=[],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary="Quản trị viên đã duyệt hoạt động.",
        reason=RevisionReason.ADMIN_MODERATION,
        created_at=datetime(2026, 11, 20, 14, 30, tzinfo=UTC),
    )
    html = env.get_template("catalog/revisions.html").render(revisions=[revision])
    assert html.count("Quản trị viên đã duyệt hoạt động.") == 1
    assert "Người dùng xác nhận" not in html
    assert "20/11/2026 14:30" in html


def test_template_fallback_changes_with_and_without_field_labels() -> None:
    """When change_summary is None, safely renders individual changes with caller labels or field_label filter."""
    env, spy = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(field=ActivityField.TITLE, old="Tên cũ", new="Tên mới"),
            FieldChange(field=ActivityField.LOCATION, old=None, new="Hội trường A"),
            FieldChange(field=ActivityField.REGISTRATION_URL, old="", new="https://ex.vn"),
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.USER_CONFIRMATION,
        created_at=now,
    )

    # 1. With caller-injected field_labels
    labels = {
        ActivityField.TITLE: "Tiêu đề tùy chỉnh",
        ActivityField.LOCATION: "Địa điểm tổ chức tùy chỉnh",
        ActivityField.REGISTRATION_URL: "Đường dẫn đăng ký tùy chỉnh",
    }
    html_with_labels = tmpl.render(revisions=[rev], field_labels=labels)
    assert "Tiêu đề tùy chỉnh" in html_with_labels
    assert "Địa điểm tổ chức tùy chỉnh" in html_with_labels
    assert "Đường dẫn đăng ký tùy chỉnh" in html_with_labels
    assert "Chưa có" in html_with_labels  # None formatted as Chưa có
    assert '""' in html_with_labels  # empty string formatted as ""
    assert "Hội trường A" in html_with_labels
    assert "https://ex.vn" in html_with_labels

    # 2. Without field_labels (uses authoritative field_label filter, NEVER English names)
    html_no_labels = tmpl.render(revisions=[rev], field_labels=None)
    assert "Tên hoạt động" in html_no_labels  # from activity_fields.yaml
    assert "Địa điểm" in html_no_labels  # from activity_fields.yaml
    assert "Đường dẫn đăng ký" in html_no_labels  # from activity_fields.yaml
    # Canonical English names must NOT appear as labels
    assert '<strong class="change-field">title</strong>' not in html_no_labels
    assert '<strong class="change-field">location</strong>' not in html_no_labels
    assert '<strong class="change-field">registration_url</strong>' not in html_no_labels


def test_template_composite_sessions_never_leaks_uuid_or_internal_keys() -> None:
    """Composite session change renders bounded Vietnamese label without dumping UUIDs or internal keys."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    sentinel_session_id = uuid4()
    session_composite = [
        {
            "id": str(sentinel_session_id),
            "label": "Buổi khai mạc",
            "start_has_time": True,
            "campus_code": "CS1",
        }
    ]

    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.SESSIONS,
                old=None,
                new=session_composite,
            )
        ],
        value_source=ValueSource.USER,
        is_significant=True,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    )

    html = tmpl.render(revisions=[rev])

    # Public session label is rendered
    assert "Buổi khai mạc" in html
    # Sentinel session UUID must NEVER appear in presentation
    assert str(sentinel_session_id) not in html
    # Internal keys must NEVER appear in presentation
    assert "start_has_time" not in html
    assert "campus_code" not in html
    assert "CS1" not in html
    # Raw dict syntax must not be dumped
    assert "{'id':" not in html
    assert '{"id":' not in html


def test_template_location_and_eligibility_composites() -> None:
    """Composite location and eligibility objects render safely without dumping raw dictionaries."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    loc_composite = {
        "location_text": "Phòng C22",
        "campus_code": "CS1",
        "online_platform": None,
    }
    loc_online = {
        "location_text": "Phòng C22",
        "campus_code": "CS1",
        "online_platform": "Zoom",
    }
    elig_composite = {
        "faculty_codes": ["CNTT"],
        "target_years": [1, 2],
    }

    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(field=ActivityField.LOCATION, old=loc_composite, new=loc_online),
            FieldChange(field=ActivityField.ELIGIBILITY, old={}, new=elig_composite),
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    )

    html = tmpl.render(revisions=[rev])

    # Location renders text and online platform
    assert "Phòng C22" in html
    assert "Trực tuyến: Zoom" in html
    # Internal campus code is not exposed
    assert "campus_code" not in html
    assert "CS1" not in html

    # Empty dict renders as Chưa có
    assert "Chưa có" in html
    # Eligibility renders bounded description, not raw Python dict
    assert "{'faculty_codes':" not in html
    assert "Thông tin chi tiết (2 mục)" in html


def test_template_empty_collections_and_booleans() -> None:
    """Empty lists, empty dicts, booleans, and nulls render with standard Vietnamese representations."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(field=ActivityField.TAGS, old=[], new=["Học thuật", "Tình nguyện"]),
            FieldChange(field=ActivityField.ELIGIBILITY, old={}, new={"faculty": "CNTT"}),
        ],
        value_source=ValueSource.AI,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.REFETCH,
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    )

    html = tmpl.render(revisions=[rev])
    assert "Học thuật, Tình nguyện" in html
    assert "Chưa có" in html


def test_template_xss_autoescape() -> None:
    """Malicious scripts or HTML in summary and change values are properly autoescaped."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    now = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    malicious_summary = "<script>alert('xss_summary')</script>"
    malicious_old = "<img src=x onerror=alert('xss_old')>"
    malicious_new = "<b onmouseover=evil()>bold_evil</b>"

    rev_xss = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.TITLE,
                old=malicious_old,
                new=malicious_new,
            )
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=malicious_summary,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=now,
    )

    html = tmpl.render(revisions=[rev_xss])

    # No unescaped tags allowed
    assert "<script>" not in html
    assert "</script>" not in html
    assert "<img" not in html
    assert "<b onmouseover" not in html

    # Autoescaped representations must be present
    assert "&lt;script&gt;" in html
    assert "&lt;/script&gt;" in html
    assert "xss_summary" in html

    # Also test fallback with summary=None
    rev_fallback_xss = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.TITLE,
                old=malicious_old,
                new=malicious_new,
            )
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=now,
    )
    html_fallback = tmpl.render(revisions=[rev_fallback_xss])
    assert "<img" not in html_fallback
    assert "<b onmouseover" not in html_fallback
    assert "&lt;img src=x onerror=alert(&#39;xss_old&#39;)&gt;" in html_fallback
    assert "&lt;b onmouseover=evil()&gt;bold_evil&lt;/b&gt;" in html_fallback


def test_template_nested_xss_in_composites_is_autoescaped() -> None:
    """Malicious scripts in nested composite session/location values are properly autoescaped."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    rev_composite_xss = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.SESSIONS,
                old=None,
                new=[{"label": "<script>alert('xss_session')</script>"}],
            ),
            FieldChange(
                field=ActivityField.LOCATION,
                old=None,
                new={"location_text": "<iframe src=evil.com></iframe>"},
            ),
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    )

    html = tmpl.render(revisions=[rev_composite_xss])
    assert "<script>" not in html
    assert "<iframe" not in html
    assert "&lt;script&gt;alert(&#39;xss_session&#39;)&lt;/script&gt;" in html
    assert "&lt;iframe src=evil.com&gt;&lt;/iframe&gt;" in html


def test_template_nested_sentinel_actor_keys_never_exposed() -> None:
    """Actual nested payload with sentinel actor IDs and internal keys is never exposed in UI."""
    env, _ = make_jinja_env()
    tmpl = env.get_template("catalog/revisions.html")

    sentinel_actor_id = uuid4()
    sentinel_raw_announcement_id = uuid4()

    nested_with_sentinels = {
        "changed_by": str(sentinel_actor_id),
        "source_raw_announcement_id": str(sentinel_raw_announcement_id),
        "actor_uuid": str(sentinel_actor_id),
        "user_id": str(sentinel_actor_id),
    }

    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.ORGANIZER,
                old=nested_with_sentinels,
                new="Ban Thường vụ Đoàn trường",
            )
        ],
        value_source=ValueSource.USER,
        is_significant=False,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC),
    )

    html = tmpl.render(revisions=[rev])

    # Sentinel UUIDs must NEVER appear anywhere in the rendered HTML
    assert str(sentinel_actor_id) not in html
    assert str(sentinel_raw_announcement_id) not in html

    # Internal / actor field keys must NEVER appear in the rendered HTML
    assert "changed_by" not in html
    assert "source_raw_announcement_id" not in html
    assert "actor_uuid" not in html
    assert "user_id" not in html


@pytest.mark.parametrize(
    "slot", ["label", "location_text", "online_platform", "title", "name", "points", "start_at"]
)
@pytest.mark.parametrize("inside_list", [False, True])
def test_nested_objects_under_text_slots_never_dump_metadata(slot, inside_list):
    """A JsonValue under a known text key is not necessarily text (regression)."""
    env, _ = make_jinja_env()
    sentinel = str(uuid4())
    payload = {slot: {"changed_by": sentinel, "actor_email": "private@example.invalid"}}
    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.SESSIONS, old=None, new=[payload] if inside_list else payload
            )
        ],
        value_source=ValueSource.USER,
        is_significant=True,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, tzinfo=UTC),
    )
    html = env.get_template("catalog/revisions.html").render(revisions=[rev])
    assert sentinel not in html
    assert "changed_by" not in html
    assert "actor_email" not in html
    assert "private@example.invalid" not in html
    assert "Thông tin chi tiết" in html


def test_untyped_date_or_points_do_not_invent_semantics():
    env, _ = make_jinja_env()
    rev = RevisionDTO(
        id=uuid4(),
        changes=[
            FieldChange(
                field=ActivityField.START,
                old={"start_at": "2026-11-20T00:00:00Z"},
                new=[{"points": 9, "name": "Private actor"}],
            )
        ],
        value_source=ValueSource.USER,
        is_significant=True,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, tzinfo=UTC),
    )
    html = env.get_template("catalog/revisions.html").render(revisions=[rev])
    assert "2026-11-20T00:00:00Z" not in html
    assert "+9 điểm" not in html
    assert "Private actor" not in html


def test_nested_and_large_list_presentation_is_bounded():
    env, _ = make_jinja_env()
    value = [[[["buried-sentinel"]]]] + ["public-item"] * 30
    rev = RevisionDTO(
        id=uuid4(),
        changes=[FieldChange(field=ActivityField.SESSIONS, old=None, new=value)],
        value_source=ValueSource.USER,
        is_significant=True,
        drl_relevant=False,
        change_summary=None,
        reason=RevisionReason.SUBMITTER_EDIT,
        created_at=datetime(2026, 11, 20, tzinfo=UTC),
    )
    html = env.get_template("catalog/revisions.html").render(revisions=[rev])
    assert "buried-sentinel" not in html
    assert html.count("public-item") == 19
    assert "11 mục khác" in html
    assert "Danh sách (1 mục)" in html
