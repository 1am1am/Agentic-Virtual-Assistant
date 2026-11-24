"""Unit tests for the ĐRL evaluation helpers (T3.6).

Owner: M3 | Layer: test
Rules: docs/modules/M03_AI_Quality_and_Safety.md §7; docs/modules/M05 §9. No LLM, database or
network.
"""

import doctest
from datetime import date
from pathlib import Path

import yaml

from app.contracts.drl import AwardOptionDTO
from app.contracts.enums import ConfidenceLevel, DRLBasis
from app.modules.quality import drl_eval
from app.modules.quality.drl_eval import (
    DrlCase,
    aggregate_drl,
    check_drl_thresholds,
    drl_cases,
    render_drl_report,
    score_drl,
)
from app.modules.quality.golden import GoldenItem, load_items

REGULATION_DIR = Path(__file__).resolve().parents[3] / "data" / "regulation"


def option(code: str | None, basis: DRLBasis = DRLBasis.ESTIMATED) -> AwardOptionDTO:
    return AwardOptionDTO(
        category_code=code,
        category_name=None,
        basis=basis,
        points_min=None,
        points_max=None,
        role_condition=None,
        combination_group=1,
        confidence=ConfidenceLevel.LOW,
        rule_code=None,
        citation=None,
        explanation="test",
        evidence_excerpt=None,
    )


def case(*codes: str) -> DrlCase:
    return DrlCase(
        item_id="G001", activity=0, title="Ngày hội việc làm", expected_codes=list(codes)
    )


def item(**activity: object) -> GoldenItem:
    return GoldenItem.model_validate(
        {
            "id": "G001",
            "source": {"type": "text", "collected_on": "2026-11-14"},
            "reference_date": "2026-11-14",
            "text": "Ngày hội việc làm, 08g00 thứ bảy 21/11/2026, sảnh nhà I.",
            "tags": [],
            "expected": {
                "is_activity": True,
                "activities": [
                    {"title": "Ngày hội việc làm", "null_fields": ["explicit_drl"], **activity},
                    {"title": "Hội thao", "null_fields": ["explicit_drl"]},
                ],
            },
        }
    )


def test_doctests_pass() -> None:
    failures, _ = doctest.testmod(drl_eval)
    assert failures == 0


def test_cases_are_the_labelled_activities_only() -> None:
    cases = drl_cases([item(expected_category_codes=["C3"])])
    assert [(c.item_id, c.activity, c.expected_codes) for c in cases] == [("G001", 0, ["C3"])]
    assert drl_cases([item()]) == []


def test_expected_category_present() -> None:
    score = score_drl(case("C3"), [option("C2"), option("C3")])
    assert score.contains_expected
    assert score.predicted_codes == ["C2", "C3"]
    assert score.extra_codes == ["C2"]


def test_every_expected_category_is_needed() -> None:
    assert not score_drl(case("C3", "C4"), [option("C3")]).contains_expected
    assert score_drl(case("C3", "C4"), [option("C4"), option("C3")]).contains_expected


def test_option_without_category_is_no_category() -> None:
    """Explicit "được cộng ĐRL" without a category, or the unknown option, names no category."""
    score = score_drl(case("C2"), [option(None, DRLBasis.EXPLICIT), option(None, DRLBasis.UNKNOWN)])
    assert score.predicted_codes == []
    assert not score.contains_expected


def test_aggregate_and_threshold() -> None:
    scores = [
        score_drl(case("C3"), [option("C3")]),
        score_drl(case("C3"), [option("C2")]),
        score_drl(case("C3"), []),
    ]
    metrics = aggregate_drl(scores)
    assert (metrics.category_present.numerator, metrics.category_present.denominator) == (1, 3)
    assert metrics.no_category.numerator == 1
    assert metrics.with_extra.numerator == 1
    [check] = check_drl_thresholds(metrics)
    assert (check.metric, check.kind, check.threshold) == ("category_present", "min", 0.7)
    assert check.passed is False


def test_no_cases_is_no_data() -> None:
    [check] = check_drl_thresholds(aggregate_drl([]))
    assert check.value is None and check.passed is None


def test_report_lists_threshold_and_activities() -> None:
    cases = [case("C3")]
    report = render_drl_report(
        run_date=date(2026, 11, 24),
        features_source="fake",
        regulation="TEST-FIXTURE",
        cases=cases,
        scores=[score_drl(cases[0], [option("C3")])],
    )
    assert "category_present" in report and "PASS" in report
    assert "| G001 | Ngày hội việc làm | C3 | C3 | yes |" in report


def test_golden_codes_exist_in_the_official_regulation() -> None:
    """Labels use the category codes of the official (non-test) regulation files."""
    official = set()
    for path in REGULATION_DIR.glob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not data.get("is_test_fixture", False):
            official |= {category["code"] for category in data["categories"]}
    assert official
    used = {code for c in drl_cases(load_items()) for code in c.expected_codes}
    assert used <= official, sorted(used - official)
