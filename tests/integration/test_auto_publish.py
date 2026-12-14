"""Auto-publish of school articles without a submitter (ING-03 option B) on a throwaway PostgreSQL.

Owner: M9 (tests written by M3) | Layer: test
Real pipeline, extraction (fake Gemini answers), catalog and verification; the article pages are
fake `FetchResult`s, so nothing reaches the network.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.contracts.enums import (
    ActivityField,
    ActivityStatus,
    FeedbackKind,
    FetchStatus,
    LLMPurpose,
    RawStatus,
)
from app.contracts.ingestion import FetchResult
from app.llm.fake import FakeLLM
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement
from app.modules.catalog import service as catalog_service
from app.modules.drl import handlers as drl_handlers
from app.modules.drl import regulation as regulation_service
from app.modules.ingestion import sources
from app.modules.ingestion.sources import SourceLink, SourcesConfig, SourceSnapshot
from app.modules.tracker import handlers as tracker_handlers
from app.modules.verification import feedback as feedback_mod
from app.modules.verification import handlers as verification_handlers
from app.modules.verification import service as verification_service
from app.modules.verification.tasks import VerificationConfig

TEST_REGULATION = Path(__file__).resolve().parents[2] / "data/regulation/TEST_fixture.yaml"
BASE = "https://www.fit.hcmus.edu.vn/tin-tuc/d/"
HIGH_URL, MEDIUM_URL, LOW_URL = (
    BASE + "hoi-thao-tu-dong",
    BASE + "ngay-hoi-tu-dong",
    BASE + "y-tuong",
)
BLOCKED_URL, BUSY_URL = BASE + "bi-chan", BASE + "ai-dang-ban"

TEXTS = {
    HIGH_URL: "Khoa Công nghệ Thông tin tổ chức Hội thảo Tự động Phỏng vấn lúc 08:00 đến 11:00 ngày "
    "10/12/2026 tại Hội trường I, cơ sở Nguyễn Văn Cừ. Sinh viên tham dự trực tiếp.",
    MEDIUM_URL: "Ngày hội Tự động Việc làm diễn ra ngày 15/12/2026 tại sảnh nhà E, cơ sở Nguyễn Văn "
    "Cừ. Sinh viên tham dự trực tiếp, giờ cụ thể sẽ thông báo sau.",
    LOW_URL: "Cuộc thi Tự động Ý tưởng sẽ sớm diễn ra. Thời gian và địa điểm sẽ thông báo sau.",
    BUSY_URL: "Chương trình Tự động Không có câu trả lời giả của AI cho bài này.",
}


def llm_activity(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "title": None,
        "summary": None,
        "organizer": None,
        "format": None,
        "location_text": None,
        "campus_hint": None,
        "online_platform": None,
        "overall_start": None,
        "overall_end": None,
        "sessions": [],
        "attendance_requirement": "unknown",
        "registration_url": None,
        "registration_deadline": None,
        "eligibility": {
            "open_to_all_students": None,
            "faculties": [],
            "cohorts": [],
            "other_conditions": None,
        },
        "roles_offered": ["participant"],
        "required_evidence": None,
        "explicit_drl": [],
        "activity_tags": [],
        "is_past_event": False,
        "is_cancellation_notice": False,
        "notice": {"kind": "none", "original_start": None, "original_end": None, "evidence": None},
        "ambiguities": [],
        "field_evidence": {"title": None, "overall_start": None, "location_text": None},
    }
    base.update(fields)
    return base


def answer(activity: dict[str, object]) -> dict[str, object]:
    return {
        "is_activity": True,
        "detection_reason": "Thông báo hoạt động.",
        "activities": [activity],
    }


ANSWERS = {
    "Hội thảo Tự động Phỏng vấn": answer(
        llm_activity(
            title="Hội thảo Tự động Phỏng vấn",
            organizer="Khoa Công nghệ Thông tin",
            format="offline",
            location_text="Hội trường I, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-10T08:00",
            overall_end="2026-12-10T11:00",
            activity_tags=["career"],
            field_evidence={
                "title": "Hội thảo Tự động Phỏng vấn",
                "overall_start": "lúc 08:00 đến 11:00 ngày 10/12/2026",
                "location_text": "Hội trường I, cơ sở Nguyễn Văn Cừ",
            },
        )
    ),
    "Ngày hội Tự động Việc làm": answer(
        llm_activity(
            title="Ngày hội Tự động Việc làm",
            format="offline",
            location_text="sảnh nhà E, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-15",
            activity_tags=["career"],
            ambiguities=["Thông báo chưa ghi giờ bắt đầu."],
            field_evidence={
                "title": "Ngày hội Tự động Việc làm",
                "overall_start": "ngày 15/12/2026",
                "location_text": "sảnh nhà E, cơ sở Nguyễn Văn Cừ",
            },
        )
    ),
    "Cuộc thi Tự động Ý tưởng": answer(
        llm_activity(
            title="Cuộc thi Tự động Ý tưởng",
            field_evidence={
                "title": "Cuộc thi Tự động Ý tưởng",
                "overall_start": None,
                "location_text": None,
            },
        )
    ),
}
TAGGER_ANSWER = {
    "evidence": ["Hội thảo"],
    "features": ["academic_seminar_workshop"],
    "organizer_level": "faculty",
}

CONFIG = SourcesConfig.model_validate(
    {
        "min_delay_seconds": 0,
        "auto_publish": {"enabled": True, "max_per_run": 10, "min_confidence": "medium"},
        "sources": [
            {
                "code": "fit",
                "name": "Khoa Công nghệ Thông tin",
                "listing_url": "https://www.fit.hcmus.edu.vn/tin-tuc",
                "link_pattern": r"^https://www\.fit\.hcmus\.edu\.vn/tin-tuc/d/[^/?#]+$",
            }
        ],
    }
)
SNAPSHOT = SourceSnapshot(
    code="fit",
    name="Khoa Công nghệ Thông tin",
    listing_url="https://www.fit.hcmus.edu.vn/tin-tuc",
    checked_at=datetime(2026, 11, 27, 2, 0, tzinfo=UTC),
    links=tuple(
        SourceLink(url, f"Bài viết thử số {i} của khoa")
        for i, url in enumerate([HIGH_URL, MEDIUM_URL, LOW_URL, BLOCKED_URL, BUSY_URL])
    ),
    error_vi=None,
)


def fake_fetch(fetched: list[str]) -> Callable[[str], FetchResult]:
    def fetch(url: str) -> FetchResult:
        fetched.append(url)
        if url == BLOCKED_URL:
            return FetchResult(
                status=FetchStatus.BLOCKED,
                text=None,
                final_url=url,
                published_date=None,
                error_code="BLOCKED_URL",
                error_vi="Trang web này không cho phép đọc tự động theo robots.txt.",
            )
        return FetchResult(
            status=FetchStatus.OK,
            text=TEXTS[url],
            final_url=url,
            published_date=None,
            error_code=None,
            error_vi=None,
        )

    return fetch


@pytest.fixture
def auto_env(
    app: FastAPI,  # create_app() binds the catalog runtime (M1)
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: None,
    freeze_now: Callable[..., datetime],
) -> Iterator[None]:
    for module in (drl_handlers, verification_handlers, tracker_handlers):
        monkeypatch.setattr(module, "get_session_factory", lambda: session_factory)
    freeze_now("2026-11-27T09:00:00+07:00")
    with session_factory() as db:
        regulation_service.load_regulation_file(db, TEST_REGULATION, activate=True, approved_by="")
    for title, reply in ANSWERS.items():
        FakeLLM.register(LLMPurpose.EXTRACTION, lambda r, t=title: t in r.user_content, reply)
    FakeLLM.register(LLMPurpose.DRL_TAGGER, None, TAGGER_ANSWER)
    sources.clear_snapshots()
    yield
    sources.clear_snapshots()


def raws_by_url(session_factory: sessionmaker[Session]) -> dict[str, RawAnnouncement]:
    with session_factory() as db:
        return {str(r.url): r for r in db.scalars(select(RawAnnouncement))}


def test_high_and_medium_are_published_without_a_submitter_and_the_rest_waits(
    auto_env: None, session_factory: sessionmaker[Session]
) -> None:
    fetched: list[str] = []
    published = sources.auto_publish_new_links(
        session_factory, config=CONFIG, snapshots=[SNAPSHOT], fetch=fake_fetch(fetched)
    )
    assert published == 2
    assert fetched == [HIGH_URL, MEDIUM_URL, LOW_URL, BLOCKED_URL, BUSY_URL]

    raws = raws_by_url(session_factory)
    assert all(r.submitted_by is None for r in raws.values())
    # The LLM failed on BUSY_URL: nothing kept, so the next run tries it again.
    assert set(raws) == {HIGH_URL, MEDIUM_URL, LOW_URL, BLOCKED_URL}
    assert raws[BLOCKED_URL].status == RawStatus.FAILED.value

    with session_factory() as db:
        activities = {a.title: a for a in db.scalars(select(Activity))}
    assert set(activities) == {
        "Hội thảo Tự động Phỏng vấn",
        "Ngày hội Tự động Việc làm",
        "Cuộc thi Tự động Ý tưởng",
    }
    high = activities["Hội thảo Tự động Phỏng vấn"]
    medium = activities["Ngày hội Tự động Việc làm"]
    low = activities["Cuộc thi Tự động Ý tưởng"]
    assert (high.status, high.confidence_level) == (ActivityStatus.PUBLISHED, "high")
    # Medium is published too (option B); its uncertain fields stay stored with their reasons.
    assert (medium.status, medium.confidence_level) == (ActivityStatus.PUBLISHED, "medium")
    assert ActivityField.START.value in {u["field"] for u in medium.uncertain_fields}
    # Low confidence routes to admin review instead of being dropped.
    assert (low.status, low.confidence_level) == (ActivityStatus.PENDING_REVIEW, "low")
    assert high.created_by is None and medium.created_by is None and low.created_by is None

    with session_factory() as db:
        states = sources.link_states(db, [link.url for link in SNAPSHOT.links])
    assert states[HIGH_URL].kind == "auto_published"
    assert states[LOW_URL].kind == "auto_skipped"
    assert states[LOW_URL].activity_id == low.id
    assert states[LOW_URL].hidden is True  # queued for admin: no duplicate send button on /sources
    assert states[BLOCKED_URL].hidden is False  # the app could not read it: a student may send it
    assert states[BLOCKED_URL].reason_vi == (
        "Trang web này không cho phép đọc tự động theo robots.txt."
    )
    assert BUSY_URL not in states

    # Second run: only the article whose extraction failed is read again.
    again: list[str] = []
    sources.auto_publish_new_links(
        session_factory, config=CONFIG, snapshots=[SNAPSHOT], fetch=fake_fetch(again)
    )
    assert again == [BUSY_URL]


def test_max_per_run_limits_the_gemini_calls(
    auto_env: None, session_factory: sessionmaker[Session]
) -> None:
    config = CONFIG.model_copy(
        update={"auto_publish": CONFIG.auto_publish.model_copy(update={"max_per_run": 2})}
    )
    fetched: list[str] = []
    sources.auto_publish_new_links(
        session_factory, config=config, snapshots=[SNAPSHOT], fetch=fake_fetch(fetched)
    )
    assert fetched == [HIGH_URL, MEDIUM_URL]


def test_sources_page_links_published_ones_hides_low_confidence_and_keeps_the_send_form_for_the_others(
    auto_env: None,
    session_factory: sessionmaker[Session],
    login_as: Callable[..., TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources.auto_publish_new_links(
        session_factory, config=CONFIG, snapshots=[SNAPSHOT], fetch=fake_fetch([])
    )
    sources.record_snapshots([SNAPSHOT])
    monkeypatch.setattr(sources, "load_sources_config", lambda: CONFIG)
    from app.modules.ingestion import web as ingestion_web

    monkeypatch.setattr(ingestion_web, "load_sources_config", lambda: CONFIG)
    with session_factory() as db:
        high_id = db.scalar(
            select(Activity.id).where(Activity.title == "Hội thảo Tự động Phỏng vấn")
        )

    html = login_as("sv.auto@example.com").get("/sources").text
    assert "CampusQuest tự đăng các bài có đủ thông tin về hoạt động" in html
    assert f'<a href="/activities/{high_id}">Đã tự đăng</a>' in html
    # Hidden links (low confidence) are not listed at all (2026-12-10).
    assert "Đã ẩn" not in html
    # Blocked and not-yet-read links keep the normal send form; published and low ones do not.
    assert html.count('action="/submit/url"') == 2
    assert f'name="url" value="{HIGH_URL}"' not in html
    assert f'name="url" value="{LOW_URL}"' not in html
    assert f'name="url" value="{BLOCKED_URL}"' in html


def test_reports_on_an_activity_without_a_submitter_wait_for_the_higher_threshold(
    auto_env: None,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Team decision: nobody resolves reports, so the banner waits for
    `report_threshold_users_no_submitter` (20 in the file; 3 here) and no value is auto-applied."""
    monkeypatch.setattr(
        feedback_mod,
        "load_verification_config",
        lambda: VerificationConfig(
            report_threshold_users_no_submitter=3, auto_apply_when_submitter_deleted=False
        ),
    )
    sources.auto_publish_new_links(
        session_factory, config=CONFIG, snapshots=[SNAPSHOT], fetch=fake_fetch([])
    )
    with session_factory() as db:
        activity_id = db.scalar(
            select(Activity.id).where(Activity.title == "Hội thảo Tự động Phỏng vấn")
        )
    assert activity_id is not None

    def report(n: int) -> bool:
        user = make_user(f"sv.report{n}@example.com")
        with session_factory() as db:
            summary = verification_service.submit_feedback(
                db, user, activity_id, FeedbackKind.WRONG, ActivityField.LOCATION, "Phòng sai"
            )
            flagged = verification_service.list_reported_activity_ids(db, [activity_id])
            db.commit()
        assert summary.show_banner == bool(flagged)
        return summary.show_banner

    assert report(1) is False
    assert report(2) is False  # 2 is enough only when a submitter can answer
    with session_factory() as db:
        location = catalog_service.get_activity(db, activity_id, viewer_user_id=None).location_text
    assert location == "Hội trường I, cơ sở Nguyễn Văn Cừ"  # not auto-applied at 2
    assert report(3) is True
    with session_factory() as db:
        location = catalog_service.get_activity(db, activity_id, viewer_user_id=None).location_text
    assert location == "Hội trường I, cơ sở Nguyễn Văn Cừ"  # warning only, never auto-applied


def test_auto_publish_still_publishes_when_moderation_mode_is_admin_review_and_routes_possible_duplicate(
    auto_env: None,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace as dc_replace
    from types import SimpleNamespace

    monkeypatch.setenv("MODERATION_MODE", "admin_review")
    monkeypatch.setattr(
        catalog_service, "get_settings", lambda: SimpleNamespace(text_embeddings_provider="gemini")
    )
    monkeypatch.setattr(
        catalog_service,
        "_upsert_io",
        dc_replace(
            catalog_service._upsert_io,
            embed_texts=lambda texts, **_kw: [[1.0] + [0.0] * 767] * len(texts),
        ),
    )
    fetched: list[str] = []
    published = sources.auto_publish_new_links(
        session_factory, config=CONFIG, snapshots=[SNAPSHOT], fetch=fake_fetch(fetched)
    )
    assert published == 2
    with session_factory() as db:
        acts = {a.title: a for a in db.scalars(select(Activity))}
    assert acts["Hội thảo Tự động Phỏng vấn"].status == ActivityStatus.PUBLISHED
    assert acts["Ngày hội Tự động Việc làm"].status == ActivityStatus.PUBLISHED
    assert acts["Cuộc thi Tự động Ý tưởng"].status == ActivityStatus.PENDING_REVIEW

    # A follow-up post on the same topic flagged as POSSIBLE duplicate goes to PENDING_REVIEW,
    # never orphaned in PENDING_CONFIRMATION.
    dup_url = BASE + "hoi-thao-tu-dong-ban-2"
    dup_title = "Hội thảo Tự động Phỏng vấn (Đợt 2)"
    dup_text = (
        "Khoa Công nghệ Thông tin tổ chức Hội thảo Tự động Phỏng vấn (Đợt 2) lúc 08:00 đến 11:00 "
        "ngày 12/12/2026 tại Hội trường I, cơ sở Nguyễn Văn Cừ."
    )
    dup_answer = answer(
        llm_activity(
            title=dup_title,
            organizer="Khoa Công nghệ Thông tin",
            format="offline",
            location_text="Hội trường I, cơ sở Nguyễn Văn Cừ",
            campus_hint="Nguyễn Văn Cừ",
            overall_start="2026-12-12T08:00",
            overall_end="2026-12-12T11:00",
            field_evidence={
                "title": dup_title,
                "overall_start": "08:00 đến 11:00 ngày 12/12/2026",
                "location_text": "Hội trường I, cơ sở Nguyễn Văn Cừ",
            },
        )
    )
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: dup_title in r.user_content, dup_answer)
    dup_snap = SourceSnapshot(
        code="fit",
        name="Khoa Công nghệ Thông tin",
        listing_url="https://www.fit.hcmus.edu.vn/tin-tuc",
        checked_at=datetime(2026, 11, 27, 2, 0, tzinfo=UTC),
        links=(SourceLink(dup_url, dup_title),),
        error_vi=None,
    )

    def fetch_dup(_url: str) -> FetchResult:
        return FetchResult(
            status=FetchStatus.OK,
            text=dup_text,
            final_url=dup_url,
            published_date=None,
            error_code=None,
            error_vi=None,
        )

    assert (
        sources.auto_publish_new_links(
            session_factory, config=CONFIG, snapshots=[dup_snap], fetch=fetch_dup
        )
        == 0
    )
    with session_factory() as db:
        dup = db.scalar(select(Activity).where(Activity.title == dup_title))
    assert dup is not None and dup.status == ActivityStatus.PENDING_REVIEW
    assert dup.created_by is None
