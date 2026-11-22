"""Score ledger, targets, summary math and sync_participation_scores (planned / attended / official).

Owner: M5 | Layer: L4 | Status: partial (T5.3 summary + T5.7 ledger/targets implemented; T5.8 sync pending)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.modules.drl.regulation as regulation_mod
from app.contracts.drl import (
    CategoryScoreSummary,
    RegulationDTO,
    ScoreEntryDTO,
    ScoreSummary,
)
from app.contracts.enums import ScoreSource, ScoreStage
from app.contracts.events import UserContextChanged
from app.core import events
from app.core.errors import NotFoundError, ValidationError
from app.models.drl_eval import ScoreEntry, TermTarget


def _to_float(value: object) -> float:
    return round(float(value), 2)  # type: ignore[arg-type]


def _to_opt_float(value: object) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)  # type: ignore[arg-type]


def _entry_to_dto(row: ScoreEntry) -> ScoreEntryDTO:
    return ScoreEntryDTO(
        id=row.id,
        term_id=row.term_id,
        category_code=row.category_code,
        source_type=ScoreSource(row.source_type),
        points=_to_float(row.points),
        points_max=_to_opt_float(row.points_max),
        participation_id=row.participation_id,
        superseded=row.superseded,
        note=row.note,
        stage=ScoreStage(row.stage) if row.stage is not None else None,
    )


def _require_active_regulation(db: Session) -> RegulationDTO:
    get_active = getattr(regulation_mod, "get_active_regulation", None)
    reg = get_active(db) if callable(get_active) else None
    if reg is None:
        raise ValidationError(
            message_vi="Chưa có quy định ĐRL được kích hoạt.",
            details={"regulation": "none_active"},
        )
    return reg


def _validate_category_points(
    regulation: RegulationDTO,
    category_code: str,
    points: float,
) -> None:
    cat = next((c for c in regulation.categories if c.code == category_code), None)
    if cat is None:
        raise ValidationError(
            message_vi=f"Tiêu chí '{category_code}' không tồn tại trong quy định hiện hành.",
            details={"category_code": category_code},
        )
    if points < 0 or points > cat.max_points:
        raise ValidationError(
            message_vi=(f"Điểm phải nằm trong khoảng 0 đến {cat.max_points:g} cho {cat.name}."),
            details={"category_code": category_code, "points": str(points)},
        )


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


def list_score_entries(db: Session, user_id: UUID, term_id: UUID) -> list[ScoreEntryDTO]:
    """List all score entries owned by ``user_id`` in ``term_id``."""
    rows = list(
        db.scalars(
            select(ScoreEntry)
            .where(ScoreEntry.user_id == user_id, ScoreEntry.term_id == term_id)
            .order_by(ScoreEntry.created_at.asc())
        ).all()
    )
    return [_entry_to_dto(row) for row in rows]


def get_score_summary(db: Session, user_id: UUID, term_id: UUID) -> ScoreSummary:
    """Load the user's entries and target for ``term_id`` and compute ScoreSummary."""
    regulation = _require_active_regulation(db)
    entries = list_score_entries(db, user_id, term_id)
    target_row = db.scalar(
        select(TermTarget).where(TermTarget.user_id == user_id, TermTarget.term_id == term_id)
    )
    target_total = _to_float(target_row.target_total) if target_row is not None else 80.0
    per_cat = (
        {k: float(v) for k, v in target_row.per_category.items()}
        if target_row is not None and isinstance(target_row.per_category, dict)
        else None
    )
    return compute_score_summary(
        user_id=user_id,
        term_id=term_id,
        regulation=regulation,
        entries=entries,
        target_total=target_total,
        per_category_targets=per_cat,
    )


def add_score_entry(
    db: Session,
    user_id: UUID,
    term_id: UUID,
    category_code: str,
    points: float,
    source_type: ScoreSource,
    note: str | None = None,
) -> ScoreEntryDTO:
    """Create a self-reported or official score entry for ``user_id``."""
    if source_type not in (ScoreSource.SELF_REPORTED, ScoreSource.OFFICIAL):
        raise ValidationError(
            message_vi="Chỉ được nhập điểm Tự khai hoặc Đã xác nhận.",
            details={"source_type": source_type.value},
        )
    regulation = _require_active_regulation(db)
    _validate_category_points(regulation, category_code, points)

    row = ScoreEntry(
        id=uuid4(),
        user_id=user_id,
        term_id=term_id,
        category_code=category_code,
        regulation_version_id=regulation.id,
        source_type=source_type.value,
        points=round(points, 2),
        points_max=None,
        participation_id=None,
        award_option_id=None,
        superseded=False,
        stage=None,
        note=note,
    )
    db.add(row)
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="scores"))
    return _entry_to_dto(row)


def update_score_entry(
    db: Session,
    user_id: UUID,
    entry_id: UUID,
    points: float,
    note: str | None,
) -> ScoreEntryDTO:
    """Update points and note on a user-owned score entry."""
    row = db.scalar(
        select(ScoreEntry).where(ScoreEntry.id == entry_id, ScoreEntry.user_id == user_id)
    )
    if row is None:
        raise NotFoundError(
            message_vi="Không tìm thấy mục điểm.",
            details={"entry_id": str(entry_id)},
        )
    if row.source_type == ScoreSource.SYSTEM_ESTIMATED.value:
        raise ValidationError(
            message_vi="Không thể sửa trực tiếp điểm ước tính của hệ thống.",
            details={"entry_id": str(entry_id)},
        )
    regulation = _require_active_regulation(db)
    _validate_category_points(regulation, row.category_code, points)

    row.points = round(points, 2)
    row.note = note
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="scores"))
    return _entry_to_dto(row)


def delete_score_entry(db: Session, user_id: UUID, entry_id: UUID) -> None:
    """Delete a user-owned self-reported or official score entry."""
    row = db.scalar(
        select(ScoreEntry).where(ScoreEntry.id == entry_id, ScoreEntry.user_id == user_id)
    )
    if row is None:
        raise NotFoundError(
            message_vi="Không tìm thấy mục điểm.",
            details={"entry_id": str(entry_id)},
        )
    if row.source_type == ScoreSource.SYSTEM_ESTIMATED.value:
        raise ValidationError(
            message_vi="Không thể xóa trực tiếp điểm ước tính của hệ thống.",
            details={"entry_id": str(entry_id)},
        )
    db.delete(row)
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="scores"))


def set_target(
    db: Session,
    user_id: UUID,
    term_id: UUID,
    target_total: float,
    per_category: dict[str, float] | None = None,
) -> None:
    """Create or update the student's ĐRL target for ``term_id``."""
    if target_total < 0 or target_total > 100:
        raise ValidationError(
            message_vi="Mục tiêu tổng điểm phải nằm trong khoảng 0 đến 100.",
            details={"target_total": str(target_total)},
        )
    if per_category:
        regulation = _require_active_regulation(db)
        for code, val in per_category.items():
            _validate_category_points(regulation, code, val)

    row = db.scalar(
        select(TermTarget).where(TermTarget.user_id == user_id, TermTarget.term_id == term_id)
    )
    if row is None:
        row = TermTarget(
            user_id=user_id,
            term_id=term_id,
            target_total=round(target_total, 2),
            per_category=dict(per_category) if per_category is not None else None,
        )
        db.add(row)
    else:
        row.target_total = round(target_total, 2)
        row.per_category = dict(per_category) if per_category is not None else None
    db.flush()
    events.publish(db, UserContextChanged(user_id=user_id, reason="target"))
