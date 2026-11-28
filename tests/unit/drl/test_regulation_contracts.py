"""M4 alias/claims behavior with the actual frozen DTOs, without monkeypatched types."""

import json
from pathlib import Path
from uuid import UUID

import pytest

from app.contracts.drl import CategoryDTO, RegulationDTO
from app.contracts.enums import ActivityField, TermScope, UncertaintyCode
from app.contracts.extraction import ExplicitDRLClaim
from app.modules.drl.regulation import check_explicit_claims, map_category_alias
from app.modules.drl.regulation_loader import read_regulation_file

FIXTURES = Path(__file__).with_name("fixtures")
CASES = json.loads((FIXTURES / "category_mentions.json").read_text(encoding="utf-8"))["cases"]


@pytest.fixture
def regulation() -> RegulationDTO:
    source = read_regulation_file(
        Path(__file__).resolve().parents[3] / "data/regulation/TEST_fixture.yaml"
    )
    return RegulationDTO(
        id=UUID(int=4),
        code=source.code,
        name=source.name,
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code=item.code, name=item.name, max_points=item.max_points, position=i)
            for i, item in enumerate(source.categories)
        ],
        rules=[],
        features=source.features,
    )


@pytest.mark.parametrize(("mention", "expected"), CASES)
def test_curated_category_mentions(
    regulation: RegulationDTO, mention: str | None, expected: str | None
) -> None:
    assert map_category_alias(regulation, mention) == expected


def test_resolution_rate_on_curated_mentions(regulation: RegulationDTO) -> None:
    positive = [(mention, code) for mention, code in CASES if code is not None]
    correct = sum(map_category_alias(regulation, mention) == code for mention, code in positive)
    assert correct / len(positive) >= 0.95


def test_ambiguous_names_are_not_guessed(regulation: RegulationDTO) -> None:
    first, second, *rest = regulation.categories
    duplicate = second.model_copy(update={"name": first.name})
    ambiguous = regulation.model_copy(update={"categories": [first, duplicate, *rest]})
    assert map_category_alias(ambiguous, first.name) is None


@pytest.mark.parametrize(
    ("category", "minimum", "maximum", "code"),
    [
        ("TC3", 20, 20, None),
        ("TC3", 18, 25, UncertaintyCode.POINTS_OVER_CATEGORY_MAX),
        ("C3", 25, None, UncertaintyCode.POINTS_OVER_CATEGORY_MAX),
        ("TC8", 5, 5, UncertaintyCode.CATEGORY_UNMAPPED),
        (None, None, None, UncertaintyCode.CATEGORY_UNMAPPED),
        ("C3", None, None, None),
    ],
)
def test_real_claim_and_uncertainty_types(
    regulation: RegulationDTO, category, minimum, maximum, code
) -> None:
    claim = ExplicitDRLClaim(
        category_text=category,
        points_text="TEST",
        points_min=minimum,
        points_max=maximum,
        applies_to_role=None,
        combination_hint=None,
        excerpt="TEST",
    )
    before = claim.model_dump()
    warnings = check_explicit_claims(regulation, [claim])
    assert claim.model_dump() == before
    if code is None:
        assert warnings == []
    else:
        assert len(warnings) == 1
        assert warnings[0].field == ActivityField.EXPLICIT_DRL
        assert warnings[0].code == code
        assert warnings[0].message_vi


def test_mentions_from_shared_activity_fixtures(
    regulation: RegulationDTO, fixture_activities
) -> None:
    expected = {"tiêu chí 1": "C1", "tiêu chí 2": "C2", "tiêu chí 3": "C3"}
    seen = 0
    for activity in fixture_activities.values():
        for claim in activity.explicit_drl:
            if claim.category_text in expected:
                assert (
                    map_category_alias(regulation, claim.category_text)
                    == expected[claim.category_text]
                )
                seen += 1
    assert seen >= 3
