"""app/models/profile.py: terms, student_profiles, busy_slots (docs/02 §4.8, owner M8)."""

import re
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.contracts.enums import BusySlotKind, BusySlotSource
from app.models import Base
from app.models.base import enum_values
from app.models.profile import BusySlot, StudentProfile, Term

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


TERM_CONSTRAINTS = {"pk_terms", "uq_terms_code", "ck_terms_date_range"}
PROFILE_CONSTRAINTS = {
    "pk_student_profiles",
    "fk_student_profiles_user_id_users",
    "fk_student_profiles_current_term_id_terms",
}
SLOT_CONSTRAINTS = {
    "pk_busy_slots",
    "fk_busy_slots_user_id_users",
    "fk_busy_slots_term_id_terms",
    "ck_busy_slots_kind_valid",
    "ck_busy_slots_source_valid",
    "ck_busy_slots_weekday_range",
    "ck_busy_slots_time_range",
    "ck_busy_slots_at_range",
    "ck_busy_slots_kind_fields",
}


# --- structure (no database) --------------------------------------------------------------


def test_columns() -> None:
    assert _columns(Term) == {
        "id": ("UUID", False),
        "code": ("TEXT", False),
        "name": ("TEXT", False),
        "start_date": ("DATE", False),
        "end_date": ("DATE", False),
        "is_current": ("BOOLEAN", False),
    }
    assert _columns(StudentProfile) == {
        "user_id": ("UUID", False),
        "faculty_code": ("TEXT", True),
        "cohort": ("TEXT", True),
        "preferred_campus_codes": ("TEXT[]", False),
        "preferred_formats": ("TEXT[]", False),
        "interest_tags": ("TEXT[]", False),
        "current_term_id": ("UUID", True),
        "onboarding_completed": ("BOOLEAN", False),
        "updated_at": (TZ, False),
    }
    assert _columns(BusySlot) == {
        "id": ("UUID", False),
        "user_id": ("UUID", False),
        "term_id": ("UUID", False),
        "kind": ("TEXT", False),
        "weekday": ("SMALLINT", True),
        "start_time": ("TIME WITHOUT TIME ZONE", True),
        "end_time": ("TIME WITHOUT TIME ZONE", True),
        "start_at": (TZ, True),
        "end_at": (TZ, True),
        "label": ("TEXT", True),
        "source": ("TEXT", False),
    }


def test_declared_constraints_and_enum_checks() -> None:
    assert _declared(Term) == TERM_CONSTRAINTS
    assert _declared(StudentProfile) == PROFILE_CONSTRAINTS
    assert _declared(BusySlot) == SLOT_CONSTRAINTS
    for column, enum in (("kind", BusySlotKind), ("source", BusySlotSource)):
        found = re.findall(r"'(\w+)'", _check(BusySlot, f"ck_busy_slots_{column}_valid"))
        assert found == list(enum_values(enum))
    assert _check(Term, "ck_terms_date_range") == "start_date <= end_date"
    assert _check(BusySlot, "ck_busy_slots_weekday_range") == "weekday BETWEEN 0 AND 6"
    assert _check(BusySlot, "ck_busy_slots_time_range") == "start_time < end_time"
    assert _check(BusySlot, "ck_busy_slots_at_range") == "start_at < end_at"


def test_foreign_key_delete_rules() -> None:
    assert _rules(StudentProfile) == {
        "user_id": ("users.id", "CASCADE"),
        "current_term_id": ("terms.id", "SET NULL"),
    }
    assert _rules(BusySlot) == {
        "user_id": ("users.id", "CASCADE"),
        "term_id": ("terms.id", "CASCADE"),
    }


def test_indexes_and_defaults() -> None:
    term_indexes = {i.name: str(CreateIndex(i).compile(dialect=PG)) for i in Term.__table__.indexes}
    assert set(term_indexes) == {"uq_terms_one_current"}
    assert term_indexes["uq_terms_one_current"].endswith("(is_current) WHERE is_current")
    slot_indexes = {
        i.name: str(CreateIndex(i).compile(dialect=PG)) for i in BusySlot.__table__.indexes
    }
    assert set(slot_indexes) == {"ix_busy_slots_user_id"}
    assert slot_indexes["ix_busy_slots_user_id"].endswith("(user_id)")
    profile = StudentProfile.__table__.c
    for name in ("preferred_campus_codes", "preferred_formats", "interest_tags"):
        assert profile[name].server_default.arg.text == "'{}'::text[]"
    assert profile.onboarding_completed.server_default.arg.text == "false"


def test_the_busy_slot_shape_check_follows_the_kind() -> None:
    sql = _check(BusySlot, "ck_busy_slots_kind_fields")
    weekly, one_off = sql.split(" OR ")
    assert "kind = 'weekly'" in weekly and "weekday IS NOT NULL" in weekly
    assert "start_at IS NULL" in weekly and "end_at IS NULL" in weekly
    assert "kind = 'one_off'" in one_off and "weekday IS NULL" in one_off
    assert "start_time IS NULL" in one_off and "start_at IS NOT NULL" in one_off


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


def _weekly(user: object, term: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "user_id": user,
        "term_id": term,
        "kind": "weekly",
        "weekday": 0,
        "start_time": time(7, 0),
        "end_time": time(9, 30),
        "source": "manual",
    }
    return values | over


def _one_off(user: object, term: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "user_id": user,
        "term_id": term,
        "kind": "one_off",
        "start_at": datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
        "end_at": datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
        "source": "manual",
    }
    return values | over


def test_constraint_names_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "terms") == TERM_CONSTRAINTS
    assert _db_names(pg_models_engine, "student_profiles") == PROFILE_CONSTRAINTS
    assert _db_names(pg_models_engine, "busy_slots") == SLOT_CONSTRAINTS


def test_terms_code_is_unique_and_the_dates_are_ordered(
    pg_models_engine: Engine, seed, violation
) -> None:
    seed.term(code="2026-2027-HK1")
    diag = violation(
        pg_models_engine,
        insert(Term).values(
            code="2026-2027-HK1",
            name="x",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 1, 1),
            is_current=False,
        ),
    )
    assert diag.constraint_name == "uq_terms_code"
    seed.term(start_date=date(2026, 9, 1), end_date=date(2026, 9, 1))  # one-day term is allowed
    diag = violation(
        pg_models_engine,
        insert(Term).values(
            code="BAD",
            name="x",
            start_date=date(2027, 1, 2),
            end_date=date(2027, 1, 1),
            is_current=False,
        ),
    )
    assert diag.constraint_name == "ck_terms_date_range"


def test_only_one_term_can_be_current(pg_models_engine: Engine, seed, violation) -> None:
    first = seed.term(is_current=True)
    for _ in range(3):  # any number of non-current terms
        seed.term()
    diag = violation(
        pg_models_engine,
        insert(Term).values(
            code="SECOND",
            name="x",
            start_date=date(2027, 2, 1),
            end_date=date(2027, 6, 1),
            is_current=True,
        ),
    )
    assert diag.constraint_name == "uq_terms_one_current"
    with pg_models_engine.begin() as connection:  # M8 switches the current term
        connection.execute(text("UPDATE terms SET is_current = false WHERE id = :i"), {"i": first})
    seed.term(is_current=True)


def test_terms_not_null(pg_models_engine: Engine, seed, violation) -> None:
    base = {
        "code": "T",
        "name": "n",
        "start_date": date(2026, 9, 1),
        "end_date": date(2027, 1, 1),
        "is_current": False,
    }
    for column in base:
        values = dict(base)
        del values[column]
        assert violation(pg_models_engine, insert(Term).values(**values)).column_name == column


def test_student_profile_defaults_roundtrip_and_cascades(
    pg_models_engine: Engine, seed, violation
) -> None:
    user, term = seed.user(), seed.term()
    with pg_models_engine.begin() as connection:
        connection.execute(insert(StudentProfile).values(user_id=user))
        row = connection.execute(select(StudentProfile)).one()
    assert row.faculty_code is None and row.cohort is None and row.current_term_id is None
    assert row.preferred_campus_codes == [] and row.preferred_formats == []
    assert row.interest_tags == [] and row.onboarding_completed is False
    assert row.updated_at.tzinfo is not None
    # one profile per user
    diag = violation(pg_models_engine, insert(StudentProfile).values(user_id=user))
    assert diag.constraint_name == "pk_student_profiles"
    # arrays and the term link round-trip
    with pg_models_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE student_profiles SET interest_tags = :tags, current_term_id = :t, "
                "faculty_code = 'CNTT', cohort = '2024', onboarding_completed = true"
            ),
            {"tags": ["volunteer", "sports"], "t": term},
        )
        row = connection.execute(select(StudentProfile)).one()
    assert row.interest_tags == ["volunteer", "sports"] and row.current_term_id == term
    # deleting the term only clears the link (SET NULL); deleting the user removes the profile
    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM terms WHERE id = :i"), {"i": term})
        assert connection.execute(select(StudentProfile.current_term_id)).scalar_one() is None
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user})
        assert connection.execute(text("SELECT count(*) FROM student_profiles")).scalar_one() == 0
    diag = violation(pg_models_engine, insert(StudentProfile).values(user_id=user))
    assert diag.constraint_name == "fk_student_profiles_user_id_users"


def test_updated_at_is_refreshed_by_the_orm(pg_models_engine: Engine, seed) -> None:
    user = seed.user()
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(StudentProfile).values(user_id=user, updated_at=long_ago))
    with Session(pg_models_engine) as session:
        profile = session.get(StudentProfile, user)
        profile.faculty_code = "CNTT"
        session.commit()
        session.refresh(profile)
        assert profile.updated_at > long_ago + timedelta(days=365)


def test_valid_busy_slots_of_both_kinds(pg_models_engine: Engine, seed) -> None:
    user, term = seed.user(), seed.term()
    with pg_models_engine.begin() as connection:
        for weekday in range(7):  # 0 = Monday ... 6 = Sunday
            connection.execute(insert(BusySlot).values(**_weekly(user, term, weekday=weekday)))
        connection.execute(insert(BusySlot).values(**_one_off(user, term, label="Họp nhóm")))
        connection.execute(
            insert(BusySlot).values(**_weekly(user, term, source="timetable_import", label="CTDL"))
        )
        rows = connection.execute(select(BusySlot).order_by(BusySlot.kind)).all()
    assert len(rows) == 9
    weekly = next(r for r in rows if r.kind == "weekly")
    assert (weekly.start_at, weekly.end_at) == (None, None)
    one_off = next(r for r in rows if r.kind == "one_off")
    assert (one_off.weekday, one_off.start_time, one_off.end_time) == (None, None, None)
    assert one_off.start_at.tzinfo is not None and one_off.label == "Họp nhóm"


def test_inv8_busy_ranges_must_be_valid(pg_models_engine: Engine, seed, violation) -> None:
    user, term = seed.user(), seed.term()
    for values, name in (
        (_weekly(user, term, start_time=time(9, 0), end_time=time(9, 0)), "time_range"),
        (
            _weekly(user, term, start_time=time(22, 0), end_time=time(2, 0)),
            "time_range",
        ),  # overnight
        (_weekly(user, term, weekday=7), "weekday_range"),
        (_weekly(user, term, weekday=-1), "weekday_range"),
        (_one_off(user, term, end_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC)), "at_range"),
        (_one_off(user, term, end_at=datetime(2026, 11, 20, 7, 0, tzinfo=UTC)), "at_range"),
    ):
        diag = violation(pg_models_engine, insert(BusySlot).values(**values))
        assert diag.constraint_name == f"ck_busy_slots_{name}", values


def test_a_busy_slot_has_the_shape_of_its_kind(pg_models_engine: Engine, seed, violation) -> None:
    user, term = seed.user(), seed.term()
    wrong_shapes = (
        _weekly(user, term, weekday=None),  # weekly without a weekday
        _weekly(user, term, start_time=None, end_time=None),  # weekly without times
        _weekly(user, term, start_time=None),
        _weekly(user, term, start_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC)),  # mixed shapes
        _one_off(user, term, weekday=2),
        _one_off(user, term, start_time=time(8, 0), end_time=time(9, 0)),
        _one_off(user, term, end_at=None),  # one-off without an end
        _one_off(user, term, start_at=None, end_at=None),
    )
    for values in wrong_shapes:
        diag = violation(pg_models_engine, insert(BusySlot).values(**values))
        assert diag.constraint_name == "ck_busy_slots_kind_fields", values


def test_busy_slot_enums_and_not_null(pg_models_engine: Engine, seed, violation) -> None:
    user, term = seed.user(), seed.term()
    for source in enum_values(BusySlotSource):
        with pg_models_engine.begin() as connection:
            connection.execute(insert(BusySlot).values(**_weekly(user, term, source=source)))
    diag = violation(
        pg_models_engine, insert(BusySlot).values(**_weekly(user, term, source="google"))
    )
    assert diag.constraint_name == "ck_busy_slots_source_valid"
    # An unknown kind also breaks the shape check, and Postgres reports one of the two.
    diag = violation(pg_models_engine, insert(BusySlot).values(**_weekly(user, term, kind="daily")))
    assert diag.constraint_name in {"ck_busy_slots_kind_valid", "ck_busy_slots_kind_fields"}
    base = _weekly(user, term)
    for column in ("user_id", "term_id", "kind", "source"):
        values = dict(base)
        del values[column]
        assert violation(pg_models_engine, insert(BusySlot).values(**values)).column_name == column


def test_busy_slots_follow_their_user_and_term(pg_models_engine: Engine, seed) -> None:
    user, other, term, other_term = seed.user(), seed.user(), seed.term(), seed.term()
    with pg_models_engine.begin() as connection:
        for owner, term_id in ((user, term), (user, other_term), (other, term)):
            connection.execute(insert(BusySlot).values(**_weekly(owner, term_id)))
        connection.execute(text("DELETE FROM terms WHERE id = :i"), {"i": other_term})
        assert connection.execute(text("SELECT count(*) FROM busy_slots")).scalar_one() == 2
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user})
        remaining = connection.execute(select(BusySlot.user_id)).scalars().all()
    assert remaining == [other]
