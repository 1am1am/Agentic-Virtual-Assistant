"""app/models/tracker.py: participations, evidence (docs/02 §4.8, owner M8)."""

import re
import uuid

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql

from app.contracts.enums import EvidenceKind, ParticipantRole, ParticipationStatus
from app.models import Base
from app.models.base import enum_values
from app.models.tracker import EVIDENCE_MAX_BYTES, Evidence, Participation

PG = postgresql.dialect()
TZ = "TIMESTAMP WITH TIME ZONE"


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _declared(model: type[Base]) -> set[str]:
    return {c.name for c in model.__table__.constraints}


def _check(model: type[Base], name: str) -> str:
    return next(c.sqltext.text for c in model.__table__.constraints if c.name == name)


def _rules(model: type[Base]) -> dict[str, tuple[str, str | None]]:
    return {
        fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in model.__table__.foreign_keys
    }


PARTICIPATION_CONSTRAINTS = {
    "pk_participations",
    "uq_participations_user_id_activity_id",
    "fk_participations_user_id_users",
    "fk_participations_activity_id_activities",
    "fk_participations_term_id_terms",
    "fk_participations_evaluation_id_at_planning_drl_evaluations",
    "ck_participations_status_valid",
    "ck_participations_role_valid",
}
EVIDENCE_CONSTRAINTS = {
    "pk_evidence",
    "fk_evidence_participation_id_participations",
    "fk_evidence_owner_id_users",
    "ck_evidence_kind_valid",
    "ck_evidence_size_bytes_range",
}


# --- structure (no database) --------------------------------------------------------------


def test_columns() -> None:
    assert _columns(Participation) == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "activity_id": ("UUID", False),
        "term_id": ("UUID", False),
        "status": ("TEXT", False),
        "role": ("TEXT", False),
        "selected_session_ids": ("UUID[]", False),
        "evaluation_id_at_planning": ("UUID", True),
        "has_evidence": ("BOOLEAN", False),
        "status_history": ("JSONB", False),
        "note": ("TEXT", True),
        "created_at": (TZ, False),
        "updated_at": (TZ, False),
    }
    assert _columns(Evidence) == {
        "id": ("UUID", False),
        "participation_id": ("UUID", False),
        "owner_id": ("UUID", False),
        "kind": ("TEXT", False),
        "text_or_url": ("TEXT", True),
        "storage_key": ("TEXT", True),
        "mime_type": ("TEXT", True),
        "size_bytes": ("INTEGER", True),
        "sha256": ("TEXT", True),
        "created_at": (TZ, False),
    }


def test_declared_constraints_and_enum_checks() -> None:
    assert _declared(Participation) == PARTICIPATION_CONSTRAINTS
    assert _declared(Evidence) == EVIDENCE_CONSTRAINTS
    expected = {
        (Participation, "status"): ParticipationStatus,
        (Participation, "role"): ParticipantRole,
        (Evidence, "kind"): EvidenceKind,
    }
    for (model, column), enum in expected.items():
        name = f"ck_{model.__tablename__}_{column}_valid"
        assert re.findall(r"'(\w+)'", _check(model, name)) == list(enum_values(enum))
    assert EVIDENCE_MAX_BYTES == 5_242_880
    assert _check(Evidence, "ck_evidence_size_bytes_range") == "size_bytes BETWEEN 0 AND 5242880"


def test_foreign_key_delete_rules() -> None:
    assert _rules(Participation) == {
        "user_id": ("users.id", "CASCADE"),
        "activity_id": ("activities.id", "CASCADE"),
        "term_id": ("terms.id", "RESTRICT"),
        "evaluation_id_at_planning": ("drl_evaluations.id", "SET NULL"),
    }
    assert _rules(Evidence) == {
        "participation_id": ("participations.id", "CASCADE"),
        "owner_id": ("users.id", "CASCADE"),
    }


def test_defaults_and_the_unique_constraint() -> None:
    columns = Participation.__table__.c
    assert columns.role.server_default.arg.text == "'participant'"
    assert columns.selected_session_ids.server_default.arg.text == "'{}'::uuid[]"
    assert columns.has_evidence.server_default.arg.text == "false"
    assert columns.status_history.server_default.arg.text == "'[]'::jsonb"
    unique = next(
        c for c in Participation.__table__.constraints if c.name.startswith("uq_participations")
    )
    assert [c.name for c in unique.columns] == ["user_id", "activity_id"]
    assert not Participation.__table__.indexes  # doc 02 lists no index beyond the UNIQUE
    assert not Evidence.__table__.indexes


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


def _evidence(participation: object, owner: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "participation_id": participation,
        "owner_id": owner,
        "kind": "note",
        "text_or_url": "Ảnh check-in đã gửi cho BTC",
    }
    return values | over


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "participations") == PARTICIPATION_CONSTRAINTS
    assert _db_names(pg_models_engine, "evidence") == EVIDENCE_CONSTRAINTS


def test_inv4_one_participation_per_user_per_activity(
    pg_models_engine: Engine, seed, violation
) -> None:
    user, other, term = seed.user(), seed.user(), seed.term()
    activity, another_activity = seed.activity(), seed.activity()
    seed.participation(user, activity, term)
    seed.participation(other, activity, term)  # another user, same activity
    seed.participation(user, another_activity, term)  # same user, another activity
    diag = violation(
        pg_models_engine,
        insert(Participation).values(
            user_id=user, activity_id=activity, term_id=term, status="interested"
        ),
    )
    assert diag.constraint_name == "uq_participations_user_id_activity_id"


def test_participation_defaults_and_json_roundtrip(pg_models_engine: Engine, seed) -> None:
    user, term, activity = seed.user(), seed.term(), seed.activity()
    pid = seed.participation(user, activity, term, status="interested")
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(Participation).where(Participation.id == pid)).one()
    assert row.role == "participant" and row.selected_session_ids == []
    assert row.has_evidence is False and row.status_history == [] and row.note is None
    assert row.evaluation_id_at_planning is None
    assert row.created_at.tzinfo is not None and row.updated_at.tzinfo is not None
    sessions = [uuid.uuid4(), uuid.uuid4()]
    history = [
        {"status": "interested", "at": "2026-11-17T01:00:00Z"},
        {"status": "planned", "at": "2026-11-18T01:00:00Z"},
    ]
    with pg_models_engine.begin() as connection:
        connection.execute(
            Participation.__table__.update()
            .where(Participation.id == pid)
            .values(selected_session_ids=sessions, status_history=history, note="Đi cùng bạn")
        )
        row = connection.execute(select(Participation).where(Participation.id == pid)).one()
    assert row.selected_session_ids == sessions  # uuid[] gives UUID objects back
    assert row.status_history == history and row.note == "Đi cùng bạn"


def test_participation_enums_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    user, term = seed.user(), seed.term()
    for status in enum_values(ParticipationStatus):
        seed.participation(user, seed.activity(), term, status=status)
    for role in enum_values(ParticipantRole):
        seed.participation(user, seed.activity(), term, role=role)
    base = {
        "user_id": user,
        "activity_id": seed.activity(),
        "term_id": term,
        "status": "planned",
    }
    for column, value in (("status", "done"), ("role", "boss")):
        diag = violation(pg_models_engine, insert(Participation).values(**(base | {column: value})))
        assert diag.constraint_name == f"ck_participations_{column}_valid"
    for column in base:
        values = dict(base)
        del values[column]
        assert (
            violation(pg_models_engine, insert(Participation).values(**values)).column_name
            == column
        )


def test_participation_foreign_keys(pg_models_engine: Engine, seed, violation) -> None:
    user, other, term = seed.user(), seed.user(), seed.term()
    activity, kept_activity = seed.activity(), seed.activity()
    version = seed.regulation()
    evaluation = seed.evaluation(activity, version)
    planned = seed.participation(user, activity, term, evaluation_id_at_planning=evaluation)
    seed.participation(other, kept_activity, term)
    # RESTRICT: a term in use cannot be deleted
    diag = violation(pg_models_engine, text("DELETE FROM terms WHERE id = :i"), {"i": term})
    assert diag.constraint_name.startswith("fk_participations_term_id_terms")
    with pg_models_engine.begin() as connection:
        # SET NULL: the evaluation snapshot may disappear (docs/02 §4.8)
        connection.execute(text("DELETE FROM drl_evaluations WHERE id = :i"), {"i": evaluation})
        linked = connection.execute(
            select(Participation.evaluation_id_at_planning).where(Participation.id == planned)
        ).scalar_one()
        assert linked is None
        # CASCADE from the activity and from the user
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity})
        assert connection.execute(text("SELECT count(*) FROM participations")).scalar_one() == 1
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": other})
        assert connection.execute(text("SELECT count(*) FROM participations")).scalar_one() == 0
    ghost = uuid.uuid4()
    diag = violation(
        pg_models_engine,
        insert(Participation).values(
            user_id=ghost, activity_id=kept_activity, term_id=term, status="planned"
        ),
    )
    assert diag.constraint_name == "fk_participations_user_id_users"


def test_evidence_kinds_and_defaults(pg_models_engine: Engine, seed, violation) -> None:
    user, term, activity = seed.user(), seed.term(), seed.activity()
    pid = seed.participation(user, activity, term)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(Evidence).values(**_evidence(pid, user)))
        connection.execute(
            insert(Evidence).values(
                **_evidence(pid, user, kind="link", text_or_url="https://example.com/proof")
            )
        )
        connection.execute(  # P1 file evidence: no text, a storage key and a size
            insert(Evidence).values(
                **_evidence(
                    pid,
                    user,
                    kind="file",
                    text_or_url=None,
                    storage_key="a1b2c3",
                    mime_type="image/png",
                    size_bytes=1024,
                    sha256="0" * 64,
                )
            )
        )
        rows = connection.execute(select(Evidence).order_by(Evidence.kind)).all()
    assert [r.kind for r in rows] == ["file", "link", "note"]
    note = rows[2]
    assert note.storage_key is None and note.size_bytes is None and note.sha256 is None
    assert note.created_at.tzinfo is not None
    diag = violation(pg_models_engine, insert(Evidence).values(**_evidence(pid, user, kind="x")))
    assert diag.constraint_name == "ck_evidence_kind_valid"
    for kind in enum_values(EvidenceKind):  # every enum member is accepted
        with pg_models_engine.begin() as connection:
            connection.execute(insert(Evidence).values(**_evidence(pid, user, kind=kind)))


def test_evidence_size_limit_is_five_mebibytes(pg_models_engine: Engine, seed, violation) -> None:
    user, term, activity = seed.user(), seed.term(), seed.activity()
    pid = seed.participation(user, activity, term)
    for size in (0, 1, EVIDENCE_MAX_BYTES):
        with pg_models_engine.begin() as connection:
            connection.execute(insert(Evidence).values(**_evidence(pid, user, size_bytes=size)))
    for size in (-1, EVIDENCE_MAX_BYTES + 1):
        diag = violation(
            pg_models_engine, insert(Evidence).values(**_evidence(pid, user, size_bytes=size))
        )
        assert diag.constraint_name == "ck_evidence_size_bytes_range"


def test_evidence_not_null_and_cascades(pg_models_engine: Engine, seed, violation) -> None:
    user, other, term = seed.user(), seed.user(), seed.term()
    first, second = seed.activity(), seed.activity()
    kept = seed.participation(user, first, term)
    gone = seed.participation(other, second, term)
    base = _evidence(kept, user)
    for column in ("participation_id", "owner_id", "kind"):
        values = dict(base)
        del values[column]
        assert violation(pg_models_engine, insert(Evidence).values(**values)).column_name == column
    diag = violation(pg_models_engine, insert(Evidence).values(**_evidence(uuid.uuid4(), user)))
    assert diag.constraint_name == "fk_evidence_participation_id_participations"
    with pg_models_engine.begin() as connection:
        connection.execute(insert(Evidence).values(**_evidence(kept, user)))
        connection.execute(insert(Evidence).values(**_evidence(gone, other)))
        connection.execute(text("DELETE FROM participations WHERE id = :i"), {"i": gone})
        assert connection.execute(text("SELECT count(*) FROM evidence")).scalar_one() == 1
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user})  # owner + parent
        assert connection.execute(text("SELECT count(*) FROM evidence")).scalar_one() == 0
