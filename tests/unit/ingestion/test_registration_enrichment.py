"""Unit and pipeline tests for read-only registration-link first-page enrichment."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.contracts.enums import ExtractionStatus, FetchStatus, InputType, RawStatus
from app.contracts.extraction import ExtractionResult
from app.contracts.ingestion import FetchResult, RawAnnouncementDTO
from app.models.ingestion import RawAnnouncement
from app.modules.ingestion import pipeline as _pipeline
from app.modules.ingestion.content import compute_content_hash, load_ingestion_config
from app.modules.ingestion.registration_enrichment import (
    ENRICHMENT_HEADER,
    enrich_text_with_registration_page,
    find_registration_urls,
)


def _ok_fetch(
    text: str, final_url: str = "https://docs.google.com/forms/d/e/real/viewform"
) -> FetchResult:
    return FetchResult(
        status=FetchStatus.OK,
        text=text,
        final_url=final_url,
        published_date=None,
        error_code=None,
        error_vi=None,
    )


def _failed_fetch(status: FetchStatus = FetchStatus.FAILED) -> FetchResult:
    return FetchResult(
        status=status,
        text=None,
        final_url=None,
        published_date=None,
        error_code=status.name,
        error_vi="Không đọc được.",
    )


def test_find_registration_urls_prioritizes_labeled_and_preferred_and_skips_exclusions() -> None:
    cfg = load_ingestion_config()
    text = (
        "Xem kết quả đăng ký tại: https://forms.gle/result999\n"
        "Ảnh poster: https://example.com/poster.png\n"
        "Bảng điểm: https://docs.google.com/spreadsheets/d/123/edit\n"
        "Fanpage: https://www.facebook.com/fit.hcmus\n"
        "Link chính thức (mời tham gia): https://forms.gle/abc123.\n"
        "Đăng ký tham dự tại đây: https://fit.hcmus.edu.vn/su-kien-dk\n"
    )
    # Labeled URL on custom host beats unlabeled preferred host; max_links=1 picks the labeled one.
    assert find_registration_urls(text, cfg=cfg) == ["https://fit.hcmus.edu.vn/su-kien-dk"]

    # Without the labeled custom URL, the unlabeled public Google Form is chosen (not result999).
    text_form_only = (
        "Xem kết quả đăng ký tại: https://forms.gle/result999\n"
        "Tham gia ngay tại https://forms.gle/abc123)\n"
    )
    assert find_registration_urls(text_form_only, cfg=cfg) == ["https://forms.gle/abc123"]


def test_find_registration_urls_supports_bare_shortlinks_and_skips_source_url() -> None:
    cfg = load_ingestion_config()
    text = (
        "Bài gốc: https://fit.hcmus.edu.vn/tin-tuc/d/hoi-thao\n"
        "Link đăng ký: bit.ly/DEBUGCuoiKy_Dot1\n"
    )
    assert find_registration_urls(
        text, source_url="https://fit.hcmus.edu.vn/tin-tuc/d/hoi-thao", cfg=cfg
    ) == ["https://bit.ly/DEBUGCuoiKy_Dot1"]

    # Source URL itself is never re-fetched even if labeled.
    assert (
        find_registration_urls(
            "Đăng ký tại: https://fit.hcmus.edu.vn/tin-tuc/d/hoi-thao",
            source_url="https://fit.hcmus.edu.vn/tin-tuc/d/hoi-thao",
            cfg=cfg,
        )
        == []
    )


def test_enrich_text_with_registration_page_appends_bounded_content_without_final_url() -> None:
    original = "MỞ ĐƠN XUÂN TÌNH NGUYỆN\nLink đăng ký: https://forms.gle/2qD7zTUBgTZHM9wU6"
    form_text = "Thời gian: Ngày 07/01/2027 - 09/01/2027.\nĐịa điểm: Xã Nhuận Đức.\n" + ("A" * 3000)
    calls: list[str] = []

    def fake_fetch(url: str) -> FetchResult:
        calls.append(url)
        return _ok_fetch(form_text, final_url="https://docs.google.com/forms/d/e/resolved-url")

    enriched = enrich_text_with_registration_page(original, fetch_fn=fake_fetch)
    assert calls == ["https://forms.gle/2qD7zTUBgTZHM9wU6"]
    assert enriched.startswith(original)
    assert ENRICHMENT_HEADER in enriched
    assert "07/01/2027 - 09/01/2027" in enriched
    assert "resolved-url" not in enriched
    appended_body = enriched.split(ENRICHMENT_HEADER + "\n", 1)[1]
    assert len(appended_body) <= 2500

    # Idempotent: calling again does not fetch again.
    assert enrich_text_with_registration_page(enriched, fetch_fn=fake_fetch) == enriched
    assert len(calls) == 1


@pytest.mark.parametrize(
    "fetch_impl",
    [
        lambda _url: _failed_fetch(FetchStatus.FAILED),
        lambda _url: _failed_fetch(FetchStatus.BLOCKED),
        lambda _url: (_ for _ in ()).throw(RuntimeError("network timeout")),
    ],
)
def test_enrich_text_gracefully_ignores_failures(fetch_impl) -> None:
    original = "Link đăng ký: https://forms.gle/private401"
    assert enrich_text_with_registration_page(original, fetch_fn=fetch_impl) == original


class _FakeSession:
    def __init__(self, row: RawAnnouncement) -> None:
        self.row = row

    def scalars(self, _stmt):
        row = self.row

        class _Res:
            def first(self_inner):
                return row

        return _Res()

    def flush(self) -> None:
        return None


@pytest.mark.parametrize("submitted_by", [None, uuid4()])
def test_pipeline_enriches_both_auto_crawl_and_student_submissions_without_mutating_db_row(
    monkeypatch: pytest.MonkeyPatch, submitted_by: UUID | None
) -> None:
    raw_text = "CLB Kỹ năng mở đơn Xuân Tình Nguyện. Đăng ký: https://forms.gle/2qD7zTUBgTZHM9wU6"
    content_hash = compute_content_hash(raw_text)
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    row = RawAnnouncement(
        id=uuid4(),
        submitted_by=submitted_by,
        input_type=InputType.TEXT.value,
        source="facebook" if submitted_by is None else None,
        url="https://www.facebook.com/clb/posts/123" if submitted_by is None else None,
        raw_text=raw_text,
        content_hash=content_hash,
        reference_date=now.date(),
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        status=RawStatus.RECEIVED.value,
        created_at=now,
    )
    seen_texts: list[str] = []

    def fake_extract(_db, dto: RawAnnouncementDTO) -> ExtractionResult:
        seen_texts.append(dto.raw_text or "")
        return ExtractionResult(
            raw_announcement_id=dto.id,
            extraction_run_id=None,
            prompt_version="test/v1",
            status=ExtractionStatus.NOT_ACTIVITY,
            is_activity=False,
            detection_reason="Test",
            activities=[],
        )

    monkeypatch.setattr(_pipeline, "_extract_fn_override", fake_extract)
    monkeypatch.setattr(
        _pipeline,
        "_registration_fetch_fn_override",
        lambda _url: _ok_fetch("Thời gian diễn ra: 07/01/2027 tại Xã Nhuận Đức."),
    )

    _pipeline.process_raw_announcement_in_session(_FakeSession(row), row.id)

    assert len(seen_texts) == 1
    assert ENRICHMENT_HEADER in seen_texts[0]
    assert "07/01/2027 tại Xã Nhuận Đức" in seen_texts[0]
    # Original raw_text and content_hash in DB stay completely unchanged.
    assert row.raw_text == raw_text
    assert row.content_hash == content_hash


def test_pipeline_skips_registration_fetch_in_fake_llm_mode_without_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_text = "Thông báo. Đăng ký: https://forms.gle/2qD7zTUBgTZHM9wU6"
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    row = RawAnnouncement(
        id=uuid4(),
        submitted_by=None,
        input_type=InputType.TEXT.value,
        raw_text=raw_text,
        content_hash=compute_content_hash(raw_text),
        reference_date=now.date(),
        fetch_status=FetchStatus.NOT_APPLICABLE.value,
        status=RawStatus.RECEIVED.value,
        created_at=now,
    )
    called: list[str] = []
    monkeypatch.setattr(
        _pipeline,
        "get_settings",
        lambda: SimpleNamespace(llm_mode="fake", jev_canary_prompt_version=lambda _u: None),
    )
    monkeypatch.setattr(_pipeline, "_registration_fetch_fn_override", None)
    monkeypatch.setattr(
        _pipeline._reg_enrichment._fetcher,
        "fetch_url",
        lambda url: called.append(url) or _ok_fetch("unreachable"),
    )
    monkeypatch.setattr(
        _pipeline,
        "_extract_fn_override",
        lambda _db, dto: ExtractionResult(
            raw_announcement_id=dto.id,
            extraction_run_id=None,
            prompt_version="test/v1",
            status=ExtractionStatus.NOT_ACTIVITY,
            is_activity=False,
            detection_reason="Test",
            activities=[],
        ),
    )

    _pipeline.process_raw_announcement_in_session(_FakeSession(row), row.id)
    assert called == []
