"""Unit tests for the extraction evaluation helpers (T3.2).

Owner: M3 | Layer: test
Rules: docs/modules/M03_AI_Quality_and_Safety.md §5, §7; spec §6.8.2. No LLM, database or network.
"""

import doctest
import hashlib
from datetime import date
from uuid import UUID

from app.contracts.enums import ExtractionStatus, FetchStatus, InputType, RawStatus
from app.contracts.extraction import ExtractionResult
from app.modules.quality import extraction_eval
from app.modules.quality.extraction_eval import (
    ExtractionRun,
    golden_raw,
    render_extraction_report,
    score_runs,
)
from app.modules.quality.golden import GoldenItem

ITEM = GoldenItem.model_validate(
    {
        "id": "G007",
        "source": {"type": "url", "url": "https://example.edu.vn/a", "collected_on": "2026-11-19"},
        "reference_date": "2026-11-14",
        "text": "Hội thảo giới thiệu doanh nghiệp, 08g00 thứ bảy 21/11/2026, Giảng đường 1. Cộng ĐRL.",
        "tags": ["explicit_drl"],
        "expected": {
            "is_activity": True,
            "activities": [
                {
                    "title": "Hội thảo giới thiệu doanh nghiệp",
                    "start_date": "2026-11-21",
                    "start_time": "08:00",
                    "explicit_drl": [
                        {"category_text": None, "points_min": None, "points_max": None}
                    ],
                }
            ],
        },
    }
)
NON_ACTIVITY = GoldenItem.model_validate(
    {
        "id": "G033",
        "source": {"type": "text", "collected_on": "2026-11-19"},
        "reference_date": "2023-12-26",
        "text": "Sinh viên lớp 22HCB xem thời khóa biểu HK4 trong file đính kèm.",
        "tags": ["non_activity"],
        "expected": {"is_activity": False, "activities": []},
    }
)


def result(item: GoldenItem, *, is_activity: bool, status: ExtractionStatus) -> ExtractionResult:
    return ExtractionResult(
        raw_announcement_id=golden_raw(item).id,
        extraction_run_id=None,
        prompt_version="extraction/v1",
        status=status,
        is_activity=is_activity,
        detection_reason=None,
        activities=[],
    )


def test_doctests_pass() -> None:
    failures, _ = doctest.testmod(extraction_eval)
    assert failures == 0


def test_golden_raw_is_a_text_submission_with_no_submitter() -> None:
    raw = golden_raw(ITEM)
    assert raw.raw_text == ITEM.text
    assert raw.reference_date == date(2026, 11, 14)
    assert raw.submitted_by is None  # no user data in an evaluation (IO-10)
    assert (raw.input_type, raw.fetch_status, raw.status) == (
        InputType.TEXT,
        FetchStatus.NOT_APPLICABLE,
        RawStatus.PROCESSING,
    )
    assert raw.content_hash == hashlib.sha256(ITEM.text.encode("utf-8")).hexdigest()


def test_golden_raw_id_is_stable_per_item() -> None:
    assert golden_raw(ITEM).id == golden_raw(ITEM).id
    assert golden_raw(ITEM).id != golden_raw(NON_ACTIVITY).id
    assert isinstance(golden_raw(ITEM).id, UUID)


def test_score_runs_pairs_results_with_their_items() -> None:
    runs = [
        ExtractionRun(
            item_id="G033",
            result=result(NON_ACTIVITY, is_activity=False, status=ExtractionStatus.NOT_ACTIVITY),
        ),
        ExtractionRun(
            item_id="G007", result=result(ITEM, is_activity=False, status=ExtractionStatus.FAILED)
        ),
    ]
    scores = score_runs({"G007": ITEM, "G033": NON_ACTIVITY}, runs)
    assert [s.item_id for s in scores] == ["G033", "G007"]
    assert scores[1].expected_is_activity and not scores[1].predicted_is_activity


def test_report_states_mode_failures_and_thresholds() -> None:
    runs = [
        ExtractionRun(
            item_id="G007", result=result(ITEM, is_activity=False, status=ExtractionStatus.FAILED)
        ),
        ExtractionRun(
            item_id="G033",
            result=result(NON_ACTIVITY, is_activity=False, status=ExtractionStatus.NOT_ACTIVITY),
        ),
    ]
    scores = score_runs({"G007": ITEM, "G033": NON_ACTIVITY}, runs)
    report = render_extraction_report(
        run_date=date(2026, 11, 23),
        prompt_version="extraction/v1",
        llm_mode="replay",
        model="gemini-test",
        regulation="TEST-FIXTURE",
        runs=runs,
        scores=scores,
    )
    assert "extraction/v1" in report and "replay" in report and "TEST-FIXTURE" in report
    assert "1 item(s) got no answer" in report  # FAILED = gateway gave no answer
    assert "detection_recall" in report
    assert "| G007 |" in report  # per-item table
