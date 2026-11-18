"""app/models/recommendation.py: hidden_activities (docs/02 §4.7, owner M7)."""

import uuid

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql

from app.models.recommendation import HiddenActivity

PG = postgresql.dialect()
CONSTRAINTS = {
    "pk_hidden_activities",
    "fk_hidden_activities_user_id_users",
    "fk_hidden_activities_activity_id_activities",
}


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


def test_structure() -> None:
    table: object = HiddenActivity.__table__
    assert {c.name: (c.type.compile(dialect=PG), c.nullable) for c in table.columns} == {
        "user_id": ("UUID", False),
        "activity_id": ("UUID", False),
        "created_at": ("TIMESTAMP WITH TIME ZONE", False),
    }
    assert [c.name for c in table.primary_key.columns] == ["user_id", "activity_id"]
    assert {c.name for c in table.constraints} == CONSTRAINTS
    assert {fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in table.foreign_keys} == {
        "user_id": ("users.id", "CASCADE"),
        "activity_id": ("activities.id", "CASCADE"),
    }
    assert not table.indexes


def test_a_student_hides_an_activity_once(pg_models_engine: Engine, seed, violation) -> None:
    assert _db_names(pg_models_engine, "hidden_activities") == CONSTRAINTS
    user, other, activity = seed.user(), seed.user(), seed.activity()
    with pg_models_engine.begin() as connection:
        connection.execute(insert(HiddenActivity).values(user_id=user, activity_id=activity))
        connection.execute(insert(HiddenActivity).values(user_id=other, activity_id=activity))
        connection.execute(insert(HiddenActivity).values(user_id=user, activity_id=seed.activity()))
        row = connection.execute(
            select(HiddenActivity).where(HiddenActivity.user_id == other)
        ).one()
    assert row.created_at.tzinfo is not None
    diag = violation(
        pg_models_engine, insert(HiddenActivity).values(user_id=user, activity_id=activity)
    )
    assert diag.constraint_name == "pk_hidden_activities"


def test_hidden_rows_need_a_user_and_an_activity_and_follow_them(
    pg_models_engine: Engine, seed, violation
) -> None:
    user, other, activity, kept = seed.user(), seed.user(), seed.activity(), seed.activity()
    for values, name in (
        ({"user_id": uuid.uuid4(), "activity_id": activity}, "fk_hidden_activities_user_id_users"),
        (
            {"user_id": user, "activity_id": uuid.uuid4()},
            "fk_hidden_activities_activity_id_activities",
        ),
    ):
        assert (
            violation(pg_models_engine, insert(HiddenActivity).values(**values)).constraint_name
            == name
        )
    for column, other_column in (("user_id", "activity_id"), ("activity_id", "user_id")):
        # both columns are primary-key columns, so the omitted one is checked with plain SQL
        statement = text(f"INSERT INTO hidden_activities ({other_column}) VALUES (:v)")
        value = {"v": activity if other_column == "activity_id" else user}
        assert violation(pg_models_engine, statement, value).column_name == column
    with pg_models_engine.begin() as connection:
        connection.execute(insert(HiddenActivity).values(user_id=user, activity_id=activity))
        connection.execute(insert(HiddenActivity).values(user_id=other, activity_id=kept))
        connection.execute(insert(HiddenActivity).values(user_id=other, activity_id=activity))
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity})
        assert connection.execute(select(HiddenActivity.activity_id)).scalars().all() == [kept]
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": other})
        assert connection.execute(text("SELECT count(*) FROM hidden_activities")).scalar_one() == 0
