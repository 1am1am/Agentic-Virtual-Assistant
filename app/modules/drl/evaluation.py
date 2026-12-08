"""Versioned ĐRL evaluation orchestration and persistence.

Owner: M5 | Layer: L4 | Status: implemented (T5.4; using tag_feature_fallback until T5.5)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

import app.modules.catalog.service as catalog_service
import app.modules.drl.regulation as regulation_mod
from app.contracts.activity import ActivityDTO
from app.contracts.drl import AwardOptionDTO, EvaluationDTO, RegulationDTO
from app.contracts.enums import (
    ActivityStatus,
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
)
from app.core.errors import NotFoundError
from app.models.drl_eval import DrlAwardOption, DrlEvaluation
from app.modules.drl.explicit import normalize_explicit_claims
from app.modules.drl.rules_engine import evaluate_with_rules
from app.modules.drl.tagger import (
    PROMPT_VERSION,
    current_tagger_prompt_version,
    fallback_tags,
    tag_activity,
)

_RULES_VERSION = "rules-1.0.0"
EVALUATOR_VERSION = f"{_RULES_VERSION}+{PROMPT_VERSION}"


def _to_float(value: object) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _compute_overall_basis(options: list[AwardOptionDTO]) -> OverallBasis:
    """Derive OverallBasis from the option bases."""
    bases = {opt.basis for opt in options}
    has_explicit = DRLBasis.EXPLICIT in bases
    has_estimated = DRLBasis.ESTIMATED in bases
    if has_explicit and has_estimated:
        return OverallBasis.MIXED
    if has_explicit:
        return OverallBasis.EXPLICIT
    if has_estimated:
        return OverallBasis.ESTIMATED
    return OverallBasis.UNKNOWN


def build_evaluation_options(
    activity: ActivityDTO,
    features: list[str],
    organizer_level: OrganizerLevel,
    regulation: RegulationDTO,
) -> list[AwardOptionDTO]:
    """Combine T5.1 explicit options and T5.2 estimated options for missing categories.

    Pure function (no DB, no network, no LLM).
    """
    explicit_opts = normalize_explicit_claims(activity.explicit_drl, regulation)
    explicit_categories = {
        opt.category_code for opt in explicit_opts if opt.category_code is not None
    }

    rule_opts = evaluate_with_rules(activity, features, organizer_level, regulation)
    estimated_opts = [
        opt
        for opt in rule_opts
        if opt.basis == DRLBasis.ESTIMATED and opt.category_code not in explicit_categories
    ]

    combined = explicit_opts + estimated_opts
    if combined:
        return combined
    return rule_opts  # fallback UNKNOWN option from evaluate_with_rules


def _fallback_features(activity: ActivityDTO, regulation: RegulationDTO) -> list[str]:
    """Use deterministic tag fallback when the LLM tagger is unavailable."""
    features, _ = fallback_tags(activity, regulation)
    return features


def _load_regulation_for_row(db: Session, regulation_version_id: UUID) -> RegulationDTO | None:
    get_reg = getattr(regulation_mod, "get_regulation", None)
    if callable(get_reg):
        return get_reg(db, regulation_version_id)
    get_active = getattr(regulation_mod, "get_active_regulation", None)
    if callable(get_active):
        active = get_active(db)
        if active is not None and active.id == regulation_version_id:
            return active
    return None


def _row_to_evaluation_dto(
    db: Session,
    row: DrlEvaluation,
    regulation: RegulationDTO | None = None,
) -> EvaluationDTO:
    reg = regulation or _load_regulation_for_row(db, row.regulation_version_id)
    # CategoryDTO in contracts does not carry DB id; rule_code/citation come from regulation.rules.
    rule_by_id = {r.id: r for r in reg.rules} if reg else {}

    option_rows = list(
        db.scalars(select(DrlAwardOption).where(DrlAwardOption.evaluation_id == row.id)).all()
    )

    list_cats = getattr(regulation_mod, "list_category_refs", None)
    category_by_id = (
        {cid: (code, name) for cid, code, name in list_cats(db, row.regulation_version_id)}
        if callable(list_cats) and any(opt.category_id is not None for opt in option_rows)
        else {}
    )

    options: list[AwardOptionDTO] = []
    for opt in option_rows:
        rule = rule_by_id.get(opt.rule_id) if opt.rule_id is not None else None
        category = category_by_id.get(opt.category_id) if opt.category_id is not None else None
        if category is not None:
            cat_code, cat_name = category
        else:
            cat_code = rule.category_code if rule is not None else None
            cat_name = None
            if reg is not None and cat_code is not None:
                matched_cat = next((c for c in reg.categories if c.code == cat_code), None)
                cat_name = matched_cat.name if matched_cat is not None else None

        options.append(
            AwardOptionDTO(
                category_code=cat_code,
                category_name=cat_name,
                basis=DRLBasis(opt.basis),
                points_min=_to_float(opt.points_min),
                points_max=_to_float(opt.points_max),
                role_condition=(
                    ParticipantRole(opt.role_condition) if opt.role_condition is not None else None
                ),
                combination_group=opt.combination_group,
                confidence=ConfidenceLevel(opt.confidence),
                rule_code=rule.code if rule is not None else None,
                citation=rule.citation if rule is not None else None,
                explanation=opt.explanation,
                evidence_excerpt=opt.evidence_excerpt,
            )
        )

    return EvaluationDTO(
        id=row.id,
        activity_id=row.activity_id,
        regulation_version_id=row.regulation_version_id,
        regulation_code=reg.code if reg is not None else "UNKNOWN",
        is_test_regulation=reg.is_test_fixture if reg is not None else False,
        evaluator_version=row.evaluator_version,
        overall_basis=OverallBasis(row.overall_basis),
        drl_features=list(row.drl_features),
        organizer_level=OrganizerLevel(row.organizer_level),
        options=options,
        created_at=row.created_at,
    )


def evaluate_activity(
    db: Session,
    activity_id: UUID,
    *,
    force: bool = False,
) -> EvaluationDTO | None:
    """Evaluate a published activity against the active regulation and persist versioned rows."""
    activity = catalog_service.get_activity(db, activity_id, viewer_user_id=None)
    if activity.status != ActivityStatus.PUBLISHED:
        return None

    get_active = getattr(regulation_mod, "get_active_regulation", None)
    if not callable(get_active):
        return None
    regulation = get_active(db)
    if regulation is None:
        return None

    evaluator_version = f"{_RULES_VERSION}+{current_tagger_prompt_version()}"
    current = db.scalar(
        select(DrlEvaluation).where(
            DrlEvaluation.activity_id == activity_id,
            DrlEvaluation.is_current.is_(True),
        )
    )
    if (
        current is not None
        and not force
        and current.regulation_version_id == regulation.id
        and current.evaluator_version == evaluator_version
        and activity.updated_at <= current.created_at
    ):
        return _row_to_evaluation_dto(db, current, regulation)

    features, organizer_level, used_fallback = tag_activity(activity, regulation)
    options = build_evaluation_options(activity, features, organizer_level, regulation)
    if used_fallback:
        options = [
            opt.model_copy(update={"confidence": ConfidenceLevel.LOW})
            if opt.basis == DRLBasis.ESTIMATED
            else opt
            for opt in options
        ]
    overall_basis = _compute_overall_basis(options)

    if current is not None:
        db.execute(
            update(DrlEvaluation)
            .where(
                DrlEvaluation.activity_id == activity_id,
                DrlEvaluation.is_current.is_(True),
            )
            .values(is_current=False)
        )
        db.flush()

    eval_id = uuid4()
    new_eval = DrlEvaluation(
        id=eval_id,
        activity_id=activity_id,
        regulation_version_id=regulation.id,
        evaluator_version=evaluator_version,
        drl_features=features,
        organizer_level=organizer_level.value,
        overall_basis=overall_basis.value,
        is_current=True,
    )
    db.add(new_eval)
    db.flush()

    rule_by_code = {r.code: r for r in regulation.rules}
    list_cats = getattr(regulation_mod, "list_category_refs", None)
    category_id_by_code = (
        {code: cid for cid, code, _ in list_cats(db, regulation.id)} if callable(list_cats) else {}
    )
    for opt in options:
        rule_id = rule_by_code[opt.rule_code].id if opt.rule_code in rule_by_code else None
        category_id = (
            category_id_by_code.get(opt.category_code) if opt.category_code is not None else None
        )
        db.add(
            DrlAwardOption(
                id=uuid4(),
                evaluation_id=eval_id,
                category_id=category_id,
                basis=opt.basis.value,
                points_min=opt.points_min,
                points_max=opt.points_max,
                role_condition=opt.role_condition.value if opt.role_condition else None,
                combination_group=opt.combination_group,
                confidence=opt.confidence.value,
                rule_id=rule_id,
                explanation=opt.explanation,
                evidence_excerpt=opt.evidence_excerpt,
            )
        )
    db.flush()

    return EvaluationDTO(
        id=new_eval.id,
        activity_id=activity_id,
        regulation_version_id=regulation.id,
        regulation_code=regulation.code,
        is_test_regulation=regulation.is_test_fixture,
        evaluator_version=evaluator_version,
        overall_basis=overall_basis,
        drl_features=features,
        organizer_level=organizer_level,
        options=options,
        created_at=new_eval.created_at,
    )


def get_current_evaluation(db: Session, activity_id: UUID) -> EvaluationDTO | None:
    """Return the current EvaluationDTO for ``activity_id``, or None."""
    row = db.scalar(
        select(DrlEvaluation).where(
            DrlEvaluation.activity_id == activity_id,
            DrlEvaluation.is_current.is_(True),
        )
    )
    if row is None:
        return None
    return _row_to_evaluation_dto(db, row)


def get_current_evaluations(db: Session, activity_ids: list[UUID]) -> dict[UUID, EvaluationDTO]:
    """Return a mapping ``activity_id -> current EvaluationDTO`` for the requested IDs."""
    if not activity_ids:
        return {}
    rows = list(
        db.scalars(
            select(DrlEvaluation).where(
                DrlEvaluation.activity_id.in_(activity_ids),
                DrlEvaluation.is_current.is_(True),
            )
        ).all()
    )
    return {row.activity_id: _row_to_evaluation_dto(db, row) for row in rows}


def get_evaluation(db: Session, evaluation_id: UUID) -> EvaluationDTO:
    """Return a specific EvaluationDTO by ID, or raise NotFoundError."""
    row = db.get(DrlEvaluation, evaluation_id)
    if row is None:
        raise NotFoundError(
            message_vi="Không tìm thấy kết quả đánh giá ĐRL.",
            details={"evaluation_id": str(evaluation_id)},
        )
    return _row_to_evaluation_dto(db, row)
