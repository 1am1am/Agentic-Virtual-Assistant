"""compute_useful_gain (pure).

Owner: M5 | Layer: L4 | Status: implemented (T5.3)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from collections import defaultdict

from app.contracts.common import PointRange
from app.contracts.drl import (
    AwardOptionDTO,
    CategoryScoreSummary,
    EvaluationDTO,
    ScoreSummary,
    UsefulGain,
)
from app.contracts.enums import DRLBasis, ParticipantRole


def _option_gain(
    opt: AwardOptionDTO,
    cat_map: dict[str, CategoryScoreSummary],
) -> tuple[float, float]:
    """Compute raw capped (min, max) useful gain for a single AwardOptionDTO."""
    if opt.category_code is None or opt.category_code not in cat_map:
        return 0.0, 0.0
    if opt.points_min is None and opt.points_max is None:
        return 0.0, 0.0

    cat = cat_map[opt.category_code]
    remaining = max(0.0, cat.max_points - cat.potential_min)

    raw_min = opt.points_min if opt.points_min is not None else 0.5 * (opt.points_max or 0.0)
    raw_max = opt.points_max if opt.points_max is not None else raw_min

    u_min = round(min(raw_min, remaining), 2)
    u_max = round(min(max(raw_max, raw_min), remaining), 2)
    return u_min, u_max


def compute_useful_gain(
    evaluation: EvaluationDTO | None,
    summary: ScoreSummary,
    role: ParticipantRole = ParticipantRole.PARTICIPANT,
) -> UsefulGain:
    """Compute how many useful ĐRL points an activity can still add for a student.

    Pure function (no DB, no network, no LLM).

    Rules (docs/modules/M05_DRL_Evaluation_and_Scores.md §7):
    - Per ``combination_group``, pick the role-compatible option maximizing
      useful ``min`` gain (preferring an exact ``role_condition == role`` match).
    - ``useful_c = min(points_min or 0.5 * points_max, max(0, max_c - potential_c))``.
    - Sum additive groups, cap total gain by ``100 - total_potential_min``.
    - List ``full_categories`` where ``potential_min >= max_points``.
    - ``uncertain`` is ``False`` only when every chosen option is ``EXPLICIT``
      with fixed points (``points_min == points_max``).

    Example:
        >>> # Category TC3 has 18/20 potential points, option gives 5 explicit points:
        >>> # -> UsefulGain(min=2.0, max=2.0, by_category={"TC3": PointRange(min=2.0, max=2.0)}, ...)
    """
    cat_map = {cat.code: cat for cat in summary.categories}
    full_categories = [
        cat.code for cat in summary.categories if cat.potential_min >= cat.max_points
    ]

    if evaluation is None or not evaluation.options:
        return UsefulGain(
            min=0.0,
            max=0.0,
            by_category={},
            full_categories=full_categories,
            uncertain=True,
        )

    groups: dict[int, list[AwardOptionDTO]] = defaultdict(list)
    for opt in evaluation.options:
        if opt.basis == DRLBasis.UNKNOWN or opt.category_code is None:
            continue
        if opt.role_condition is None or opt.role_condition == role:
            groups[opt.combination_group].append(opt)

    chosen_options: list[tuple[AwardOptionDTO, float, float]] = []
    for _group_id, opts in sorted(groups.items()):
        scored = [(opt, *_option_gain(opt, cat_map)) for opt in opts]
        best = max(
            scored,
            key=lambda item: (
                item[1],  # useful min
                1 if item[0].role_condition == role else 0,
                item[2],  # useful max
            ),
        )
        chosen_options.append(best)

    if not chosen_options:
        return UsefulGain(
            min=0.0,
            max=0.0,
            by_category={},
            full_categories=full_categories,
            uncertain=True,
        )

    by_cat_totals: dict[str, list[float]] = {}
    for opt, u_min, u_max in chosen_options:
        assert opt.category_code is not None
        cat = cat_map[opt.category_code]
        remaining = max(0.0, cat.max_points - cat.potential_min)
        cur = by_cat_totals.setdefault(opt.category_code, [0.0, 0.0])
        cur[0] = round(min(cur[0] + u_min, remaining), 2)
        cur[1] = round(min(cur[1] + u_max, remaining), 2)

    by_category = {
        code: PointRange(min=vals[0], max=vals[1]) for code, vals in by_cat_totals.items()
    }

    total_room = max(0.0, 100.0 - summary.total_potential_min)
    total_min = round(min(sum(r.min for r in by_category.values()), total_room), 2)
    total_max = round(min(sum(r.max for r in by_category.values()), total_room), 2)

    all_certain_explicit = all(
        opt.basis == DRLBasis.EXPLICIT
        and opt.points_min is not None
        and opt.points_max is not None
        and opt.points_min == opt.points_max
        for opt, _, _ in chosen_options
    )

    return UsefulGain(
        min=total_min,
        max=total_max,
        by_category=by_category,
        full_categories=full_categories,
        uncertain=not all_certain_explicit,
    )
