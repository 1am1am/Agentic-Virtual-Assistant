"""Regression tests for sync-tracker-20261214 (Items 1-7) on real PostgreSQL + HTTP routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.activity import ActivityEdit, FieldWarning
from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    ParticipationStatus,
    ValueSource,
)
from app.core.timeutil import LOCAL_TZ, now, to_local
from app.models.catalog import Activity
from app.models.profile import Term
from app.models.tracker import Participation
from app.modules.catalog import service as catalog_service

HX = {"HX-Request": "true"}


def _ensure_term(db: Session) -> UUID:
    from app.models.regulation import DrlCategory, RegulationVersion

    if not db.query(RegulationVersion).filter(RegulationVersion.status == "active").first():
        reg = RegulationVersion(
            id=uuid4(),
            code=f"TEST-REG-{uuid4().hex[:6]}",
            name="Quy chế thử nghiệm",
            is_test_fixture=True,
            term_scope="semester",
            status="active",
        )
        db.add(reg)
        db.flush()
        db.add(
            DrlCategory(
                id=uuid4(),
                regulation_version_id=reg.id,
                code="C3",
                name="Hoạt động ngoại khóa",
                max_points=20,
                position=3,
            )
        )
    existing = db.query(Term).filter(Term.is_current.is_(True)).first()
    if existing:
        return existing.id
    t = Term(
        id=uuid4(),
        code=f"2026-2027-HK1-{uuid4().hex[:4]}",
        name="Học kỳ 1 · 2026-2027",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 1, 31),
        is_current=True,
    )
    db.add(t)
    db.flush()
    return t.id


def test_items_1_to_4_tracker_unbookmark_cards_filters_sort_and_pagination(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """Items 1-4: immediate unbookmark removal, page clamp, 12-card pagination, tabs, counts, inline details."""
    email = f"tr-items-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    ts = now()

    created_ids: list[UUID] = []
    with session_factory() as db:
        term_id = _ensure_term(db)
        # 13 interested future activities (so page 1 = 12, page 2 = 1)
        for i in range(13):
            aid = uuid4()
            created_ids.append(aid)
            db.add(
                Activity(
                    id=aid,
                    title=f"Hoạt động theo dõi #{i:02d}",
                    status=ActivityStatus.PUBLISHED.value,
                    created_by=uid,
                    start_at=ts + timedelta(days=2 + i),
                    start_has_time=True,
                    end_at=ts + timedelta(days=2 + i, hours=2),
                    confidence_level="high",
                    field_sources={f.value: ValueSource.USER.value for f in ActivityField},
                )
            )
            db.flush()
            db.add(
                Participation(
                    id=uuid4(),
                    user_id=uid,
                    activity_id=aid,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                )
            )

        # 1 ended planned activity -> appears in action_needed & history, NOT upcoming
        aid_ended = uuid4()
        db.add(
            Activity(
                id=aid_ended,
                title="Hoạt động cần cập nhật đã qua",
                status=ActivityStatus.PUBLISHED.value,
                created_by=uid,
                start_at=ts - timedelta(days=2, hours=2),
                start_has_time=True,
                end_at=ts - timedelta(days=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        db.flush()
        pid_ended = uuid4()
        db.add(
            Participation(
                id=pid_ended,
                user_id=uid,
                activity_id=aid_ended,
                term_id=term_id,
                status=ParticipationStatus.PLANNED.value,
                role="participant",
            )
        )
        db.commit()

    client = login_as(email)
    token = csrf_for(client)

    # Page 1 has 12 activity cards with covers & accurate total counts (14 all, 13 upcoming, 1 action_needed)
    p1 = client.get("/tracker")
    assert p1.status_code == 200
    soup1 = BeautifulSoup(p1.text, "html.parser")
    rows1 = soup1.select(".cq-participation")
    assert len(rows1) == 12
    assert len(soup1.select(".activity-card__cover img")) == 12
    assert len(soup1.select(".cq-plan-details > summary")) == 12
    assert not soup1.select("#tracker-drawer")
    assert len(soup1.select(".cq-tr-options[hx-get]")) == 12
    assert "Trang 1 / 2" in p1.text
    assert "Hoạt động theo dõi #00" in rows1[0].get_text()  # nearest start_at first!

    # Upcoming tab: 13 items, excludes ended planned activity
    up_p1 = client.get("/tracker?tab=upcoming")
    assert "Hoạt động cần cập nhật đã qua" not in up_p1.text
    up_p2 = client.get("/tracker?tab=upcoming&page=2")
    soup_up2 = BeautifulSoup(up_p2.text, "html.parser")
    assert len(soup_up2.select(".cq-participation")) == 1
    assert "Hoạt động theo dõi #12" in up_p2.text

    # Action needed tab: has the ended planned activity with "Tôi đã tham gia"
    act_tab = client.get("/tracker?tab=action_needed")
    assert "Hoạt động cần cập nhật đã qua" in act_tab.text
    assert "Tôi đã tham gia" in act_tab.text

    # Standalone details load cleanly
    panel = client.get(f"/tracker/{pid_ended}/panel")
    assert panel.status_code == 200
    assert "Hoạt động cần cập nhật đã qua" in panel.text
    assert "Minh chứng tham gia" not in panel.text  # chưa "Đã tham gia" nên chưa có minh chứng

    # Item 1: Unbookmark last item on page 2 of upcoming -> removed immediately & clamps back to page 1!
    last_aid = created_ids[12]
    removed = client.post(
        f"/tracker/track/{last_aid}?variant=tracker_list",
        headers=HX,
        data={
            "csrf_token": token,
            "remove": "true",
            "expected_status": "interested",
            "tab": "upcoming",
            "page": "2",
        },
    )
    assert removed.status_code == 200
    assert removed.headers.get("HX-Trigger") == "participationChanged"
    assert "Hoạt động theo dõi #12" not in removed.text
    assert 'data-current-page="1"' in removed.text
    assert "Đã bỏ lưu khỏi Theo dõi." in removed.text


def test_item5_year_inferred_cleared_only_when_inferred_date_fields_resolved(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """Item 5: year_inferred clears when inferred date fields are edited/confirmed, stays if only title edited or another date still inferred."""
    email = f"yr-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    login_as(email)
    ts = now()
    base_vn_day = to_local(ts).date()

    def _vn_midnight(days_ahead: int) -> datetime:
        return datetime.combine(
            base_vn_day + timedelta(days=days_ahead), time(0, 0), LOCAL_TZ
        ).astimezone(UTC)

    # Case A: START inferred -> user edits ONLY title -> year_inferred stays True
    with session_factory() as db:
        aid_a = uuid4()
        db.add(
            Activity(
                id=aid_a,
                title="Hội thảo thiếu năm A",
                status=ActivityStatus.PENDING_CONFIRMATION.value,
                created_by=uid,
                start_at=_vn_midnight(10),
                start_has_time=False,
                year_inferred=True,
                warnings=[
                    FieldWarning(
                        field=ActivityField.START,
                        code="year_inferred",
                        message_vi="Năm bắt đầu được suy đoán.",
                    ).model_dump(mode="json")
                ],
                confidence_level="medium",
                field_sources={ActivityField.START.value: ValueSource.AI.value},
            )
        )
        db.commit()

        pub_a = catalog_service.publish_activity(
            db,
            uid,
            aid_a,
            ActivityEdit(title="Hội thảo đã đổi tên"),
            confirmed_fields=[],
        )
        db.commit()
        assert pub_a.year_inferred is True
        assert any(w.code == "year_inferred" for w in pub_a.warnings)

    # Case B: START + REGISTRATION_DEADLINE inferred -> user edits START only -> year_inferred stays True (deadline still inferred)
    with session_factory() as db:
        aid_b = uuid4()
        db.add(
            Activity(
                id=aid_b,
                title="Hội thảo hai mốc suy đoán",
                status=ActivityStatus.PENDING_CONFIRMATION.value,
                created_by=uid,
                start_at=_vn_midnight(10),
                start_has_time=False,
                registration_deadline=_vn_midnight(8),
                year_inferred=True,
                warnings=[
                    FieldWarning(
                        field=ActivityField.START,
                        code="year_inferred",
                        message_vi="Năm bắt đầu được suy đoán.",
                    ).model_dump(mode="json"),
                    FieldWarning(
                        field=ActivityField.REGISTRATION_DEADLINE,
                        code="year_inferred",
                        message_vi="Năm hạn đăng ký được suy đoán.",
                    ).model_dump(mode="json"),
                ],
                confidence_level="medium",
                field_sources={ActivityField.START.value: ValueSource.AI.value},
            )
        )
        db.commit()

        pub_b = catalog_service.publish_activity(
            db,
            uid,
            aid_b,
            ActivityEdit(start_at=ts + timedelta(days=11), start_has_time=True),
            confirmed_fields=[ActivityField.START],
        )
        db.commit()
        assert pub_b.year_inferred is True
        assert [w.field for w in pub_b.warnings if w.code == "year_inferred"] == [
            ActivityField.REGISTRATION_DEADLINE
        ]

    # Case C: START inferred -> user fills explicit 09:00-11:00 -> year_inferred becomes False in DB!
    with session_factory() as db:
        aid_c = uuid4()
        db.add(
            Activity(
                id=aid_c,
                title="Hội thảo Khởi nghiệp 30/12",
                status=ActivityStatus.PENDING_CONFIRMATION.value,
                created_by=uid,
                start_at=_vn_midnight(15),
                start_has_time=False,
                year_inferred=True,
                warnings=[
                    FieldWarning(
                        field=ActivityField.START,
                        code="year_inferred",
                        message_vi="Năm bắt đầu được suy đoán.",
                    ).model_dump(mode="json")
                ],
                confidence_level="medium",
                field_sources={ActivityField.START.value: ValueSource.AI.value},
            )
        )
        db.commit()

        pub_c = catalog_service.publish_activity(
            db,
            uid,
            aid_c,
            ActivityEdit(
                start_at=ts + timedelta(days=15, hours=2),
                start_has_time=True,
                end_at=ts + timedelta(days=15, hours=4),
            ),
            confirmed_fields=[ActivityField.START],
        )
        db.commit()
        assert pub_c.year_inferred is False
        assert not any(w.code == "year_inferred" for w in pub_c.warnings)
        reloaded = catalog_service.get_activity_for_admin(db, aid_c)
        assert reloaded.year_inferred is False


def test_a_quick_register_preserves_selected_sessions_and_explicit_clear(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """Fix A: quick status transitions preserve selected_session_ids; explicit session form can edit/clear."""
    from app.models.catalog import ActivitySession

    email = f"fix-a-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    ts = now()

    with session_factory() as db:
        term_id = _ensure_term(db)
        # Activity 1: specific_sessions (session 1 already started 1h ago, session 2 is tomorrow)
        aid_spec = uuid4()
        s1_spec, s2_spec = uuid4(), uuid4()
        db.add(
            Activity(
                id=aid_spec,
                title="Hội thảo bắt buộc chọn buổi",
                status=ActivityStatus.PUBLISHED.value,
                attendance_requirement="specific_sessions",
                created_by=uid,
                start_at=ts - timedelta(hours=1),
                start_has_time=True,
                end_at=ts + timedelta(days=1, hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        db.flush()
        db.add_all(
            [
                ActivitySession(
                    id=s1_spec,
                    activity_id=aid_spec,
                    label="Buổi 1",
                    start_at=ts - timedelta(hours=1),
                    start_has_time=True,
                    end_at=ts + timedelta(hours=1),
                    position=0,
                ),
                ActivitySession(
                    id=s2_spec,
                    activity_id=aid_spec,
                    label="Buổi 2",
                    start_at=ts + timedelta(days=1),
                    start_has_time=True,
                    end_at=ts + timedelta(days=1, hours=2),
                    position=1,
                ),
            ]
        )
        pid_spec = uuid4()
        db.add(
            Participation(
                id=pid_spec,
                user_id=uid,
                activity_id=aid_spec,
                term_id=term_id,
                status=ParticipationStatus.INTERESTED.value,
                role="participant",
            )
        )

        # Activity 2: any_one_session
        aid_any = uuid4()
        s1_any, s2_any = uuid4(), uuid4()
        db.add(
            Activity(
                id=aid_any,
                title="Workshop tự chọn buổi",
                status=ActivityStatus.PUBLISHED.value,
                attendance_requirement="any_one_session",
                created_by=uid,
                start_at=ts + timedelta(days=2),
                start_has_time=True,
                end_at=ts + timedelta(days=3, hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        db.flush()
        db.add_all(
            [
                ActivitySession(
                    id=s1_any,
                    activity_id=aid_any,
                    label="Buổi 1",
                    start_at=ts + timedelta(days=2),
                    start_has_time=True,
                    end_at=ts + timedelta(days=2, hours=2),
                    position=0,
                ),
                ActivitySession(
                    id=s2_any,
                    activity_id=aid_any,
                    label="Buổi 2",
                    start_at=ts + timedelta(days=3),
                    start_has_time=True,
                    end_at=ts + timedelta(days=3, hours=2),
                    position=1,
                ),
            ]
        )
        pid_any = uuid4()
        db.add(
            Participation(
                id=pid_any,
                user_id=uid,
                activity_id=aid_any,
                term_id=term_id,
                status=ParticipationStatus.INTERESTED.value,
                role="participant",
            )
        )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)

    # 1. Select Session 2 via panel for both activities
    for pid, s2 in ((pid_spec, s2_spec), (pid_any, s2_any)):
        r = client.post(
            f"/tracker/{pid}/transition?variant=panel",
            headers=HX,
            data={
                "csrf_token": tok,
                "to_status": "planned",
                "sessions_submitted": "true",
                "session_ids": [str(s2)],
            },
        )
        assert r.status_code == 200

    # 2. Quick-click "Ghi nhận đã đăng ký" (NO session_ids, NO sessions_submitted) -> preserves Session 2!
    for pid, s2 in ((pid_spec, s2_spec), (pid_any, s2_any)):
        reg = client.post(
            f"/tracker/{pid}/transition?variant=workspace",
            headers=HX,
            data={"csrf_token": tok, "to_status": "registered", "tab": "upcoming", "page": "1"},
        )
        assert reg.status_code == 200
        assert reg.headers.get("HX-Replace-Url") == "/tracker?tab=upcoming"
        with session_factory() as db:
            row = db.get(Participation, pid)
            assert row is not None
            assert row.status == ParticipationStatus.REGISTERED.value
            assert [str(x) for x in row.selected_session_ids] == [str(s2)]

    # 3. Cannot mark attended early using Session 1's start when user selected future Session 2
    early = client.post(
        f"/tracker/{pid_spec}/transition?variant=workspace",
        headers=HX,
        data={"csrf_token": tok, "to_status": "attended"},
    )
    assert early.status_code == 409

    # 4. Explicit clear on any_one_session -> clears to []; on specific_sessions -> 422 keeps Session 2
    cleared_any = client.post(
        f"/tracker/{pid_any}/transition?variant=panel",
        headers=HX,
        data={"csrf_token": tok, "to_status": "registered", "sessions_submitted": "true"},
    )
    assert cleared_any.status_code == 200
    with session_factory() as db:
        assert db.get(Participation, pid_any).selected_session_ids == []

    blocked_spec = client.post(
        f"/tracker/{pid_spec}/transition?variant=panel",
        headers=HX,
        data={"csrf_token": tok, "to_status": "registered", "sessions_submitted": "true"},
    )
    assert blocked_spec.status_code == 422
    with session_factory() as db:
        assert [str(x) for x in db.get(Participation, pid_spec).selected_session_ids] == [
            str(s2_spec)
        ]

    # 5. Unknown session ID rejected with 422
    bad_sess = client.post(
        f"/tracker/{pid_spec}/transition?variant=panel",
        headers=HX,
        data={
            "csrf_token": tok,
            "to_status": "registered",
            "sessions_submitted": "true",
            "session_ids": [str(uuid4())],
        },
    )
    assert bad_sess.status_code == 422


def test_b_c_e_drl_preservation_official_scores_nojs_panel_and_past_unknown_end(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """Fixes B, C, E: preserve DRL inputs on 422, show official scores, no-JS panel page, past unknown end."""
    email = f"fix-bce-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    ts = now()

    with session_factory() as db:
        term_id = _ensure_term(db)
        # Attended activity for DRL entry tests
        aid_att = uuid4()
        db.add(
            Activity(
                id=aid_att,
                title="Hội thảo nhập điểm ĐRL",
                status=ActivityStatus.PUBLISHED.value,
                created_by=uid,
                start_at=ts - timedelta(days=3),
                start_has_time=True,
                end_at=ts - timedelta(days=3) + timedelta(hours=2),
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        # Past activity WITHOUT end_at (started 10 days ago)
        aid_no_end = uuid4()
        db.add(
            Activity(
                id=aid_no_end,
                title="Sự kiện cũ không có giờ kết thúc",
                status=ActivityStatus.PUBLISHED.value,
                created_by=uid,
                start_at=ts - timedelta(days=10),
                start_has_time=True,
                end_at=None,
                confidence_level="high",
                field_sources={f.value: ValueSource.USER.value for f in ActivityField},
            )
        )
        db.flush()
        pid_att = uuid4()
        pid_no_end = uuid4()
        db.add_all(
            [
                Participation(
                    id=pid_att,
                    user_id=uid,
                    activity_id=aid_att,
                    term_id=term_id,
                    status=ParticipationStatus.ATTENDED.value,
                    role="participant",
                ),
                Participation(
                    id=pid_no_end,
                    user_id=uid,
                    activity_id=aid_no_end,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                ),
            ]
        )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)

    # Fix E: past start without end_at is excluded from Upcoming, kept in Action Needed & All
    assert "Sự kiện cũ không có giờ kết thúc" not in client.get("/tracker?tab=upcoming").text
    assert "Sự kiện cũ không có giờ kết thúc" in client.get("/tracker?tab=action_needed").text
    assert "Sự kiện cũ không có giờ kết thúc" in client.get("/tracker?tab=all").text
    assert "Thêm lịch thủ công" not in client.get(f"/tracker/{pid_no_end}/panel", headers=HX).text

    # Fix C: non-HTMX GET /tracker/{pid}/panel renders full HTML fallback page with back link
    nojs_page = client.get(f"/tracker/{pid_att}/panel?tab=action_needed&page=1")
    assert nojs_page.status_code == 200
    assert "Quay lại Theo dõi" in nojs_page.text
    assert 'href="/tracker?tab=action_needed"' in nojs_page.text

    # Browser requests come from a single inline card. Errors must stay there.
    card_headers = {**HX, "HX-Target": f"tracker-options-{pid_att}"}
    # Fix B: DRL 422 preserves C3 input value
    bad_drl = client.post(
        f"/tracker/{pid_att}/transition?variant=panel",
        headers=card_headers,
        data={
            "csrf_token": tok,
            "to_status": "confirmed",
            "official_category": ["C3", "", ""],
            "official_points": ["", "", ""],
        },
    )
    assert bad_drl.status_code == 422
    assert "HX-Retarget" not in bad_drl.headers
    assert "cq-tr-panel-head" not in bad_drl.text
    assert 'value="C3"' in bad_drl.text

    # Fix B: save C3 = 4 -> panel displays official score
    ok_drl = client.post(
        f"/tracker/{pid_att}/transition?variant=panel",
        headers=card_headers,
        data={
            "csrf_token": tok,
            "to_status": "confirmed",
            "official_category": ["C3", "", ""],
            "official_points": ["4", "", ""],
        },
    )
    assert ok_drl.status_code == 200, ok_drl.text[:600]
    assert ok_drl.headers["HX-Retarget"] == "#tracker-workspace"
    assert ok_drl.headers["HX-Reswap"] == "outerHTML"
    assert f'id="p-{pid_att}"' in ok_drl.text
    reloaded_panel = client.get(f"/tracker/{pid_att}/panel", headers=HX).text
    assert "Kết quả ĐRL đã ghi nhận" in reloaded_panel
    assert "C3" in reloaded_panel and "+4" in reloaded_panel


def test_standalone_panel_forms_omit_inline_htmx_and_handle_file_errors(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
    monkeypatch,
    tmp_path,
) -> None:
    """Fix 1: standalone /tracker/{pid}/panel submits standard HTML forms (no HTMX target)
    and non-HTMX add_evidence_file renders 422 inline instead of redirecting."""
    from app.modules.tracker import evidence as evidence_mod

    ts = now()
    email = f"ae-fix1-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    aid = uuid4()
    pid = uuid4()

    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add(
            Activity(
                id=aid,
                title="Hoạt động kiểm tra tab riêng",
                status=ActivityStatus.PUBLISHED.value,
                start_at=ts - timedelta(days=1),
                end_at=ts - timedelta(hours=22),
                start_has_time=True,
                confidence_level="high",
            )
        )
        db.add(
            Participation(
                id=pid,
                user_id=uid,
                activity_id=aid,
                term_id=term_id,
                status=ParticipationStatus.ATTENDED.value,
                role="participant",
            )
        )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)

    # Enable upload flag + isolated storage dir only inside this test
    monkeypatch.setattr(evidence_mod, "upload_enabled", lambda: True)
    monkeypatch.setattr(evidence_mod, "storage_dir", lambda: tmp_path)

    # Standalone GET renders the action form plus the 3 section forms (DRL, manual evidence, file upload)
    # without hx-post / hx-target so standard HTML form submission works even with JS enabled.
    standalone = client.get(f"/tracker/{pid}/panel?tab=action_needed&page=1")
    assert standalone.status_code == 200
    soup_s = BeautifulSoup(standalone.text, "html.parser")
    panel_forms = soup_s.select(".cq-tr-panel form")
    assert len(panel_forms) == 4  # inline _actions + DRL, manual evidence, file upload
    for form in panel_forms:
        assert not form.has_attr("hx-post"), f"Standalone form must not have hx-post: {form}"
        assert not form.has_attr("hx-target"), f"Standalone form must not have hx-target: {form}"

    # HTMX partial renders the 3 section forms inside #tracker-options-{pid} (_actions is rendered on the card).
    inline = client.get(f"/tracker/{pid}/panel?tab=action_needed&page=1", headers=HX)
    assert inline.status_code == 200
    inline_forms = BeautifulSoup(inline.text, "html.parser").select(".cq-tr-panel form")
    assert len(inline_forms) == 3
    assert all(form["hx-target"] == f"#tracker-options-{pid}" for form in inline_forms)

    # Non-HTMX POST empty file -> 422 inline on panel_page.html, keeps "file" radio checked!
    bad_file = client.post(
        f"/tracker/{pid}/evidence/file?variant=panel",
        data={"csrf_token": tok, "tab": "action_needed", "page": "1"},
        files={"file": ("empty.png", b"", "image/png")},
        follow_redirects=False,
    )
    assert bad_file.status_code == 422
    assert 'role="alert"' in bad_file.text
    assert "Quay lại Theo dõi" in bad_file.text
    assert (
        "← Quay lại Theo dõi" not in bad_file.text
    )  # CSS .cq-return::before adds the single arrow
    bad_soup = BeautifulSoup(bad_file.text, "html.parser")
    file_radio = bad_soup.select_one('input[type="radio"][value="file"]')
    manual_radio = bad_soup.select_one('input[type="radio"][value="manual"]')
    assert file_radio is not None and file_radio.has_attr("checked")
    assert manual_radio is not None and not manual_radio.has_attr("checked")

    # HTMX POST empty file -> 422 inside the card, keeps "file" radio checked!
    bad_file_hx = client.post(
        f"/tracker/{pid}/evidence/file?variant=panel",
        headers=HX,
        data={"csrf_token": tok, "tab": "action_needed", "page": "1"},
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert bad_file_hx.status_code == 422
    bad_hx_soup = BeautifulSoup(bad_file_hx.text, "html.parser")
    assert bad_hx_soup.select_one('input[type="radio"][value="file"]').has_attr("checked")
    assert not bad_hx_soup.select_one('input[type="radio"][value="manual"]').has_attr("checked")

    # Non-HTMX POST invalid manual link -> keeps "manual" radio checked & preserves text
    bad_link = client.post(
        f"/tracker/{pid}/evidence?variant=panel",
        data={
            "csrf_token": tok,
            "kind": "link",
            "text": "not-a-url",
            "tab": "action_needed",
            "page": "1",
        },
        follow_redirects=False,
    )
    assert bad_link.status_code == 422
    bad_link_soup = BeautifulSoup(bad_link.text, "html.parser")
    assert bad_link_soup.select_one('input[type="radio"][value="manual"]').has_attr("checked")
    assert 'value="not-a-url"' in bad_link.text

    # Valid minimal 1x1 PNG upload succeeds in standalone (303) & HTMX (200)
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    ok_png = client.post(
        f"/tracker/{pid}/evidence/file?variant=panel",
        data={"csrf_token": tok, "tab": "action_needed", "page": "1"},
        files={"file": ("proof.png", png_1x1, "image/png")},
        follow_redirects=False,
    )
    assert ok_png.status_code == 303
    assert f"/tracker/{pid}/panel" in ok_png.headers["location"]

    # Non-HTMX POST valid evidence note -> 303 back to standalone panel, saved in DB
    ok_note = client.post(
        f"/tracker/{pid}/evidence?variant=panel",
        data={
            "csrf_token": tok,
            "kind": "note",
            "text": "Ghi chú lưu từ tab riêng",
            "tab": "action_needed",
            "page": "1",
        },
        follow_redirects=False,
    )
    assert ok_note.status_code == 303
    assert f"/tracker/{pid}/panel" in ok_note.headers["location"]

    # Non-HTMX POST DRL C3 = 3 -> 303 back to standalone panel, saved in DB & rendered on reload
    ok_drl = client.post(
        f"/tracker/{pid}/transition?variant=panel",
        data={
            "csrf_token": tok,
            "to_status": "confirmed",
            "official_category": ["C3", "", ""],
            "official_points": ["3", "", ""],
            "tab": "action_needed",
            "page": "1",
        },
        follow_redirects=False,
    )
    assert ok_drl.status_code == 303
    assert f"/tracker/{pid}/panel" in ok_drl.headers["location"]

    reloaded = client.get(f"/tracker/{pid}/panel?tab=action_needed&page=1")
    assert reloaded.status_code == 200
    assert "C3" in reloaded.text and "+3" in reloaded.text
    assert "Ghi chú lưu từ tab riêng" in reloaded.text
    # Forward link to /dashboard must not use .cq-return (which prepends ←)
    reloaded_soup = BeautifulSoup(reloaded.text, "html.parser")
    dash_link = reloaded_soup.select_one('.cq-tr-panel a[href="/dashboard"]')
    assert dash_link is not None
    assert "cq-return" not in (dash_link.get("class") or [])
    assert "Xem bảng điểm ĐRL →" in dash_link.get_text()

    with session_factory() as db:
        row = db.get(Participation, pid)
        assert row is not None and row.status == ParticipationStatus.CONFIRMED.value
        evs = evidence_mod.list_evidence(db, uid, pid)
        assert any(e.value == "Ghi chú lưu từ tab riêng" for e in evs)


def test_date_only_and_multisession_ended_logic_and_sorting(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
) -> None:
    """Fix 2: date-only today stays active until local midnight; multi-session with a future session
    stays upcoming and sorts by the remaining session; selecting only an old session marks ended."""
    from types import SimpleNamespace

    from app.models.catalog import ActivitySession
    from app.modules.tracker.web import _slot_is_ended, _tracker_entry_flags

    # Pure helper checks with injected timestamps (Asia/Ho_Chi_Minh = UTC+7)
    # 2026-12-14 00:00 VN = 2026-12-13 17:00 UTC
    dec14_date_only = datetime(2026, 12, 13, 17, 0, tzinfo=UTC)
    at_1631_vn = datetime(2026, 12, 14, 9, 31, tzinfo=UTC)  # 16:31 VN on 14/12
    at_2359_vn = datetime(2026, 12, 14, 16, 59, tzinfo=UTC)  # 23:59 VN on 14/12
    at_0000_next_vn = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # 00:00 VN on 15/12

    assert not _slot_is_ended(dec14_date_only, None, False, at_1631_vn)
    assert not _slot_is_ended(dec14_date_only, None, False, at_2359_vn)
    assert _slot_is_ended(dec14_date_only, None, False, at_0000_next_vn)

    # Timed activity 10 days ago without end_at is ended
    ten_days_ago = at_1631_vn - timedelta(days=10)
    assert _slot_is_ended(ten_days_ago, None, True, at_1631_vn)

    # Multi-session: session 1 yesterday (no end_at), session 2 tomorrow (with end_at)
    s1_id, s2_id = uuid4(), uuid4()
    s1_start = at_1631_vn - timedelta(days=1)
    s2_start = at_1631_vn + timedelta(days=1)
    s2_end = s2_start + timedelta(hours=2)
    act_id = uuid4()
    s1 = SimpleNamespace(
        id=s1_id, label="Buổi 1", start_at=s1_start, end_at=None, start_has_time=True
    )
    s2 = SimpleNamespace(
        id=s2_id, label="Buổi 2", start_at=s2_start, end_at=s2_end, start_has_time=True
    )
    summary = SimpleNamespace(
        id=act_id,
        title="Multi-session test",
        status=ActivityStatus.PUBLISHED,
        start_at=s1_start,
        end_at=None,
        start_has_time=True,
        schedule_postponed=False,
    )
    act_dto = SimpleNamespace(
        id=act_id,
        title="Multi-session test",
        status=ActivityStatus.PUBLISHED,
        start_at=s1_start,
        end_at=None,
        start_has_time=True,
        schedule_postponed=False,
        sessions=[s1, s2],
    )
    p_general = SimpleNamespace(
        id=uuid4(),
        activity=summary,
        status=ParticipationStatus.REGISTERED,
        selected_session_ids=[],
    )
    flags_general = _tracker_entry_flags(p_general, act_dto, at_1631_vn)
    assert not flags_general["is_ended"]
    assert flags_general["upcoming"]
    assert not flags_general["history"]
    assert flags_general["start_at"] == s2_start  # sorted by remaining future session!

    # Selecting ONLY the old session marks participation ended
    p_only_old = SimpleNamespace(
        id=uuid4(),
        activity=summary,
        status=ParticipationStatus.REGISTERED,
        selected_session_ids=[s1_id],
    )
    flags_old = _tracker_entry_flags(p_only_old, act_dto, at_1631_vn)
    assert flags_old["is_ended"]
    assert not flags_old["upcoming"]
    assert flags_old["history"]

    # Postponed is never marked ended or upcoming
    postponed_summary = SimpleNamespace(**{**summary.__dict__, "schedule_postponed": True})
    postponed_act = SimpleNamespace(**{**act_dto.__dict__, "schedule_postponed": True})
    p_post = SimpleNamespace(
        id=uuid4(),
        activity=postponed_summary,
        status=ParticipationStatus.REGISTERED,
        selected_session_ids=[],
    )
    flags_post = _tracker_entry_flags(p_post, postponed_act, at_1631_vn)
    assert not flags_post["is_ended"]
    assert not flags_post["upcoming"]

    # End-to-end HTTP check: date-only today + multi-session with future session stay in Upcoming & show Add to Calendar
    ts = now()
    today_vn_midnight = (
        to_local(ts).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    )
    email = f"ae-fix2-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    aid_date = uuid4()
    pid_date = uuid4()
    aid_multi = uuid4()
    pid_multi = uuid4()

    with session_factory() as db:
        term_id = _ensure_term(db)
        db.add_all(
            [
                Activity(
                    id=aid_date,
                    title="Sự kiện chỉ có ngày hôm nay",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=today_vn_midnight,
                    end_at=None,
                    start_has_time=False,
                    confidence_level="high",
                ),
                Activity(
                    id=aid_multi,
                    title="Sự kiện nhiều buổi còn buổi ngày mai",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=ts - timedelta(days=1),
                    end_at=None,
                    start_has_time=True,
                    confidence_level="high",
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_multi,
                    label="Buổi hôm qua",
                    start_at=ts - timedelta(days=1),
                    end_at=None,
                    start_has_time=True,
                    position=0,
                ),
                ActivitySession(
                    id=uuid4(),
                    activity_id=aid_multi,
                    label="Buổi ngày mai",
                    start_at=ts + timedelta(days=1),
                    end_at=ts + timedelta(days=1, hours=2),
                    start_has_time=True,
                    position=1,
                ),
                Participation(
                    id=pid_date,
                    user_id=uid,
                    activity_id=aid_date,
                    term_id=term_id,
                    status=ParticipationStatus.PLANNED.value,
                    role="participant",
                ),
                Participation(
                    id=pid_multi,
                    user_id=uid,
                    activity_id=aid_multi,
                    term_id=term_id,
                    status=ParticipationStatus.REGISTERED.value,
                    role="participant",
                ),
            ]
        )
        db.commit()

    client = login_as(email)
    up_html = client.get("/tracker?tab=upcoming").text
    assert "Sự kiện chỉ có ngày hôm nay" in up_html
    assert "Sự kiện nhiều buổi còn buổi ngày mai" in up_html
    assert "Buổi tiếp theo · Buổi ngày mai (Lịch chung)" in up_html
    hist_html = client.get("/tracker?tab=history").text
    assert "Sự kiện chỉ có ngày hôm nay" not in hist_html
    assert "Sự kiện nhiều buổi còn buổi ngày mai" not in hist_html
    assert "Thêm lịch thủ công" in client.get(f"/tracker/{pid_date}/panel", headers=HX).text
    multi_panel = client.get(f"/tracker/{pid_multi}/panel", headers=HX).text
    assert "Thêm lịch thủ công" in multi_panel
    assert "Buổi tiếp theo (Buổi ngày mai)" in multi_panel


def test_tracker_page_clamps_url_on_htmx_and_direct_get(
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    login_as: Callable[..., TestClient],
    csrf_for: Callable[[TestClient], str],
) -> None:
    """Fix 3: GET /tracker?tab=saved&page=2 clamps back to /tracker?tab=saved with HX-Replace-Url
    for HTMX workspace reloads and 302 redirect for direct GET, while normal tabs keep pushState."""
    ts = now()
    email = f"ae-fix3-{uuid4().hex[:6]}@hcmus.edu.vn"
    uid = make_user(email)
    pids: list[UUID] = []

    with session_factory() as db:
        term_id = _ensure_term(db)
        for i in range(13):
            aid = uuid4()
            pid = uuid4()
            pids.append(pid)
            db.add(
                Activity(
                    id=aid,
                    title=f"Bài đã lưu #{i:02d}",
                    status=ActivityStatus.PUBLISHED.value,
                    start_at=ts + timedelta(days=2 + i),
                    end_at=ts + timedelta(days=2 + i, hours=2),
                    start_has_time=True,
                    confidence_level="high",
                )
            )
            db.flush()
            db.add(
                Participation(
                    id=pid,
                    user_id=uid,
                    activity_id=aid,
                    term_id=term_id,
                    status=ParticipationStatus.INTERESTED.value,
                    role="participant",
                )
            )
        db.commit()

    client = login_as(email)
    tok = csrf_for(client)

    # Normal valid HTMX tab request does NOT send HX-Replace-Url (so hx-push-url works for Back/Forward)
    normal_htmx = client.get(
        "/tracker?tab=saved",
        headers={"HX-Request": "true", "HX-Target": "tracker-workspace"},
    )
    assert normal_htmx.status_code == 200
    assert "HX-Replace-Url" not in normal_htmx.headers

    # Plan the 13th item via panel so saved tab shrinks from 13 (2 pages) to 12 (1 page)
    plan_res = client.post(
        f"/tracker/{pids[-1]}/transition?variant=panel",
        headers=HX,
        data={"csrf_token": tok, "to_status": "planned", "tab": "saved", "page": "2"},
    )
    assert plan_res.status_code == 200
    assert plan_res.headers.get("HX-Trigger") == "participationChanged"

    # Simulated participationChanged GET with stale page=2 clamps to page 1 AND sends HX-Replace-Url
    stale_htmx = client.get(
        "/tracker?tab=saved&page=2",
        headers={"HX-Request": "true", "HX-Target": "tracker-workspace"},
    )
    assert stale_htmx.status_code == 200
    assert stale_htmx.headers.get("HX-Replace-Url") == "/tracker?tab=saved"
    assert 'data-current-page="1"' in stale_htmx.text
    assert len(BeautifulSoup(stale_htmx.text, "html.parser").select(".cq-participation")) == 12

    # Direct GET / F5 with stale page=2 redirects to canonical /tracker?tab=saved
    direct = client.get("/tracker?tab=saved&page=2", follow_redirects=False)
    assert direct.status_code == 302
    assert direct.headers["location"] == "/tracker?tab=saved"
