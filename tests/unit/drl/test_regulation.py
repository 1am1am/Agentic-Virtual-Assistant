from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.contracts import common, enums
from app.modules.drl.regulation import check_explicit_claims, map_category_alias
from app.modules.drl.regulation_loader import RegulationFile, read_regulation_file

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "data" / "regulation" / "TEST_fixture.yaml"


@dataclass
class _Claim:
    category_text: str | None
    points_min: float | None
    points_max: float | None


@dataclass
class _UncertainField:
    field: str
    code: str
    message_vi: str


@pytest.fixture
def regulation() -> RegulationFile:
    return read_regulation_file(FIXTURE)


@pytest.fixture
def contract_types(monkeypatch: pytest.MonkeyPatch) -> None:
    # The shared contract files are scaffolds on main. Use real types once available.
    if not hasattr(common, "UncertainField"):
        monkeypatch.setattr(common, "UncertainField", _UncertainField, raising=False)
    if not hasattr(enums, "ActivityField"):
        monkeypatch.setattr(
            enums,
            "ActivityField",
            SimpleNamespace(EXPLICIT_DRL="explicit_drl"),
            raising=False,
        )
    if not hasattr(enums, "UncertaintyCode"):
        monkeypatch.setattr(
            enums,
            "UncertaintyCode",
            SimpleNamespace(
                CATEGORY_UNMAPPED="category_unmapped",
                POINTS_OVER_CATEGORY_MAX="points_over_category_max",
            ),
            raising=False,
        )


@pytest.mark.parametrize(
    ("mention", "points_min", "points_max", "category", "warning", "message"),
    [
        pytest.param("Tiêu chí III", 20, 20, "C3", None, "", id="at-cap"),
        pytest.param(
            "TC3",
            18,
            25,
            "C3",
            "points_over_category_max",
            "vượt trần 20 điểm của nhóm C3",
            id="above-cap",
        ),
        pytest.param(
            "Tiêu chí 8",
            20,
            20,
            None,
            "category_unmapped",
            "Chưa nhận diện được nhóm",
            id="unknown-category",
        ),
    ],
)
def test_three_claim_cases(
    regulation: RegulationFile,
    contract_types: None,
    mention: str,
    points_min: float,
    points_max: float,
    category: str | None,
    warning: str | None,
    message: str,
) -> None:
    claim = _Claim(mention, points_min, points_max)
    assert map_category_alias(regulation, mention) == category

    warnings = check_explicit_claims(regulation, [claim])
    if warning is None:
        assert warnings == []
    else:
        assert len(warnings) == 1
        assert warnings[0].field == "explicit_drl"
        assert warnings[0].code == warning
        assert message in warnings[0].message_vi


@pytest.mark.parametrize("mention", ["Mục 3", "  TC III ", "Tiêu chii 3", "C3"])
def test_common_category_mentions(regulation: RegulationFile, mention: str) -> None:
    assert map_category_alias(regulation, mention) == "C3"


def test_checks_minimum_when_maximum_is_missing(
    regulation: RegulationFile, contract_types: None
) -> None:
    (warning,) = check_explicit_claims(regulation, [_Claim("C3", 25, None)])
    assert warning.code == "points_over_category_max"
