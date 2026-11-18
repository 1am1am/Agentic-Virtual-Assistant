"""Score ledger, targets, summary math and sync_participation_scores (planned / attended / official).

Owner: M5 | Layer: L4 | Status: partial (T5.3 pure summary math implemented; DB ledger/sync pending)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from app.contracts.drl import (
    CategoryScoreSummary,
    RegulationDTO,
    ScoreEntryDTO,
    ScoreSummary,
)
from app.contracts.enums import ScoreSource, ScoreStage


def compute_score_summary(
    *,
    user_id: UUID,
    term_id: UUID,
    regulation: RegulationDTO,
    entries: list[ScoreEntryDTO],
    target_total: float = 0.0,
    per_category_targets: dict[str, float] | None = None,
) -> ScoreSummary:
    """Compute a student's capped ScoreSummary from active ScoreEntryDTO rows.

    Pure function (no DB, no network, no LLM).

    Rules (docs/modules/M05_DRL_Evaluation_and_Scores.md §7, spec §6.6.8):
    - Superseded entries are ignored.
    - ``confirmed`` = sum of ``OFFICIAL`` entries per category.
    - ``current`` = ``confirmed`` if any ``OFFICIAL`` entry exists in that
      category, else sum of ``SELF_REPORTED`` entries.
    - ``expected`` = ``current`` + ``SYSTEM_ESTIMATED`` with ``stage=ATTENDED``.
    - ``potential`` = ``expected`` + ``SYSTEM_ESTIMATED`` with ``stage=PLANNED``.
    - Each category value is capped at ``category.max_points``; totals are
      capped at ``regulation.total_max`` (100.0).
    - ``gap = max(0.0, target_total - total_expected_min)``.
    """
    targets = per_category_targets or {}
    by_cat: dict[str, list[ScoreEntryDTO]] = defaultdict(list)
    for entry in entries:
        if not entry.superseded:
            by_cat[entry.category_code].append(entry)

    category_summaries: list[CategoryScoreSummary] = []
    for cat in sorted(regulation.categories, key=lambda c: c.position):
        cat_entries = by_cat.get(cat.code, [])

        official = [e for e in cat_entries if e.source_type == ScoreSource.OFFICIAL]
        self_rep = [e for e in cat_entries if e.source_type == ScoreSource.SELF_REPORTED]
        estimated = [e for e in cat_entries if e.source_type == ScoreSource.SYSTEM_ESTIMATED]

        confirmed = round(min(sum(e.points for e in official), cat.max_points), 2)
        self_rep_sum = round(min(sum(e.points for e in self_rep), cat.max_points), 2)
        current = confirmed if official else self_rep_sum

        attended_min = sum(e.points for e in estimated if e.stage == ScoreStage.ATTENDED)
        attended_max = sum(
            (e.points_max if e.points_max is not None else e.points)
            for e in estimated
            if e.stage == ScoreStage.ATTENDED
        )
        planned_min = sum(e.points for e in estimated if e.stage == ScoreStage.PLANNED)
        planned_max = sum(
            (e.points_max if e.points_max is not None else e.points)
            for e in estimated
            if e.stage == ScoreStage.PLANNED
        )

        expected_min = round(min(current + attended_min, cat.max_points), 2)
        expected_max = round(min(current + attended_max, cat.max_points), 2)
        potential_min = round(min(expected_min + planned_min, cat.max_points), 2)
        potential_max = round(min(expected_max + planned_max, cat.max_points), 2)

        category_summaries.append(
            CategoryScoreSummary(
                code=cat.code,
                name=cat.name,
                max_points=cat.max_points,
                confirmed=confirmed,
                current=current,
                expected_min=expected_min,
                expected_max=expected_max,
                potential_min=potential_min,
                potential_max=potential_max,
                target=targets.get(cat.code),
            )
        )

    cap_total = regulation.total_max
    total_confirmed = round(min(sum(c.confirmed for c in category_summaries), cap_total), 2)
    total_current = round(min(sum(c.current for c in category_summaries), cap_total), 2)
    total_expected_min = round(min(sum(c.expected_min for c in category_summaries), cap_total), 2)
    total_expected_max = round(min(sum(c.expected_max for c in category_summaries), cap_total), 2)
    total_potential_min = round(min(sum(c.potential_min for c in category_summaries), cap_total), 2)
    total_potential_max = round(min(sum(c.potential_max for c in category_summaries), cap_total), 2)
    gap = round(max(0.0, target_total - total_expected_min), 2)

    return ScoreSummary(
        user_id=user_id,
        term_id=term_id,
        regulation_code=regulation.code,
        categories=category_summaries,
        total_confirmed=total_confirmed,
        total_current=total_current,
        total_expected_min=total_expected_min,
        total_expected_max=total_expected_max,
        total_potential_min=total_potential_min,
        total_potential_max=total_potential_max,
        target_total=target_total,
        gap=gap,
    )
