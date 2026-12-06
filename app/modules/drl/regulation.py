"""Recognize regulation categories and check points stated in announcements.

Owner: M4 | Layer: L1
Public entry file: other modules may import ONLY this file of the package.
Contract: docs/03 §4.6
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from app.contracts import common, enums
from app.modules.drl.regulation_loader import (
    _normalize_alias,
    activate_version,
    get_active_regulation,
    get_regulation,
    list_category_refs,
    load_regulation_file,
)
from app.modules.drl.retrieval import retrieve_rule_passages

if TYPE_CHECKING:
    from app.contracts.common import UncertainField
    from app.contracts.drl import RegulationDTO
    from app.contracts.extraction import ExplicitDRLClaim

_ALIAS_MATCH_THRESHOLD = 0.90

__all__ = [
    "activate_version",
    "get_active_regulation",
    "get_regulation",
    "list_category_refs",
    "load_regulation_file",
    "map_category_alias",
    "check_explicit_claims",
    "retrieve_rule_passages",
]


def _without_accents(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", text) if not unicodedata.combining(char)
    ).replace("đ", "d")


def map_category_alias(regulation: RegulationDTO, text: str | None) -> str | None:
    """[pure] Resolve names such as "Tiêu chí III" or "TC3" to category C3."""
    if text is None or not (query := _normalize_alias(text)):
        return None

    names: list[tuple[str, str]] = []
    for category in regulation.categories:
        options = [category.code, category.name]
        match = re.fullmatch(r"C([0-9]+)", category.code)
        if match:
            number = match[1]
            options.extend((f"tiêu chí {number}", f"mục {number}"))
        names.extend((_normalize_alias(option), category.code) for option in options)

    exact = {code for alias, code in names if query == alias}
    if exact:
        return next(iter(exact)) if len(exact) == 1 else None

    # A typo may change a name, but a different number can mean a different category.
    numbers = re.findall(r"[0-9]+", query)
    query = _without_accents(query)
    best_score = _ALIAS_MATCH_THRESHOLD
    best_codes: set[str] = set()
    for alias, code in names:
        if re.findall(r"[0-9]+", alias) != numbers:
            continue
        score = SequenceMatcher(None, query, _without_accents(alias)).ratio()
        if score > best_score:
            best_score = score
            best_codes = {code}
        elif score == best_score:
            best_codes.add(code)

    return next(iter(best_codes)) if len(best_codes) == 1 else None


def check_explicit_claims(
    regulation: RegulationDTO, claims: list[ExplicitDRLClaim]
) -> list[UncertainField]:
    """[pure] Flag an unknown category or a claim above its category maximum."""
    category_limits = {category.code: category.max_points for category in regulation.categories}
    uncertain_fields: list[UncertainField] = []
    for claim in claims:
        code = map_category_alias(regulation, claim.category_text)
        if code is None:
            uncertain_fields.append(
                common.UncertainField(
                    field=enums.ActivityField.EXPLICIT_DRL,
                    code=enums.UncertaintyCode.CATEGORY_UNMAPPED,
                    message_vi="Chưa nhận diện được nhóm điểm rèn luyện ghi trong thông báo.",
                )
            )
            continue

        points = claim.points_max if claim.points_max is not None else claim.points_min
        maximum = category_limits[code]
        if points is not None and points > maximum:
            uncertain_fields.append(
                common.UncertainField(
                    field=enums.ActivityField.EXPLICIT_DRL,
                    code=enums.UncertaintyCode.POINTS_OVER_CATEGORY_MAX,
                    message_vi=(
                        f"Điểm ghi trong thông báo ({points:g}) vượt trần {maximum:g} điểm của nhóm {code}."
                    ),
                )
            )
    return uncertain_fields
