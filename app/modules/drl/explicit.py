"""Explicit ĐRL claim normalization.

Owner: M5 | Layer: L4 | Status: implemented (T5.1)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from app.contracts.drl import AwardOptionDTO, CategoryDTO, RegulationDTO
from app.contracts.enums import ConfidenceLevel, DRLBasis
from app.contracts.extraction import ExplicitDRLClaim
from app.modules.drl.regulation import map_category_alias

# Same text as ``verification.admin_web.ADMIN_DRL_EXCERPT_PREFIX`` (checked by a test).
ADMIN_EXCERPT_PREFIX = "Quản trị viên đặt theo quy chế:"


def _find_category(regulation: RegulationDTO, code: str | None) -> CategoryDTO | None:
    """Return the CategoryDTO matching ``code``, or None."""
    if code is None:
        return None
    for cat in regulation.categories:
        if cat.code == code:
            return cat
    return None


def _build_explanation(
    excerpt: str,
    *,
    unmapped_category: bool,
    exceeds_max: bool,
) -> str:
    """Build the Vietnamese explanation string for an explicit ĐRL option.

    A claim set by an administrator (excerpt starting with ``ADMIN_EXCERPT_PREFIX``) is shown as
    such, so it stays distinguishable from a value read from the announcement (AGENTS.md §4.7).
    """
    if excerpt.startswith(ADMIN_EXCERPT_PREFIX):
        parts = [f"{excerpt.removeprefix(ADMIN_EXCERPT_PREFIX).strip()} (quản trị viên đặt)."]
    else:
        parts = [f"Thông báo ghi rõ: “{excerpt}”."]
    if unmapped_category:
        parts.append("Thông báo có nêu điểm nhưng không rõ tiêu chí.")
    if exceeds_max:
        parts.append("Điểm nêu trong thông báo vượt mức tối đa của tiêu chí.")
    return " ".join(parts)


def normalize_explicit_claims(
    claims: list[ExplicitDRLClaim],
    regulation: RegulationDTO,
) -> list[AwardOptionDTO]:
    """Normalize extracted explicit ĐRL claims into AwardOptionDTO items.

    Pure function (no DB, no network, no LLM).

    Rules (docs/modules/M05_DRL_Evaluation_and_Scores.md §7):
    - Map ``claim.category_text`` via ``map_category_alias``. If unmapped, keep
      the option with ``category_code=None``, ``confidence=MEDIUM``, and a note.
    - Confidence is ``HIGH`` when category is mapped and both ``points_min``
      and ``points_max`` are present; ``MEDIUM`` otherwise (e.g. "tối đa X").
    - Claims joined by ``combination_hint == "and"`` are placed in separate
      ``combination_group`` values so they can be summed; otherwise they share
      the same group as alternatives.
    - Points above ``category.max_points`` are kept as stated with a warning;
      capping is applied later in score projections and useful gain.

    Example:
        >>> # ExplicitDRLClaim(category_text="tiêu chí 3", points_text="5 điểm",
        >>> #     points_min=5.0, points_max=5.0, applies_to_role=ParticipantRole.PARTICIPANT,
        >>> #     combination_hint=None, excerpt="Cộng 5 điểm tiêu chí 3")
        >>> # -> AwardOptionDTO(category_code="TC3", basis=DRLBasis.EXPLICIT,
        >>> #     points_min=5.0, points_max=5.0, combination_group=1, confidence=ConfidenceLevel.HIGH, ...)
    """
    if not claims:
        return []

    options: list[AwardOptionDTO] = []
    current_group = 1

    for idx, claim in enumerate(claims):
        if idx > 0 and (
            claim.combination_hint == "and" or claims[idx - 1].combination_hint == "and"
        ):
            current_group += 1

        category_code = map_category_alias(regulation, claim.category_text)
        category = _find_category(regulation, category_code)

        has_fixed_or_range = claim.points_min is not None and claim.points_max is not None
        confidence = (
            ConfidenceLevel.HIGH
            if category is not None and has_fixed_or_range
            else ConfidenceLevel.MEDIUM
        )

        exceeds_max = (
            category is not None
            and claim.points_max is not None
            and claim.points_max > category.max_points
        )

        explanation = _build_explanation(
            claim.excerpt,
            unmapped_category=(category is None),
            exceeds_max=exceeds_max,
        )

        options.append(
            AwardOptionDTO(
                category_code=category.code if category is not None else None,
                category_name=category.name if category is not None else None,
                basis=DRLBasis.EXPLICIT,
                points_min=claim.points_min,
                points_max=claim.points_max,
                role_condition=claim.applies_to_role,
                combination_group=current_group,
                confidence=confidence,
                rule_code=None,
                citation=None,
                explanation=explanation,
                evidence_excerpt=claim.excerpt,
            )
        )

    return options
