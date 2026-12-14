"""Unit tests for T5.7 score ledger CRUD, targets, and web routes.

Owner: M5 | Status: implemented
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.contracts.common import CurrentUser
from app.contracts.drl import CategoryDTO, RegulationDTO
from app.contracts.enums import ScoreSource, ScoreStage, TermScope
from app.contracts.events import UserContextChanged
from app.core.deps import get_db, require_user
from app.core.errors import NotFoundError, ValidationError
from app.models.drl_eval import ScoreEntry, TermTarget
from app.modules.drl import scores, web


def _make_regulation() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="HCMUS-2026",
        name="Quy định ĐRL",
        is_test_fixture=False,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C1", name="Ý thức học tập", max_points=25.0, position=1),
            CategoryDTO(code="C3", name="Hoạt động CT-XH", max_points=20.0, position=3),
        ],
        rules=[],
        features=[],
        total_max=100.0,
    )


class _FakeSession:
    def __init__(self) -> None:
        self.entries: dict[object, ScoreEntry] = {}
        self.targets: dict[tuple[object, object], TermTarget] = {}
        self.info: dict = {}
        self._next_scalar: object = None
        self._next_scalars: list = []

    def add(self, obj: object) -> None:
        if isinstance(obj, ScoreEntry):
            self.entries[obj.id] = obj
        elif isinstance(obj, TermTarget):
            self.targets[(obj.user_id, obj.term_id)] = obj

    def delete(self, obj: object) -> None:
        if isinstance(obj, ScoreEntry):
            self.entries.pop(obj.id, None)

    def flush(self) -> None:
        pass

    def get_nested_transaction(self) -> None:
        return None


def test_add_update_delete_score_entry_validation_and_events(monkeypatch) -> None:
    reg = _make_regulation()
    uid, other_uid, tid = uuid4(), uuid4(), uuid4()
    published: list[UserContextChanged] = []

    monkeypatch.setattr(scores, "_require_active_regulation", lambda _db: reg)
    monkeypatch.setattr(
        scores.events,
        "publish",
        lambda _db, ev: published.append(ev),  # type: ignore[arg-type]
    )

    db = _FakeSession()

    # Reject SYSTEM_ESTIMATED via add_score_entry
    with pytest.raises(ValidationError):
        scores.add_score_entry(
            db,  # type: ignore[arg-type]
            uid,
            tid,
            "C3",
            5.0,
            ScoreSource.SYSTEM_ESTIMATED,
        )

    # Reject points above category max (20)
    with pytest.raises(ValidationError):
        scores.add_score_entry(
            db,  # type: ignore[arg-type]
            uid,
            tid,
            "C3",
            25.0,
            ScoreSource.SELF_REPORTED,
        )

    # Valid add
    created = scores.add_score_entry(
        db,  # type: ignore[arg-type]
        uid,
        tid,
        "C3",
        5.0,
        ScoreSource.SELF_REPORTED,
        note="Hiến máu",
    )
    assert created.points == 5.0
    assert created.source_type == ScoreSource.SELF_REPORTED
    assert len(published) == 1 and published[0].reason == "scores"

    # Update owned entry
    monkeypatch.setattr(
        db,
        "scalar",
        lambda _stmt: db.entries.get(created.id),
        raising=False,
    )
    updated = scores.update_score_entry(
        db,  # type: ignore[arg-type]
        uid,
        created.id,
        8.0,
        "Đã cập nhật",
    )
    assert updated.points == 8.0
    assert updated.note == "Đã cập nhật"

    # Non-owner gets NotFoundError
    monkeypatch.setattr(db, "scalar", lambda _stmt: None, raising=False)
    with pytest.raises(NotFoundError):
        scores.update_score_entry(
            db,  # type: ignore[arg-type]
            other_uid,
            created.id,
            8.0,
            None,
        )
    with pytest.raises(NotFoundError):
        scores.delete_score_entry(db, other_uid, created.id)  # type: ignore[arg-type]

    # Delete owned entry
    monkeypatch.setattr(
        db,
        "scalar",
        lambda _stmt: db.entries.get(created.id),
        raising=False,
    )
    scores.delete_score_entry(db, uid, created.id)  # type: ignore[arg-type]
    assert created.id not in db.entries
    assert published[-1].reason == "scores"


def test_set_target_validates_bounds_and_publishes_event(monkeypatch) -> None:
    reg = _make_regulation()
    uid, tid = uuid4(), uuid4()
    published: list[UserContextChanged] = []

    monkeypatch.setattr(scores, "_require_active_regulation", lambda _db: reg)
    monkeypatch.setattr(
        scores.events,
        "publish",
        lambda _db, ev: published.append(ev),  # type: ignore[arg-type]
    )

    db = _FakeSession()
    monkeypatch.setattr(db, "scalar", lambda _stmt: None, raising=False)

    with pytest.raises(ValidationError):
        scores.set_target(db, uid, tid, 105.0)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        scores.set_target(db, uid, tid, 85.0, per_category={"C3": 30.0})  # type: ignore[arg-type]

    scores.set_target(db, uid, tid, 85.0, per_category={"C3": 15.0})  # type: ignore[arg-type]
    assert (uid, tid) in db.targets
    assert db.targets[(uid, tid)].target_total == 85.0
    assert published[-1].reason == "target"


def test_score_and_target_routes_render_and_trigger_htmx(monkeypatch) -> None:
    reg = _make_regulation()
    uid, tid, eid = uuid4(), uuid4(), uuid4()
    reported = scores.ScoreEntryDTO(
        id=eid,
        term_id=tid,
        category_code="C3",
        source_type=ScoreSource.SELF_REPORTED,
        points=5.0,
        points_max=None,
        participation_id=None,
        superseded=False,
        note="Hiến máu",
        stage=None,
    )
    planned = reported.model_copy(
        update={
            "id": uuid4(),
            "source_type": ScoreSource.SYSTEM_ESTIMATED,
            "stage": ScoreStage.PLANNED,
            "points": 2.0,
            "points_max": 4.0,
            "note": "Ngày hội thể thao",
        }
    )
    entries = [reported, planned]
    summary = scores.compute_score_summary(
        user_id=uid, term_id=tid, regulation=reg, entries=entries, target_total=85.0
    )

    test_app = FastAPI()
    test_app.include_router(web.router)
    test_app.dependency_overrides[require_user] = lambda: CurrentUser(
        id=uid, email="sv@hcmus.edu.vn", display_name="SV"
    )
    test_app.dependency_overrides[get_db] = lambda: None

    monkeypatch.setattr(web, "_get_active_regulation", lambda _db: reg)
    monkeypatch.setattr(web, "get_score_summary", lambda _db, _u, _t: summary)
    monkeypatch.setattr(web, "list_score_entries", lambda _db, _u, _t: entries)

    client = TestClient(test_app)

    monkeypatch.setattr(web.profile_service, "get_term_by_id", lambda db, term_id: None)
    monkeypatch.setattr(web, "_dashboard_years", lambda request, db, uid: ["2026-2027"])
    dash = client.get(f"/dashboard?term_id={tid}")
    assert dash.status_code == 200
    assert 'action="/dashboard/term"' in dash.text
    for number in (1, 2, 3):
        assert f'value="HK{number}"' in dash.text
        assert f">Học kỳ {number}</option>" in dash.text
    assert 'class="cq-progress-legend"' not in dash.text
    assert 'data-tier-col="current" class="is-tier-col-active"' in dash.text
    assert "Đã xác nhận" in dash.text
    assert "Tự nhập" in dash.text
    assert ">Tiềm năng</option>" in dash.text
    assert "Điểm hiện có" not in dash.text
    assert 'data-tier-col="potential"' in dash.text
    assert 'value="expected" data-score="5"' in dash.text
    assert 'value="potential" data-score="7–9"' in dash.text
    assert 'data-in-expected="false" data-in-potential="true"' in " ".join(dash.text.split())
    assert 'data-potential-label="7–9"' in dash.text
    assert "Ước tính (Tiềm năng)" in dash.text
    assert ">Hiện có</option>" in dash.text
    assert ">Dự kiến</option>" in dash.text
    assert "Hoạt động CT-XH" in dash.text
    assert "<td>C3</td>" not in dash.text

    def _fake_add(_db, _u, _t, _cat, pts, _src, _note):
        if pts > 20:
            raise ValidationError(message_vi="Vượt trần tiêu chí")
        return None

    monkeypatch.setattr(web, "add_score_entry", _fake_add)

    bad_post = client.post(
        "/scores",
        data={
            "term_id": str(tid),
            "category_code": "C3",
            "points": "50",
            "source_type": "official",
            "note": "Test note",
        },
    )
    assert bad_post.status_code == 422
    assert "Vượt trần tiêu chí" in bad_post.text
    assert '<option value="C3" selected>' in bad_post.text
    assert 'value="50"' in bad_post.text
    assert '<option value="official" selected>' in bad_post.text
    assert 'value="Test note"' in bad_post.text

    ok_post = client.post(
        "/scores",
        data={"term_id": str(tid), "category_code": "C3", "points": "5"},
    )
    assert ok_post.status_code == 200
    assert ok_post.headers.get("HX-Trigger") == "scoresSaved"

    monkeypatch.setattr(web, "delete_score_entry", lambda _db, _u, _eid: None)
    ok_del = client.post(f"/scores/{eid}/delete", data={"term_id": str(tid)})
    assert ok_del.status_code == 200
    assert ok_del.headers.get("HX-Trigger") == "scoresSaved"

    monkeypatch.setattr(web, "set_target", lambda _db, _u, _t, _tot: None)
    ok_target = client.post("/target", data={"term_id": str(tid), "target_total": "90"})
    assert ok_target.status_code == 200
    assert ok_target.headers.get("HX-Trigger") == "targetSaved"

    monkeypatch.setattr(
        web.profile_service,
        "get_current_term",
        lambda _db: SimpleNamespace(id=tid),
    )
    onboarding_partial = client.get("/partials/score-form?next=/onboarding?step=3")
    assert onboarding_partial.status_code == 200
    assert "Lưu điểm" in onboarding_partial.text
    assert "Cập nhật mục tiêu" in onboarding_partial.text

    dash_default = client.get("/dashboard")
    assert dash_default.status_code == 200
    assert "Dự kiến" in dash_default.text


def test_get_or_create_term_by_period_create_reuse_and_validation() -> None:
    from datetime import date

    from app.models.profile import Term
    from app.modules.profile import service as profile_service

    class _TermResult:
        def __init__(self, row: Term | None) -> None:
            self._row = row

        def first(self) -> Term | None:
            return self._row

        def one(self) -> Term:
            assert self._row is not None
            return self._row

    class _TermFakeSession:
        def __init__(self) -> None:
            self.terms: dict[str, Term] = {}

        def scalars(self, stmt: object) -> _TermResult:
            if not hasattr(stmt.whereclause, "right"):
                return _TermResult(None)  # no seeded term covering the requested date
            # Match by compiled literal params in simple unit test
            code = getattr(stmt.whereclause.right, "value", None)  # type: ignore[attr-defined]
            return _TermResult(self.terms.get(str(code)))

        def execute(self, stmt) -> None:
            values = stmt.compile().params
            self.add(Term(**values))

        def add(self, obj: object) -> None:
            if isinstance(obj, Term):
                if obj.id is None:
                    obj.id = uuid4()
                self.terms[obj.code] = obj

        def flush(self) -> None:
            pass

    db = _TermFakeSession()

    created = profile_service.get_or_create_term_by_period(db, "HK2", "2025-2026")  # type: ignore[arg-type]
    assert created.code == "2025-2026-HK2"
    assert created.start_date == date(2026, 1, 16)
    assert created.end_date == date(2026, 6, 30)

    reused = profile_service.get_or_create_term_by_period(db, "hk2", "2025-2026")  # type: ignore[arg-type]
    assert reused.id == created.id
    assert len(db.terms) == 1

    with pytest.raises(ValidationError):
        profile_service.get_or_create_term_by_period(db, "HK4", "2025-2026")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        profile_service.get_or_create_term_by_period(db, "HK1", "2025-2027")  # type: ignore[arg-type]


def test_reset_term_scores_deletes_user_entries_and_preserves_estimated(monkeypatch) -> None:
    uid, tid = uuid4(), uuid4()
    published: list[UserContextChanged] = []
    monkeypatch.setattr(
        scores.events,
        "publish",
        lambda _db, ev: published.append(ev),  # type: ignore[arg-type]
    )

    e_self = ScoreEntry(
        id=uuid4(),
        user_id=uid,
        term_id=tid,
        category_code="C1",
        source_type=ScoreSource.SELF_REPORTED.value,
        points=5.0,
    )
    e_off = ScoreEntry(
        id=uuid4(),
        user_id=uid,
        term_id=tid,
        category_code="C2",
        source_type=ScoreSource.OFFICIAL.value,
        points=8.0,
    )
    e_est = ScoreEntry(
        id=uuid4(),
        user_id=uid,
        term_id=tid,
        category_code="C3",
        source_type=ScoreSource.SYSTEM_ESTIMATED.value,
        points=6.0,
    )

    class _ScoreResult:
        def __init__(self, rows: list[ScoreEntry]) -> None:
            self._rows = rows

        def all(self) -> list[ScoreEntry]:
            return self._rows

    db = _FakeSession()
    db.add(e_self)
    db.add(e_off)
    db.add(e_est)
    monkeypatch.setattr(
        db,
        "scalars",
        lambda _stmt: _ScoreResult(
            [r for r in db.entries.values() if r.source_type != ScoreSource.SYSTEM_ESTIMATED.value]
        ),
        raising=False,
    )

    deleted = scores.reset_term_scores(db, uid, tid)  # type: ignore[arg-type]
    assert deleted == 2
    assert set(db.entries.keys()) == {e_est.id}
    assert len(published) == 1 and published[0].reason == "scores"

    test_app = FastAPI()
    test_app.include_router(web.router)
    test_app.dependency_overrides[require_user] = lambda: CurrentUser(
        id=uid, email="sv@hcmus.edu.vn", display_name="SV"
    )
    test_app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(web, "reset_term_scores", lambda _db, _u, _t: 2)
    client = TestClient(test_app, follow_redirects=False)
    resp = client.post(
        "/scores/reset",
        data={"term_id": str(tid), "semester": "HK2", "academic_year": "2025-2026"},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/dashboard?semester=HK2&academic_year=2025-2026"
