"""evaluate_with_rules (pure).

Owner: M5 | Layer: L4 | Status: implemented (T5.2)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from app.contracts.activity import ActivityDTO
from app.contracts.drl import AwardOptionDTO, CategoryDTO, RegulationDTO, RuleDTO
from app.contracts.enums import (
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    ParticipantRole,
    ValueSource,
)


def _category_map(regulation: RegulationDTO) -> dict[str, CategoryDTO]:
    """Return a lookup mapping category code -> CategoryDTO."""
    return {cat.code: cat for cat in regulation.categories}


def _is_activity_trusted(activity: ActivityDTO) -> bool:
    """Return True if the activity is high-confidence or user-confirmed."""
    return (
        activity.confidence_level == ConfidenceLevel.HIGH
        or activity.confirmed_by is not None
        or ValueSource.USER in activity.field_sources.values()
    )


def _match_rule(
    rule: RuleDTO,
    activity: ActivityDTO,
    feature_set: set[str],
    organizer_level: OrganizerLevel,
) -> tuple[bool, int, ParticipantRole | None, list[str]]:
    """Check whether ``rule`` matches the activity, features, and organizer level.

    Returns ``(matched, matched_conditions_count, role_condition, matched_features)``.
    """
    cond = rule.conditions
    matched_conditions = 0
    matched_features: list[str] = []

    if cond.features_all:
        if not set(cond.features_all).issubset(feature_set):
            return False, 0, None, []
        matched_conditions += 1
        matched_features.extend(cond.features_all)

    if cond.features_any:
        overlap = [f for f in cond.features_any if f in feature_set]
        if not overlap:
            return False, 0, None, []
        matched_conditions += 1
        for f in overlap:
            if f not in matched_features:
                matched_features.append(f)

    role_condition: ParticipantRole | None = None
    if cond.roles_any:
        role_overlap = [r for r in activity.roles_offered if r in cond.roles_any]
        if not role_overlap:
            return False, 0, None, []
        matched_conditions += 1
        if len(role_overlap) == 1:
            role_condition = role_overlap[0]
        elif len(cond.roles_any) == 1:
            role_condition = cond.roles_any[0]

    if cond.formats_any:
        if activity.format is None or activity.format not in cond.formats_any:
            return False, 0, None, []
        matched_conditions += 1

    if cond.organizer_levels_any:
        if organizer_level not in cond.organizer_levels_any:
            return False, 0, None, []
        matched_conditions += 1

    return True, matched_conditions, role_condition, matched_features


def _unknown_option() -> AwardOptionDTO:
    """Return the fallback UNKNOWN AwardOptionDTO when no rule matches."""
    return AwardOptionDTO(
        category_code=None,
        category_name=None,
        basis=DRLBasis.UNKNOWN,
        points_min=None,
        points_max=None,
        role_condition=None,
        combination_group=1,
        confidence=ConfidenceLevel.LOW,
        rule_code=None,
        citation=None,
        explanation="Chưa đủ thông tin để ước tính ĐRL theo quy định hiện hành.",
        evidence_excerpt=None,
    )


def evaluate_with_rules(
    activity: ActivityDTO,
    features: list[str],
    organizer_level: OrganizerLevel,
    regulation: RegulationDTO,
) -> list[AwardOptionDTO]:
    """Match regulation rules against tagged features and activity attributes.

    Pure function (no DB, no network, no LLM).

    Rules (docs/modules/M05_DRL_Evaluation_and_Scores.md §7):
    - A rule matches when ``features_all <= features``, ``features_any & features``
      is non-empty (if given), and ``roles_any``, ``formats_any``,
      ``organizer_levels_any`` match (if given).
    - Within each category, pick the matching rule with highest ``specificity``;
      tie-break by lower ``points_min``.
    - Confidence is ``MEDIUM`` if ``matched_conditions >= 2`` and the activity is
      high-confidence or user-confirmed; otherwise ``LOW``.
    - Cross-category options share ``combination_group = 1`` as alternatives (D-09).
    - If no rules match, return one ``UNKNOWN`` option.

    Example:
        >>> # Matching rule R3.1 (specificity=2, 3..5 pts) ->
        >>> # [AwardOptionDTO(category_code="TC3", basis=DRLBasis.ESTIMATED,
        >>> #     points_min=3.0, points_max=5.0, rule_code="R3.1", ...)]
    """
    categories = _category_map(regulation)
    feature_set = set(features)
    trusted = _is_activity_trusted(activity)

    # category_code -> (rule, matched_conditions, role_condition, matched_features)
    best_by_category: dict[str, tuple[RuleDTO, int, ParticipantRole | None, list[str]]] = {}

    for rule in regulation.rules:
        if rule.category_code not in categories:
            continue
        matched, count, role_cond, matched_feats = _match_rule(
            rule, activity, feature_set, organizer_level
        )
        if not matched:
            continue

        existing = best_by_category.get(rule.category_code)
        if existing is None:
            best_by_category[rule.category_code] = (rule, count, role_cond, matched_feats)
            continue

        cur_rule = existing[0]
        new_key = (
            -rule.specificity,
            rule.points_min if rule.points_min is not None else float("inf"),
            rule.code,
        )
        cur_key = (
            -cur_rule.specificity,
            cur_rule.points_min if cur_rule.points_min is not None else float("inf"),
            cur_rule.code,
        )
        if new_key < cur_key:
            best_by_category[rule.category_code] = (rule, count, role_cond, matched_feats)

    if not best_by_category:
        return [_unknown_option()]

    options: list[AwardOptionDTO] = []
    for cat_code in sorted(best_by_category.keys(), key=lambda c: categories[c].position):
        rule, count, role_cond, matched_feats = best_by_category[cat_code]
        cat = categories[cat_code]
        confidence = ConfidenceLevel.MEDIUM if count >= 2 and trusted else ConfidenceLevel.LOW
        features_vi = (
            ", ".join(matched_feats)
            if matched_feats
            else (", ".join(features) if features else "thông tin hoạt động")
        )
        explanation = (
            f"Ước tính theo {rule.citation}: {rule.description}. "
            f"Dựa trên đặc điểm: {features_vi}. "
            "Đây là ước tính, chưa được xác nhận chính thức."
        )
        options.append(
            AwardOptionDTO(
                category_code=cat.code,
                category_name=cat.name,
                basis=DRLBasis.ESTIMATED,
                points_min=rule.points_min,
                points_max=rule.points_max,
                role_condition=role_cond,
                combination_group=1,
                confidence=confidence,
                rule_code=rule.code,
                citation=rule.citation,
                explanation=explanation,
                evidence_excerpt=None,
            )
        )

    return options
