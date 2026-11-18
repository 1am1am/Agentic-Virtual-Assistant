"""app/models/drl_eval.py: drl_evaluations, drl_award_options, score_entries, term_targets, view.

Chunk E tested score_entries and term_targets by structure only, because `terms` and
`participations` were not defined yet. Chunk F defines them, so the types are resolved here and
the database tests (INV-5 CHECK part, the sync uniqueness, delete rules, target range) are added.
"""

import re
from decimal import Decimal

import pytest
from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateIndex

from app.contracts.enums import (
    ConfidenceLevel,
    DRLBasis,
    OrganizerLevel,
    OverallBasis,
    ParticipantRole,
    ScoreSource,
    ScoreStage,
)
from app.models import Base
from app.models.base import enum_values
from app.models.catalog import ACTIVITY_DRL_FILTER
from app.models.drl_eval import (
    ACTIVITY_DRL_FILTER_VIEW_SQL,
    DrlAwardOption,
    DrlEvaluation,
    ScoreEntry,
    TermTarget,
)

PG = postgresql.dialect()
TZ = "TIMESTAMP WITH TIME ZONE"


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    """{column: (type, nullable)}."""
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _declared(model: type[Base]) -> set[str]:
    return {c.name for c in model.__table__.constraints}


def _check(model: type[Base], name: str) -> str:
    return next(c.sqltext.text for c in model.__table__.constraints if c.name == name)


EVALUATION_CONSTRAINTS = {
    "pk_drl_evaluations",
    "fk_drl_evaluations_activity_id_activities",
    "fk_drl_evaluations_regulation_version_id_regulation_versions",
    "ck_drl_evaluations_organizer_level_valid",
    "ck_drl_evaluations_overall_basis_valid",
}
OPTION_CONSTRAINTS = {
    "pk_drl_award_options",
    "fk_drl_award_options_evaluation_id_drl_evaluations",
    "fk_drl_award_options_category_id_drl_categories",
    "fk_drl_award_options_rule_id_drl_rules",
    "ck_drl_award_options_basis_valid",
    "ck_drl_award_options_role_condition_valid",
    "ck_drl_award_options_confidence_valid",
    "ck_drl_award_options_estimated_requires_rule",
    "ck_drl_award_options_points_min_nonnegative",
    "ck_drl_award_options_points_max_nonnegative",
    "ck_drl_award_options_points_range",
}


# --- structure (no database) --------------------------------------------------------------


def test_columns() -> None:
    assert _columns(DrlEvaluation) == {
        "id": ("UUID", False),
        "activity_id": ("UUID", False),
        "regulation_version_id": ("UUID", False),
        "evaluator_version": ("TEXT", False),
        "drl_features": ("TEXT[]", False),
        "organizer_level": ("TEXT", False),
        "overall_basis": ("TEXT", False),
        "is_current": ("BOOLEAN", False),
        "created_at": (TZ, False),
    }
    assert _columns(DrlAwardOption) == {
        "id": ("UUID", False),
        "evaluation_id": ("UUID", False),
        "category_id": ("UUID", True),
        "basis": ("TEXT", False),
        "points_min": ("NUMERIC(5, 2)", True),
        "points_max": ("NUMERIC(5, 2)", True),
        "role_condition": ("TEXT", True),
        "combination_group": ("INTEGER", False),
        "confidence": ("TEXT", False),
        "rule_id": ("UUID", True),
        "explanation": ("TEXT", False),
        "evidence_excerpt": ("TEXT", True),
    }
    assert _columns(ScoreEntry) == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "term_id": ("UUID", False),
        "category_code": ("TEXT", False),
        "regulation_version_id": ("UUID", False),
        "source_type": ("TEXT", False),
        "points": ("NUMERIC(5, 2)", False),
        "points_max": ("NUMERIC(5, 2)", True),
        "participation_id": ("UUID", True),
        "award_option_id": ("UUID", True),
        "superseded": ("BOOLEAN", False),
        "stage": ("TEXT", True),
        "note": ("TEXT", True),
        "created_at": (TZ, False),
        "updated_at": (TZ, False),
    }
    assert _columns(TermTarget) == {
        "user_id": ("UUID", False),
        "term_id": ("UUID", False),
        "target_total": ("NUMERIC(5, 2)", False),
        "per_category": ("JSONB", True),
        "updated_at": (TZ, False),
    }


def test_declared_constraints_and_enum_checks() -> None:
    assert _declared(DrlEvaluation) == EVALUATION_CONSTRAINTS
    assert _declared(DrlAwardOption) == OPTION_CONSTRAINTS
    assert _declared(ScoreEntry) == {
        "pk_score_entries",
        "fk_score_entries_user_id_users",
        "fk_score_entries_term_id_terms",
        "fk_score_entries_regulation_version_id_regulation_versions",
        "fk_score_entries_participation_id_participations",
        "fk_score_entries_award_option_id_drl_award_options",
        "ck_score_entries_source_type_valid",
        "ck_score_entries_stage_valid",
        "ck_score_entries_points_nonnegative",
        "ck_score_entries_points_range",
        "ck_score_entries_stage_only_system_estimated",
    }
    assert _declared(TermTarget) == {
        "pk_term_targets",
        "fk_term_targets_user_id_users",
        "fk_term_targets_term_id_terms",
        "ck_term_targets_target_total_range",
    }
    expected = {
        (DrlEvaluation, "organizer_level"): OrganizerLevel,
        (DrlEvaluation, "overall_basis"): OverallBasis,
        (DrlAwardOption, "basis"): DRLBasis,
        (DrlAwardOption, "role_condition"): ParticipantRole,
        (DrlAwardOption, "confidence"): ConfidenceLevel,
        (ScoreEntry, "source_type"): ScoreSource,
        (ScoreEntry, "stage"): ScoreStage,
    }
    for (model, column), enum in expected.items():
        name = f"ck_{model.__tablename__}_{column}_valid"
        assert re.findall(r"'(\w+)'", _check(model, name)) == list(enum_values(enum))


def test_foreign_key_delete_rules() -> None:
    def rules(model: type[Base]) -> dict[str, tuple[str, str | None]]:
        return {
            fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in model.__table__.foreign_keys
        }

    assert rules(DrlEvaluation) == {
        "activity_id": ("activities.id", "CASCADE"),
        "regulation_version_id": ("regulation_versions.id", "RESTRICT"),
    }
    assert rules(DrlAwardOption) == {
        "evaluation_id": ("drl_evaluations.id", "CASCADE"),
        "category_id": ("drl_categories.id", "RESTRICT"),
        "rule_id": ("drl_rules.id", "RESTRICT"),
    }
    assert rules(ScoreEntry) == {
        "user_id": ("users.id", "CASCADE"),
        "term_id": ("terms.id", "RESTRICT"),
        "regulation_version_id": ("regulation_versions.id", "RESTRICT"),
        "participation_id": ("participations.id", "CASCADE"),
        "award_option_id": ("drl_award_options.id", "SET NULL"),
    }
    assert rules(TermTarget) == {
        "user_id": ("users.id", "CASCADE"),
        "term_id": ("terms.id", "CASCADE"),
    }


def test_score_and_evaluation_indexes_and_defaults() -> None:
    ddl = {i.name: str(CreateIndex(i).compile(dialect=PG)) for i in ScoreEntry.__table__.indexes}
    assert ddl["ix_score_entries_user_id_term_id_category_code"].endswith(
        "(user_id, term_id, category_code)"
    )
    assert ddl["uq_score_entries_system_estimated"].endswith(
        "(participation_id, award_option_id) WHERE source_type = 'system_estimated'"
    )
    assert _check(ScoreEntry, "ck_score_entries_stage_only_system_estimated") == (
        "stage IS NULL OR source_type = 'system_estimated'"
    )
    assert _check(ScoreEntry, "ck_score_entries_points_nonnegative") == "points >= 0"
    evaluation_indexes = {
        i.name: str(CreateIndex(i).compile(dialect=PG)) for i in DrlEvaluation.__table__.indexes
    }
    assert set(evaluation_indexes) == {
        "ix_drl_evaluations_activity_id",
        "uq_drl_evaluations_one_current",
    }
    assert evaluation_indexes["uq_drl_evaluations_one_current"].endswith(
        "(activity_id) WHERE is_current"
    )
    assert TermTarget.__table__.c.target_total.server_default.arg.text == "80"
    assert (
        _check(TermTarget, "ck_term_targets_target_total_range") == "target_total BETWEEN 0 AND 100"
    )


def test_the_view_is_not_a_table_and_has_the_documented_sql() -> None:
    assert "activity_drl_filter" not in Base.metadata.tables
    assert "WHERE e.is_current" in ACTIVITY_DRL_FILTER_VIEW_SQL
    assert "LEFT JOIN drl_categories c ON c.id = o.category_id" in ACTIVITY_DRL_FILTER_VIEW_SQL


# --- database ------------------------------------------------------------------------------


def _db_names(engine: Engine, table: str) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = CAST(:t AS regclass) AND contype <> 'n'"
                ),
                {"t": table},
            ).scalars()
        )


def _option(evaluation_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "evaluation_id": evaluation_id,
        "basis": "unknown",
        "combination_group": 0,
        "confidence": "low",
        "explanation": "Không rõ điểm",
    }
    return values | over


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "drl_evaluations") == EVALUATION_CONSTRAINTS
    assert _db_names(pg_models_engine, "drl_award_options") == OPTION_CONSTRAINTS


def test_inv2_one_current_evaluation_per_activity(
    pg_models_engine: Engine, seed, violation
) -> None:
    version, activity, other = seed.regulation(), seed.activity(), seed.activity()
    seed.evaluation(activity, version)
    for _ in range(3):
        seed.evaluation(activity, version, is_current=False)
    seed.evaluation(other, version)  # another activity may have its own current evaluation
    diag = violation(
        pg_models_engine,
        insert(DrlEvaluation).values(
            activity_id=activity,
            regulation_version_id=version,
            evaluator_version="v",
            organizer_level="unknown",
            overall_basis="unknown",
            is_current=True,
        ),
    )
    assert diag.constraint_name == "uq_drl_evaluations_one_current"
    with pg_models_engine.begin() as connection:  # M5 re-evaluates: flip the old one, add the new
        connection.execute(
            text("UPDATE drl_evaluations SET is_current = false WHERE activity_id = :a"),
            {"a": activity},
        )
    seed.evaluation(activity, version)


def test_evaluation_rules(pg_models_engine: Engine, seed, violation) -> None:
    version, activity = seed.regulation(), seed.activity()
    for level in enum_values(OrganizerLevel):
        seed.evaluation(activity, version, organizer_level=level, is_current=False)
    for basis in enum_values(OverallBasis):
        seed.evaluation(activity, version, overall_basis=basis, is_current=False)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(DrlEvaluation).limit(1)).one()
    assert row.drl_features == [] and row.created_at.tzinfo is not None
    base = {
        "activity_id": activity,
        "regulation_version_id": version,
        "evaluator_version": "v",
        "organizer_level": "faculty",
        "overall_basis": "explicit",
        "is_current": False,
    }
    for column in ("organizer_level", "overall_basis"):
        diag = violation(pg_models_engine, insert(DrlEvaluation).values(**(base | {column: "x"})))
        assert diag.constraint_name == f"ck_drl_evaluations_{column}_valid"
    for column in tuple(base):
        values = dict(base)
        del values[column]
        assert (
            violation(pg_models_engine, insert(DrlEvaluation).values(**values)).column_name
            == column
        )


def test_a_regulation_version_with_evaluations_cannot_be_deleted(
    pg_models_engine: Engine, seed, violation
) -> None:
    version, activity = seed.regulation(), seed.activity()
    seed.evaluation(activity, version)
    diag = violation(
        pg_models_engine, text("DELETE FROM regulation_versions WHERE id = :i"), {"i": version}
    )
    assert diag.constraint_name == "fk_drl_evaluations_regulation_version_id_regulation_versions"
    with pg_models_engine.begin() as connection:  # deleting the activity removes its evaluations
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity})
        assert connection.execute(text("SELECT count(*) FROM drl_evaluations")).scalar_one() == 0
        connection.execute(text("DELETE FROM regulation_versions WHERE id = :i"), {"i": version})


def test_inv3_no_estimated_award_without_a_rule(pg_models_engine: Engine, seed, violation) -> None:
    version, activity = seed.regulation(), seed.activity()
    category = seed.category(version)
    rule = seed.rule(version, category)
    evaluation = seed.evaluation(activity, version)
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(DrlAwardOption).values(
                **_option(evaluation, basis="estimated", rule_id=rule, category_id=category)
            )
        )
        connection.execute(insert(DrlAwardOption).values(**_option(evaluation, basis="explicit")))
        connection.execute(insert(DrlAwardOption).values(**_option(evaluation, basis="unknown")))
    diag = violation(
        pg_models_engine, insert(DrlAwardOption).values(**_option(evaluation, basis="estimated"))
    )
    assert diag.constraint_name == "ck_drl_award_options_estimated_requires_rule"


def test_award_option_checks_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    version, activity = seed.regulation(), seed.activity()
    evaluation = seed.evaluation(activity, version)
    with pg_models_engine.begin() as connection:
        for role in enum_values(ParticipantRole):
            connection.execute(
                insert(DrlAwardOption).values(**_option(evaluation, role_condition=role))
            )
        for confidence in enum_values(ConfidenceLevel):
            connection.execute(
                insert(DrlAwardOption).values(**_option(evaluation, confidence=confidence))
            )
        connection.execute(
            insert(DrlAwardOption).values(**_option(evaluation, points_min=2, points_max=5))
        )
        row = connection.execute(select(DrlAwardOption).limit(1)).one()
    assert row.category_id is None and row.points_min is None and row.rule_id is None
    for column, value, name in (
        ("basis", "x", "ck_drl_award_options_basis_valid"),
        ("role_condition", "boss", "ck_drl_award_options_role_condition_valid"),
        ("confidence", "x", "ck_drl_award_options_confidence_valid"),
        ("points_min", -1, "ck_drl_award_options_points_min_nonnegative"),
        ("points_max", -1, "ck_drl_award_options_points_max_nonnegative"),
    ):
        diag = violation(
            pg_models_engine,
            insert(DrlAwardOption).values(**_option(evaluation, **{column: value})),
        )
        assert diag.constraint_name == name
    diag = violation(
        pg_models_engine,
        insert(DrlAwardOption).values(**_option(evaluation, points_min=5, points_max=2)),
    )
    assert diag.constraint_name == "ck_drl_award_options_points_range"
    for column in ("evaluation_id", "basis", "combination_group", "confidence", "explanation"):
        values = _option(evaluation)
        del values[column]
        assert (
            violation(pg_models_engine, insert(DrlAwardOption).values(**values)).column_name
            == column
        )


def test_award_option_foreign_keys(pg_models_engine: Engine, seed, violation) -> None:
    version, activity = seed.regulation(), seed.activity()
    category = seed.category(version)
    rule = seed.rule(version, category)
    evaluation = seed.evaluation(activity, version)
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(DrlAwardOption).values(
                **_option(
                    evaluation,
                    basis="estimated",
                    rule_id=rule,
                    category_id=category,
                    points_min=Decimal("3.50"),
                )
            )
        )
    for table, key in (("drl_rules", rule), ("drl_categories", category)):  # RESTRICT
        diag = violation(pg_models_engine, text(f"DELETE FROM {table} WHERE id = :i"), {"i": key})
        assert diag.constraint_name.startswith("fk_drl_award_options_")
    with pg_models_engine.begin() as connection:  # CASCADE from the evaluation
        connection.execute(text("DELETE FROM drl_evaluations WHERE id = :i"), {"i": evaluation})
        assert connection.execute(text("SELECT count(*) FROM drl_award_options")).scalar_one() == 0


def test_view_shows_current_evaluations_only(pg_models_engine: Engine, seed) -> None:
    version, activity, other = seed.regulation(), seed.activity(), seed.activity()
    category = seed.category(version, code="CAT1")
    rule = seed.rule(version, category)
    old = seed.evaluation(activity, version, overall_basis="unknown", is_current=False)
    current = seed.evaluation(activity, version, overall_basis="mixed")
    unknown_only = seed.evaluation(other, version, overall_basis="unknown")
    with pg_models_engine.begin() as connection:
        connection.execute(insert(DrlAwardOption).values(**_option(old, basis="unknown")))
        connection.execute(
            insert(DrlAwardOption).values(
                **_option(current, basis="estimated", rule_id=rule, category_id=category)
            )
        )
        connection.execute(insert(DrlAwardOption).values(**_option(current, basis="explicit")))
        connection.execute(insert(DrlAwardOption).values(**_option(unknown_only)))
        rows = connection.execute(
            select(ACTIVITY_DRL_FILTER).order_by(
                ACTIVITY_DRL_FILTER.c.overall_basis, ACTIVITY_DRL_FILTER.c.basis
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        (activity, "mixed", "CAT1", "estimated"),
        (activity, "mixed", None, "explicit"),
        (other, "unknown", None, "unknown"),
    ]


def test_the_view_columns_match_the_description_m6_uses(pg_models_engine: Engine) -> None:
    with pg_models_engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'activity_drl_filter' ORDER BY ordinal_position"
            )
        ).all()
    assert columns == [
        ("activity_id", "uuid"),
        ("overall_basis", "text"),
        ("category_code", "text"),
        ("basis", "text"),
    ]
    assert [c.name for c in ACTIVITY_DRL_FILTER.columns] == [name for name, _ in columns]


# --- database: score_entries and term_targets (deferred from chunk E) ----------------------


SCORE_CONSTRAINTS = {
    "pk_score_entries",
    "fk_score_entries_user_id_users",
    "fk_score_entries_term_id_terms",
    "fk_score_entries_regulation_version_id_regulation_versions",
    "fk_score_entries_participation_id_participations",
    "fk_score_entries_award_option_id_drl_award_options",
    "ck_score_entries_source_type_valid",
    "ck_score_entries_stage_valid",
    "ck_score_entries_points_nonnegative",
    "ck_score_entries_points_range",
    "ck_score_entries_stage_only_system_estimated",
}
TARGET_CONSTRAINTS = {
    "pk_term_targets",
    "fk_term_targets_user_id_users",
    "fk_term_targets_term_id_terms",
    "ck_term_targets_target_total_range",
}


def _score(user: object, term: object, version: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "user_id": user,
        "term_id": term,
        "category_code": "C1",
        "regulation_version_id": version,
        "source_type": "self_reported",
        "points": 10,
    }
    return values | over


def test_score_and_target_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "score_entries") == SCORE_CONSTRAINTS
    assert _db_names(pg_models_engine, "term_targets") == TARGET_CONSTRAINTS


def test_inv5_scores_are_not_negative_and_a_range_is_ordered(
    pg_models_engine: Engine, seed, violation
) -> None:
    user, term, version = seed.user(), seed.term(), seed.regulation()
    with pg_models_engine.begin() as connection:
        for points in (0, 5, Decimal("12.50")):
            connection.execute(
                insert(ScoreEntry).values(**_score(user, term, version, points=points))
            )
        connection.execute(  # an estimated range: minimum 2, maximum 5 (equal is also fine)
            insert(ScoreEntry).values(
                **_score(
                    user, term, version, source_type="system_estimated", points=2, points_max=5
                )
            )
        )
        connection.execute(
            insert(ScoreEntry).values(**_score(user, term, version, points=3, points_max=3))
        )
        row = connection.execute(
            select(ScoreEntry).where(ScoreEntry.points == Decimal("12.50"))
        ).one()
    assert row.points == Decimal("12.50") and row.points_max is None
    assert row.superseded is False and row.stage is None and row.note is None
    assert row.participation_id is None and row.award_option_id is None
    assert row.created_at.tzinfo is not None and row.updated_at.tzinfo is not None
    for column, value, name in (
        ("points", -1, "ck_score_entries_points_nonnegative"),
        ("points", Decimal("-0.01"), "ck_score_entries_points_nonnegative"),
    ):
        diag = violation(
            pg_models_engine,
            insert(ScoreEntry).values(**_score(user, term, version, **{column: value})),
        )
        assert diag.constraint_name == name
    diag = violation(
        pg_models_engine,
        insert(ScoreEntry).values(**_score(user, term, version, points=5, points_max=4)),
    )
    assert diag.constraint_name == "ck_score_entries_points_range"
    too_big = insert(ScoreEntry).values(**_score(user, term, version, points=1000))
    with pytest.raises(DBAPIError), pg_models_engine.begin() as connection:  # numeric(5,2)
        connection.execute(too_big)


def test_score_source_stage_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    user, term, version = seed.user(), seed.term(), seed.regulation()
    for source in enum_values(ScoreSource):
        with pg_models_engine.begin() as connection:
            connection.execute(
                insert(ScoreEntry).values(**_score(user, term, version, source_type=source))
            )
    for stage in enum_values(ScoreStage):  # stage is allowed on system_estimated entries
        with pg_models_engine.begin() as connection:
            connection.execute(
                insert(ScoreEntry).values(
                    **_score(user, term, version, source_type="system_estimated", stage=stage)
                )
            )
    diag = violation(
        pg_models_engine,
        insert(ScoreEntry).values(**_score(user, term, version, source_type="guess")),
    )
    assert diag.constraint_name == "ck_score_entries_source_type_valid"
    diag = violation(
        pg_models_engine,
        insert(ScoreEntry).values(
            **_score(user, term, version, source_type="system_estimated", stage="done")
        ),
    )
    assert diag.constraint_name == "ck_score_entries_stage_valid"
    for source in ("self_reported", "official"):  # decision 5 of chunk E: stage only for estimates
        diag = violation(
            pg_models_engine,
            insert(ScoreEntry).values(
                **_score(user, term, version, source_type=source, stage="planned")
            ),
        )
        assert diag.constraint_name == "ck_score_entries_stage_only_system_estimated"
    base = _score(user, term, version)
    for column in (
        "user_id",
        "term_id",
        "category_code",
        "regulation_version_id",
        "source_type",
        "points",
    ):
        values = dict(base)
        del values[column]
        assert (
            violation(pg_models_engine, insert(ScoreEntry).values(**values)).column_name == column
        )


def test_one_system_estimated_entry_per_participation_and_award_option(
    pg_models_engine: Engine, seed, violation
) -> None:
    """The partial unique index that makes `sync_participation_scores` idempotent."""
    user, term, version = seed.user(), seed.term(), seed.regulation()
    activity = seed.activity()
    evaluation = seed.evaluation(activity, version)
    pid = seed.participation(user, activity, term)
    other_pid = seed.participation(seed.user(), activity, term)
    with pg_models_engine.begin() as connection:
        option_a, option_b = (
            connection.execute(
                insert(DrlAwardOption).values(**_option(evaluation)).returning(DrlAwardOption.id)
            ).scalar_one()
            for _ in range(2)
        )

    def estimated(participation: object, option: object, **over: object) -> dict[str, object]:
        values = _score(
            user,
            term,
            version,
            source_type="system_estimated",
            participation_id=participation,
            award_option_id=option,
        )
        return values | over

    with pg_models_engine.begin() as connection:
        connection.execute(insert(ScoreEntry).values(**estimated(pid, option_a)))
        connection.execute(insert(ScoreEntry).values(**estimated(pid, option_b)))  # other option
        connection.execute(insert(ScoreEntry).values(**estimated(other_pid, option_a)))  # other pid
        # the index covers system_estimated rows only
        connection.execute(
            insert(ScoreEntry).values(**estimated(pid, option_a, source_type="self_reported"))
        )
        # NULLs are distinct, so entries without a participation never collide
        for _ in range(2):
            connection.execute(insert(ScoreEntry).values(**estimated(None, None)))
    diag = violation(pg_models_engine, insert(ScoreEntry).values(**estimated(pid, option_a)))
    assert diag.constraint_name == "uq_score_entries_system_estimated"


def test_score_foreign_keys(pg_models_engine: Engine, seed, violation) -> None:
    user, other, term = seed.user(), seed.user(), seed.term()
    version, activity = seed.regulation(), seed.activity()
    evaluation = seed.evaluation(activity, version)
    pid = seed.participation(user, activity, term)
    # A term and a regulation version that ONLY a score entry refers to, so the RESTRICT below
    # is the score's own rule and not the one of participations or drl_evaluations.
    score_term, score_version = seed.term(), seed.regulation()
    with pg_models_engine.begin() as connection:
        option = connection.execute(
            insert(DrlAwardOption).values(**_option(evaluation)).returning(DrlAwardOption.id)
        ).scalar_one()
        connection.execute(
            insert(ScoreEntry).values(
                **_score(
                    user,
                    term,
                    version,
                    source_type="system_estimated",
                    participation_id=pid,
                    award_option_id=option,
                )
            )
        )
        connection.execute(insert(ScoreEntry).values(**_score(other, score_term, score_version)))
    # RESTRICT: neither the term nor the regulation version of a score can be deleted
    diag = violation(pg_models_engine, text("DELETE FROM terms WHERE id = :i"), {"i": score_term})
    assert diag.constraint_name == "fk_score_entries_term_id_terms"
    diag = violation(
        pg_models_engine,
        text("DELETE FROM regulation_versions WHERE id = :i"),
        {"i": score_version},
    )
    assert diag.constraint_name == "fk_score_entries_regulation_version_id_regulation_versions"
    with pg_models_engine.begin() as connection:
        # SET NULL: dropping the evaluation drops its options; the entry stays, unlinked
        connection.execute(text("DELETE FROM drl_evaluations WHERE id = :i"), {"i": evaluation})
        unlinked = connection.execute(
            select(ScoreEntry.award_option_id, ScoreEntry.participation_id).where(
                ScoreEntry.user_id == user
            )
        ).one()
        assert unlinked == (None, pid)
        # CASCADE: the participation takes its generated entries with it ...
        connection.execute(text("DELETE FROM participations WHERE id = :i"), {"i": pid})
        assert connection.execute(select(ScoreEntry.user_id)).scalars().all() == [other]
        # ... and the user takes all of theirs
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": other})
        assert connection.execute(text("SELECT count(*) FROM score_entries")).scalar_one() == 0


def test_term_targets(pg_models_engine: Engine, seed, violation) -> None:
    user, other, term, other_term = seed.user(), seed.user(), seed.term(), seed.term()
    with pg_models_engine.begin() as connection:
        connection.execute(insert(TermTarget).values(user_id=user, term_id=term))
        row = connection.execute(select(TermTarget)).one()
        assert row.target_total == Decimal("80.00") and row.per_category is None
        assert row.updated_at.tzinfo is not None
        for total in (0, 100, Decimal("72.50")):
            connection.execute(
                insert(TermTarget).values(user_id=seed.user(), term_id=term, target_total=total)
            )
        connection.execute(  # per-category targets are free-form JSON validated by M5
            insert(TermTarget).values(
                user_id=user, term_id=other_term, per_category={"C1": 18, "C2": 20.5}
            )
        )
        per_category = connection.execute(
            select(TermTarget.per_category).where(TermTarget.term_id == other_term)
        ).scalar_one()
    assert per_category == {"C1": 18, "C2": 20.5}
    diag = violation(pg_models_engine, insert(TermTarget).values(user_id=user, term_id=term))
    assert diag.constraint_name == "pk_term_targets"  # one target per (user, term)
    for total in (-1, Decimal("100.01")):
        diag = violation(
            pg_models_engine,
            insert(TermTarget).values(user_id=other, term_id=term, target_total=total),
        )
        assert diag.constraint_name == "ck_term_targets_target_total_range"
    with pg_models_engine.begin() as connection:  # CASCADE from the term and from the user
        connection.execute(text("DELETE FROM terms WHERE id = :i"), {"i": other_term})
        assert connection.execute(text("SELECT count(*) FROM term_targets")).scalar_one() == 4
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user})
        assert connection.execute(text("SELECT count(*) FROM term_targets")).scalar_one() == 3
