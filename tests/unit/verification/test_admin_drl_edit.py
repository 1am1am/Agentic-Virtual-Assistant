"""Admin sets the ĐRL category and points of an activity, checked against the official regulation."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.contracts.drl import CategoryDTO, RegulationDTO
from app.contracts.enums import TermScope
from app.core.errors import ValidationError
from app.modules.drl import explicit
from app.modules.verification import admin_web


def regulation() -> RegulationDTO:
    maxima = {"C1": 20, "C2": 25, "C3": 20, "C4": 25, "C5": 10}
    return RegulationDTO(
        id=uuid4(),
        code="TEST-FIXTURE-0",
        name="Quy chế thử",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code=code, name=f"Nhóm {code}", max_points=points, position=index)
            for index, (code, points) in enumerate(maxima.items(), start=1)
        ],
        rules=[],
        features=[],
    )


EMPTY = dict.fromkeys(admin_web._DRL_KEYS, "")


def _claims(stored=EMPTY, reg=None, **values):
    sent = {f"drl_{key}": value for key, value in values.items()}
    return admin_web.validated_drl_claims(sent, stored, reg or regulation())


def test_not_sent_or_unchanged_means_no_change() -> None:
    assert admin_web.validated_drl_claims({}, EMPTY, regulation()) is None
    stored = {"drl_category": "C3", "drl_points_min": "5", "drl_points_max": "5"}
    assert _claims(stored, category="C3", points_min="5", points_max="5") is None


def test_single_value_becomes_a_fixed_claim_marked_as_admin() -> None:
    [claim] = _claims(category="C3", points_min="5", points_max="")
    assert (claim.category_text, claim.points_min, claim.points_max) == ("C3", 5.0, 5.0)
    assert claim.points_text == "5 điểm"
    assert claim.excerpt.startswith(admin_web.ADMIN_DRL_EXCERPT_PREFIX)


def test_range_with_decimal_comma() -> None:
    [claim] = _claims(category="C2", points_min="2,5", points_max="4")
    assert (claim.points_min, claim.points_max, claim.points_text) == (2.5, 4.0, "2.5–4 điểm")


def test_clearing_every_input_removes_the_claims() -> None:
    stored = {"drl_category": "C3", "drl_points_min": "5", "drl_points_max": "5"}
    assert _claims(stored, category="", points_min="", points_max="") == []


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"category": "C9", "points_min": "3"}, "Chọn nhóm ĐRL có trong quy chế"),
        ({"category": "C3", "points_min": ""}, "Nhập số điểm ĐRL"),
        ({"category": "C3", "points_min": "abc"}, "phải là một số"),
        ({"category": "C3", "points_min": "nan"}, "phải là một số"),
        ({"category": "C5", "points_min": "11"}, "từ 0 đến 10"),  # above the category cap
        ({"category": "C3", "points_min": "-1"}, "từ 0 đến 20"),
        ({"category": "C3", "points_min": "6", "points_max": "4"}, "không lớn hơn"),
        ({"category": "", "points_min": "4"}, "Chọn nhóm ĐRL"),
    ],
)
def test_values_outside_the_regulation_are_refused(values, message) -> None:
    with pytest.raises(ValidationError) as caught:
        _claims(**values)
    assert message in caught.value.message_vi


def test_no_active_regulation_refuses_new_points() -> None:
    with pytest.raises(ValidationError):
        admin_web.validated_drl_claims({"drl_category": "C3", "drl_points_min": "5"}, EMPTY, None)


def test_drl_module_explains_an_admin_claim_as_such() -> None:
    assert explicit.ADMIN_EXCERPT_PREFIX == admin_web.ADMIN_DRL_EXCERPT_PREFIX
    [claim] = _claims(category="C3", points_min="5")
    [option] = explicit.normalize_explicit_claims([claim], regulation())
    assert option.category_code == "C3"
    assert option.explanation == "C3 – Nhóm C3, 5 điểm (quản trị viên đặt)."
    assert "Thông báo ghi rõ" not in option.explanation
