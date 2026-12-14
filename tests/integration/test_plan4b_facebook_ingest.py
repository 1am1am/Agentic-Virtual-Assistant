"""Plan 4B on a throwaway PostgreSQL: crawler webhook, idempotency, queue claims and processing.

Owner: M9 | Layer: test
Covers the Plan 4B Definition of Done that code can check: wrong HMAC -> 401, the same post twice ->
one row, a body over 4 MB -> refused, two overlapping runs never take the same post, images deleted
after transcription, and a post ends as a `pending_review` activity (per_source_mode facebook).
The image transcription is a fake (no Gemini); extraction uses the fake LLM.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.enums import ActivityStatus, LLMPurpose, PipelineOutcomeKind, RawStatus
from app.core import timeutil
from app.llm.fake import FakeLLM
from app.main import create_app
from app.models.catalog import Activity
from app.models.ingestion import RawAnnouncement, RawMedia
from app.modules.drl import handlers as drl_handlers
from app.modules.drl import regulation as regulation_service
from app.modules.ingestion import facebook as fb
from app.modules.ingestion import service as ingestion_service
from app.modules.tracker import handlers as tracker_handlers
from app.modules.verification import handlers as verification_handlers

SECRET = "w" * 48
PATH = "/internal/ingest/facebook"
TEST_REGULATION = Path(__file__).resolve().parents[2] / "data/regulation/TEST_fixture.yaml"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 20
TITLE = "Ngày hội Tuyển dụng Thử nghiệm KHTN"
POSTER_TEXT = f"{TITLE}\nThời gian: 08:00 ngày 20/12/2026\nĐịa điểm: Sảnh nhà E, 227 Nguyễn Văn Cừ"

EXTRACTION_ANSWER = {
    "is_activity": True,
    "detection_reason": "Thông báo hoạt động.",
    "activities": [
        {
            "title": TITLE,
            "summary": None,
            "organizer": "Ban Sinh viên",
            "format": "offline",
            "location_text": "Sảnh nhà E, 227 Nguyễn Văn Cừ",
            "campus_hint": "Nguyễn Văn Cừ",
            "online_platform": None,
            "overall_start": "2026-12-20T08:00",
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
            "activity_tags": ["career"],
            "is_past_event": False,
            "is_cancellation_notice": False,
            "notice": {
                "kind": "none",
                "original_start": None,
                "original_end": None,
                "evidence": None,
            },
            "ambiguities": [],
            "field_evidence": {
                "title": TITLE,
                "overall_start": "08:00 ngày 20/12/2026",
                "location_text": "Sảnh nhà E, 227 Nguyễn Văn Cừ",
            },
        }
    ],
}
TAGGER_ANSWER = {"evidence": ["Ngày hội"], "features": [], "organizer_level": "faculty"}


def meta_for(post_id: str, *, images: list[bytes] | None = None, text: str = "") -> dict[str, Any]:
    files = [JPEG] if images is None else images
    return {
        "source": "facebook",
        "page_id": "sab.ctda",
        "page_name": "Ban Sinh viên",
        "post_id": post_id,
        "post_url": f"https://www.facebook.com/sab.ctda/posts/{post_id}",
        "posted_at": "2026-12-07T20:00:00+07:00",
        "text": text,
        "images": [
            {"part": f"image{i}", "sha256": hashlib.sha256(d).hexdigest(), "mime": "image/jpeg"}
            for i, d in enumerate(files)
        ],
        "crawled_at": "2026-12-08T08:00:00+07:00",
    }


def encode(meta: dict[str, Any], files: list[bytes]) -> tuple[bytes, dict[str, str]]:
    """A signed request exactly like `workers/facebook_crawler/sender.py`."""
    dash = b"--cq-boundary"
    chunks = [
        dash,
        b'Content-Disposition: form-data; name="meta"',
        b"Content-Type: application/json; charset=utf-8",
        b"",
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
    ]
    for i, data in enumerate(files):
        chunks += [
            dash,
            f'Content-Disposition: form-data; name="image{i}"; filename="image{i}.jpg"'.encode(),
            b"Content-Type: image/jpeg",
            b"",
            data,
        ]
    body = b"\r\n".join([*chunks, dash + b"--", b""])
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {
        "Content-Type": "multipart/form-data; boundary=cq-boundary",
        "X-Signature": signature,
    }


@pytest.fixture
def fb_app(app: FastAPI, app_settings: Settings) -> FastAPI:
    """The real app with the webhook mounted (the `app` fixture already patched the session)."""
    return create_app(app_settings.model_copy(update={"ingest_webhook_secret": SecretStr(SECRET)}))


@pytest.fixture
def queue_env(
    app: FastAPI,  # create_app() binds the catalog runtime (M1)
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: None,
    freeze_now: Callable[..., datetime],
) -> Iterator[None]:
    for module in (drl_handlers, verification_handlers, tracker_handlers):
        monkeypatch.setattr(module, "get_session_factory", lambda: session_factory)
    freeze_now("2026-12-08T09:00:00+07:00")
    with session_factory() as db:
        regulation_service.load_regulation_file(db, TEST_REGULATION, activate=True, approved_by="")
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: TITLE in r.user_content, EXTRACTION_ANSWER)
    FakeLLM.register(LLMPurpose.DRL_TAGGER, None, TAGGER_ANSWER)
    yield


def count(session_factory: sessionmaker[Session], model: type) -> int:
    with session_factory() as db:
        return int(db.scalar(select(func.count()).select_from(model)) or 0)


def import_post(session_factory: sessionmaker[Session], post_id: str, **kw: Any) -> Any:
    meta = meta_for(post_id, **kw)
    files = kw.get("images", [JPEG])
    with session_factory() as db:
        raw_id, created = ingestion_service.import_facebook_post(db, meta, files)
    assert created
    return raw_id


# --- webhook ---------------------------------------------------------------------------------------


def test_webhook_checks_signature_size_and_is_idempotent(
    fb_app: FastAPI, session_factory: sessionmaker[Session]
) -> None:
    client = TestClient(fb_app, raise_server_exceptions=False)
    body, headers = encode(meta_for("p1"), [JPEG])

    wrong = dict(headers, **{"X-Signature": "sha256=" + "0" * 64})
    assert client.post(PATH, content=body, headers=wrong).status_code == 401
    unsigned = {k: v for k, v in headers.items() if k != "X-Signature"}
    assert client.post(PATH, content=body, headers=unsigned).status_code == 401
    assert count(session_factory, RawAnnouncement) == 0

    first = client.post(PATH, content=body, headers=headers)
    assert first.status_code == 202 and first.json()["status"] == "queued"
    again = client.post(PATH, content=body, headers=headers)
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert again.json()["raw_announcement_id"] == first.json()["raw_announcement_id"]
    assert count(session_factory, RawAnnouncement) == 1
    assert count(session_factory, RawMedia) == 1

    with session_factory() as db:
        row = db.scalars(select(RawAnnouncement)).one()
    assert (row.source, row.source_post_id, row.source_page_id) == ("facebook", "p1", "sab.ctda")
    assert row.status == RawStatus.RECEIVED.value and row.submitted_by is None

    huge = b"x" * (fb.MAX_BODY_BYTES + 1)
    big = client.post(PATH, content=huge, headers=headers)
    assert big.status_code == 413
    broken_body, broken_headers = encode({"source": "facebook"}, [])
    assert client.post(PATH, content=broken_body, headers=broken_headers).status_code == 400
    assert count(session_factory, RawAnnouncement) == 1


def test_webhook_is_not_mounted_without_a_secret_and_needs_no_csrf_with_one(
    app: FastAPI, fb_app: FastAPI
) -> None:
    body, headers = encode(meta_for("p2"), [JPEG])
    assert TestClient(app).post(PATH, content=body, headers=headers).status_code == 404
    # No session cookie and no CSRF token: the HMAC alone authenticates the worker.
    assert TestClient(fb_app).post(PATH, content=body, headers=headers).status_code == 202


# --- queue -----------------------------------------------------------------------------------------


def test_two_overlapping_runs_never_claim_the_same_post(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    first = import_post(session_factory, "c1")
    second = import_post(session_factory, "c2")
    run_a, run_b = session_factory(), session_factory()
    try:
        claimed_a = fb.claim_next(run_a, timeutil.now())  # lock held: not committed yet
        claimed_b = fb.claim_next(run_b, timeutil.now())
        run_a.commit()
        run_b.commit()
    finally:
        run_a.close()
        run_b.close()
    assert {claimed_a, claimed_b} == {first, second}
    with session_factory() as db:
        assert fb.claim_next(db, timeutil.now()) is None  # nothing left to take
        rows = db.scalars(select(RawAnnouncement)).all()
    assert {r.status for r in rows} == {RawStatus.PROCESSING.value}
    assert {r.attempts for r in rows} == {1}


def test_a_post_auto_publishes_when_confident_and_its_images_are_deleted(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    raw_id = import_post(session_factory, "q1", text="Mời các bạn tham gia!")
    seen: list[list[tuple[bytes, str]]] = []

    def transcribe(images: list[tuple[bytes, str]]) -> str:
        seen.append(images)
        return POSTER_TEXT

    finished = fb.process_ingest_queue(session_factory, transcribe=transcribe)
    assert finished == 1
    assert seen == [[(JPEG, "image/jpeg")]]
    assert count(session_factory, RawMedia) == 0

    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None
        assert row.status == RawStatus.DONE.value and row.claimed_at is None
        assert row.raw_text is not None
        assert row.raw_text.startswith("Mời các bạn tham gia!") and TITLE in row.raw_text
        kinds = [o["kind"] for o in row.outcome]
        activity = db.scalars(select(Activity).where(Activity.title == TITLE)).one()
    assert kinds == [PipelineOutcomeKind.CREATED_PUBLISHED.value]
    # Facebook follows the same auto-publish rules as /sources when no per_source_mode override is set.
    assert activity.status == ActivityStatus.PUBLISHED.value
    assert activity.created_by is None

    # A finished post is never processed again.
    assert fb.process_ingest_queue(session_factory, transcribe=transcribe) == 0
    assert len(seen) == 1


def test_transient_failures_retry_then_fail_and_always_drop_the_images(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    raw_id = import_post(session_factory, "r1")

    def busy(images: list[tuple[bytes, str]]) -> str:
        raise TimeoutError("LLM busy")

    config = fb.QueueConfig(max_attempts=3)
    for attempt in (1, 2):
        assert fb.process_ingest_queue(session_factory, transcribe=busy, config=config) == 0
        with session_factory() as db:
            row = db.get(RawAnnouncement, raw_id)
            assert row is not None
            assert (row.status, row.attempts) == (RawStatus.RECEIVED.value, attempt)
        assert count(session_factory, RawMedia) == 1  # kept for the next attempt
    fb.process_ingest_queue(session_factory, transcribe=busy, config=config)
    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None
        assert (row.status, row.attempts) == (RawStatus.FAILED.value, 3)
        assert row.outcome[0]["message_vi"] == fb.FAILED_ATTEMPTS_VI
    assert count(session_factory, RawMedia) == 0


def test_a_post_without_enough_text_fails_at_once(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    raw_id = import_post(session_factory, "t1", text="Hi")
    assert fb.process_ingest_queue(session_factory, transcribe=lambda images: None) == 1
    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None and row.status == RawStatus.FAILED.value
        assert row.outcome[0]["message_vi"] == fb.FAILED_TOO_SHORT_VI
    assert count(session_factory, RawMedia) == 0


def test_a_stuck_post_goes_back_to_the_queue(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    raw_id = import_post(session_factory, "s1")
    with session_factory() as db:
        assert fb.claim_next(db, timeutil.now()) == raw_id
        db.commit()
    config = fb.QueueConfig()
    with session_factory() as db:  # claimed 5 minutes ago: another run may still be working
        assert fb.reclaim_stuck(db, timeutil.now() + timedelta(minutes=5), config) == 0
    with session_factory() as db:  # 11 minutes: that run was killed
        assert fb.reclaim_stuck(db, timeutil.now() + timedelta(minutes=11), config) == 1
        db.commit()
    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None
        assert (row.status, row.claimed_at, row.attempts) == (RawStatus.RECEIVED.value, None, 1)


def test_time_budget_stops_taking_new_posts(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    for post_id in ("b1", "b2", "b3"):
        import_post(session_factory, post_id, text=POSTER_TEXT, images=[])
    ticks = iter([0.0, 0.0, 100.0])  # start, first check, second check (over 90 s)
    finished = fb.process_ingest_queue(
        session_factory, transcribe=lambda images: None, clock=lambda: next(ticks)
    )
    assert finished == 1
    with session_factory() as db:
        waiting = db.scalars(
            select(RawAnnouncement).where(RawAnnouncement.status == RawStatus.RECEIVED.value)
        ).all()
    assert len(waiting) == 2


def test_a_low_confidence_activity_is_routed_to_admin_review(
    queue_env: None, session_factory: sessionmaker[Session]
) -> None:
    """No start date and no registration deadline = low confidence: queued for admin review."""
    vague_title = "Chương trình giao lưu chưa rõ thời gian"
    vague = json.loads(json.dumps(EXTRACTION_ANSWER))
    vague["activities"][0].update(
        title=vague_title, overall_start=None, location_text=None, campus_hint=None
    )
    vague["activities"][0]["field_evidence"] = {
        "title": vague_title,
        "overall_start": None,
        "location_text": None,
    }
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: vague_title in r.user_content, vague)
    raw_id = import_post(
        session_factory, "low1", text=f"{vague_title}. Mời các bạn theo dõi trang."
    )

    assert fb.process_ingest_queue(session_factory, transcribe=lambda images: None) == 1

    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None and row.status == RawStatus.DONE.value
        assert [o["kind"] for o in row.outcome] == [PipelineOutcomeKind.PENDING_REVIEW.value]
        act = db.scalars(select(Activity).where(Activity.title == vague_title)).one()
        assert act.status == ActivityStatus.PENDING_REVIEW.value
        assert act.created_by is None
    assert count(session_factory, RawMedia) == 0


def test_admin_crawler_page_lists_published_and_pending_crawled_activities(
    queue_env: None,
    session_factory: sessionmaker[Session],
    make_user: Callable[..., Any],
    login_as: Callable[[str], TestClient],
) -> None:
    """/admin/crawler lists both confident auto-published posts and low-confidence queued posts."""
    vague_title = "Buổi gặp mặt chưa có lịch cụ thể"
    vague = json.loads(json.dumps(EXTRACTION_ANSWER))
    vague["activities"][0].update(
        title=vague_title, overall_start=None, location_text=None, campus_hint=None
    )
    vague["activities"][0]["field_evidence"] = {
        "title": vague_title,
        "overall_start": None,
        "location_text": None,
    }
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: vague_title in r.user_content, vague)
    import_post(session_factory, "page1", text="Mời các bạn tham gia!")
    import_post(session_factory, "page2", text=f"{vague_title}. Theo dõi trang để biết thêm.")
    transcriber = {"page1": POSTER_TEXT}

    def transcribe(images: list[tuple[bytes, str]]) -> str | None:
        return transcriber.pop("page1", None)

    assert fb.process_ingest_queue(session_factory, transcribe=transcribe) == 2

    make_user("crawler-admin@hcmus.edu.vn", role="admin")
    make_user("crawler-sv@hcmus.edu.vn")
    assert login_as("crawler-sv@hcmus.edu.vn").get("/admin/crawler").status_code == 403
    page = login_as("crawler-admin@hcmus.edu.vn").get("/admin/crawler")
    assert page.status_code == 200
    assert TITLE in page.text and "Đã công bố" in page.text and "sab.ctda" in page.text
    assert vague_title in page.text and "Chờ duyệt" in page.text
    # The fanpages have their own page now (2026-12-14).
    assert 'href="/admin/crawler/fanpages"' in page.text
    assert 'action="/admin/crawler/pages"' not in page.text


def test_facebook_possible_duplicate_routes_to_pending_review(
    queue_env: None, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace as dc_replace
    from types import SimpleNamespace

    from app.modules.catalog import service as catalog_service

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
    import_post(session_factory, "dup1", text="Mời các bạn tham gia!")
    assert fb.process_ingest_queue(session_factory, transcribe=lambda _imgs: POSTER_TEXT) == 1

    follow_up_title = f"{TITLE} (Nhắc lịch)"
    follow_up = json.loads(json.dumps(EXTRACTION_ANSWER))
    follow_up["activities"][0].update(
        title=follow_up_title,
        overall_start="2026-12-22T08:00",
    )
    follow_up["activities"][0]["field_evidence"] = {
        "title": follow_up_title,
        "overall_start": "08:00 ngày 22/12/2026",
        "location_text": "Sảnh nhà E, 227 Nguyễn Văn Cừ",
    }
    FakeLLM.register(LLMPurpose.EXTRACTION, lambda r: follow_up_title in r.user_content, follow_up)
    raw_id2 = import_post(
        session_factory,
        "dup2",
        text=f"{follow_up_title}. Thời gian: 08:00 ngày 22/12/2026 tại Sảnh nhà E, 227 Nguyễn Văn Cừ.",
        images=[],
    )

    assert fb.process_ingest_queue(session_factory, transcribe=lambda _imgs: None) == 1
    with session_factory() as db:
        row2 = db.get(RawAnnouncement, raw_id2)
        assert row2 is not None and row2.status == RawStatus.DONE.value
        assert [o["kind"] for o in row2.outcome] == [PipelineOutcomeKind.PENDING_REVIEW.value]
        act2 = db.scalars(select(Activity).where(Activity.title == follow_up_title)).one()
        assert act2.status == ActivityStatus.PENDING_REVIEW.value
        assert act2.created_by is None


def test_facebook_per_source_mode_override_still_holds_when_configured(
    queue_env: None, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.moderation import service as moderation_service
    from app.modules.moderation.policy import ModerationPolicy

    monkeypatch.setattr(
        moderation_service,
        "load_moderation_policy",
        lambda path=None: ModerationPolicy(
            mode="admin_review", per_source_mode={"facebook": "admin_review"}
        ),
    )
    raw_id = import_post(session_factory, "hold1", text="Mời các bạn tham gia!")
    assert fb.process_ingest_queue(session_factory, transcribe=lambda _imgs: POSTER_TEXT) == 1
    with session_factory() as db:
        row = db.get(RawAnnouncement, raw_id)
        assert row is not None and [o["kind"] for o in row.outcome] == [
            PipelineOutcomeKind.PENDING_REVIEW.value
        ]
        act = db.scalars(select(Activity).where(Activity.title == TITLE)).one()
        assert act.status == ActivityStatus.PENDING_REVIEW.value
