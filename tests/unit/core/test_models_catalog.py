"""app/models/catalog.py: activities, activity_sessions, activity_source_links, activity_revisions.

Structure tests need no database; the behaviour tests use a throwaway PostgreSQL database
(conftest.py), including pgvector, GIN and pg_trgm.
"""

import re
import uuid
from datetime import date

import pytest
from sqlalchemy import Engine, insert, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateTable

from app.contracts.enums import (
    ActivityFormat,
    ActivityStatus,
    AttendanceRequirement,
    ConfidenceLevel,
    RejectReason,
    RevisionReason,
    ValueSource,
)
from app.models import Base
from app.models.base import enum_values
from app.models.catalog import (
    ACTIVITY_DRL_FILTER,
    EMBEDDING_DIMENSIONS,
    Activity,
    ActivityRevision,
    ActivitySession,
    ActivitySourceLink,
)
from app.models.ingestion import RawAnnouncement
from app.models.platform import User

PG = postgresql.dialect()
TZ = "TIMESTAMP WITH TIME ZONE"

ACTIVITY_COLUMNS = {
    "id": ("UUID", False),
    "title": ("TEXT", False),
    "summary": ("TEXT", True),
    "organizer": ("TEXT", True),
    "format": ("TEXT", True),
    "location_text": ("TEXT", True),
    "campus_code": ("TEXT", True),
    "online_platform": ("TEXT", True),
    "start_at": (TZ, True),
    "start_has_time": ("BOOLEAN", False),
    "end_at": (TZ, True),
    "attendance_requirement": ("TEXT", False),
    "registration_url": ("TEXT", True),
    "registration_deadline": (TZ, True),
    "eligibility": ("JSONB", False),
    "roles_offered": ("TEXT[]", False),
    "required_evidence": ("TEXT", True),
    "tags": ("TEXT[]", False),
    "explicit_drl": ("JSONB", False),
    "status": ("TEXT", False),
    "schedule_postponed": ("BOOLEAN", False),
    "reject_reason": ("TEXT", True),
    "merged_into_id": ("UUID", True),
    "confidence_level": ("TEXT", False),
    "missing_fields": ("TEXT[]", False),
    "warnings": ("JSONB", False),
    "uncertain_fields": ("JSONB", False),
    "year_inferred": ("BOOLEAN", False),
    "field_evidence": ("JSONB", False),
    "field_sources": ("JSONB", False),
    "confirmed_by": ("UUID", True),
    "confirmed_at": (TZ, True),
    "embedding": ("VECTOR(768)", True),
    "canonical_url": ("TEXT", True),
    "created_by": ("UUID", True),
    "last_retrieved_at": (TZ, True),
    "created_at": (TZ, False),
    "updated_at": (TZ, False),
}
SESSION_COLUMNS = {
    "id": ("UUID", False),
    "activity_id": ("UUID", False),
    "label": ("TEXT", True),
    "start_at": (TZ, True),
    "start_has_time": ("BOOLEAN", False),
    "end_at": (TZ, True),
    "location_text": ("TEXT", True),
    "campus_code": ("TEXT", True),
    "position": ("INTEGER", False),
}
LINK_COLUMNS = {
    "id": ("UUID", False),
    "activity_id": ("UUID", False),
    "raw_announcement_id": ("UUID", False),
    "url": ("TEXT", True),
    "first_seen_at": (TZ, False),
    "last_seen_at": (TZ, False),
}
REVISION_COLUMNS = {
    "id": ("UUID", False),
    "activity_id": ("UUID", False),
    "changes": ("JSONB", False),
    "value_source": ("TEXT", False),
    "is_significant": ("BOOLEAN", False),
    "drl_relevant": ("BOOLEAN", False),
    "change_summary": ("TEXT", True),
    "source_raw_announcement_id": ("UUID", True),
    "changed_by": ("UUID", True),
    "reason": ("TEXT", False),
    "created_at": (TZ, False),
}
ACTIVITY_CONSTRAINTS = {
    "pk_activities",
    "fk_activities_merged_into_id_activities",
    "fk_activities_confirmed_by_users",
    "fk_activities_created_by_users",
    "ck_activities_format_valid",
    "ck_activities_attendance_requirement_valid",
    "ck_activities_status_valid",
    "ck_activities_reject_reason_valid",
    "ck_activities_confidence_level_valid",
}
ACTIVITY_INDEXES = {
    "ix_activities_status_start_at": "(status, start_at)",
    "ix_activities_created_by_status": "(created_by, status)",
    "ix_activities_canonical_url": "(canonical_url)",
    "ix_activities_tags": "USING gin (tags)",
    "ix_activities_embedding": "USING hnsw (embedding vector_cosine_ops)",
    "ix_activities_title_trgm": "USING gin (title gin_trgm_ops)",
}


def _columns(model: type[Base]) -> dict[str, tuple[str, bool]]:
    return {c.name: (c.type.compile(dialect=PG), c.nullable) for c in model.__table__.columns}


def _ddl_constraints(model: type[Base]) -> set[str]:
    return set(
        re.findall(r"CONSTRAINT (\w+)", str(CreateTable(model.__table__).compile(dialect=PG)))
    )


# --- structure (no database) --------------------------------------------------------------


def test_columns() -> None:
    assert _columns(Activity) == ACTIVITY_COLUMNS
    assert _columns(ActivitySession) == SESSION_COLUMNS
    assert _columns(ActivitySourceLink) == LINK_COLUMNS
    assert _columns(ActivityRevision) == REVISION_COLUMNS
    assert EMBEDDING_DIMENSIONS == 768


def test_enum_checks_come_from_the_enums() -> None:
    expected = {
        ("activities", "format"): ActivityFormat,
        ("activities", "attendance_requirement"): AttendanceRequirement,
        ("activities", "status"): ActivityStatus,
        ("activities", "reject_reason"): RejectReason,
        ("activities", "confidence_level"): ConfidenceLevel,
        ("activity_revisions", "value_source"): ValueSource,
        ("activity_revisions", "reason"): RevisionReason,
    }
    for (table, column), enum in expected.items():
        check = next(
            c.sqltext.text
            for c in Base.metadata.tables[table].constraints
            if c.name == f"ck_{table}_{column}_valid"
        )
        assert re.findall(r"'(\w+)'", check) == list(enum_values(enum))


def test_declared_constraints_and_indexes() -> None:
    assert _ddl_constraints(Activity) == ACTIVITY_CONSTRAINTS
    assert {i.name for i in Activity.__table__.indexes} == set(ACTIVITY_INDEXES)
    assert _ddl_constraints(ActivitySession) == {
        "pk_activity_sessions",
        "fk_activity_sessions_activity_id_activities",
    }
    assert [i.name for i in ActivitySession.__table__.indexes] == [
        "ix_activity_sessions_activity_id"
    ]
    assert _ddl_constraints(ActivitySourceLink) == {
        "pk_activity_source_links",
        "fk_activity_source_links_activity_id_activities",
        "fk_activity_source_links_raw_announcement_id_raw_announcements",
        "uq_activity_source_links_activity_id_raw_announcement_id",
    }
    assert ActivityRevision.__table__.indexes
    assert [i.name for i in ActivityRevision.__table__.indexes] == [
        "ix_activity_revisions_activity_id"
    ]


def test_foreign_key_delete_rules() -> None:
    def rules(model: type[Base]) -> dict[str, tuple[str, str | None]]:
        return {
            fk.parent.name: (fk.target_fullname, fk.ondelete) for fk in model.__table__.foreign_keys
        }

    assert rules(Activity) == {
        "merged_into_id": ("activities.id", "SET NULL"),
        "confirmed_by": ("users.id", "SET NULL"),
        "created_by": ("users.id", "SET NULL"),
    }
    assert rules(ActivitySession) == {"activity_id": ("activities.id", "CASCADE")}
    assert rules(ActivitySourceLink) == {
        "activity_id": ("activities.id", "CASCADE"),
        "raw_announcement_id": ("raw_announcements.id", "CASCADE"),
    }
    assert rules(ActivityRevision) == {
        "activity_id": ("activities.id", "CASCADE"),
        "source_raw_announcement_id": ("raw_announcements.id", "SET NULL"),
        "changed_by": ("users.id", "SET NULL"),
    }


def test_view_description_is_not_part_of_base_metadata() -> None:
    assert "activity_drl_filter" not in Base.metadata.tables
    assert [c.name for c in ACTIVITY_DRL_FILTER.columns] == [
        "activity_id",
        "overall_basis",
        "category_code",
        "basis",
    ]
    assert ACTIVITY_DRL_FILTER.metadata is not Base.metadata


# --- database ------------------------------------------------------------------------------


def _activity(**over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "title": "Hiến máu nhân đạo",
        "status": "published",
        "confidence_level": "high",
    }
    return values | over


def _add_activity(engine: Engine, **over: object) -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(Activity).values(**_activity(**over)).returning(Activity.id)
        ).scalar_one()


def _add_raw(engine: Engine) -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(RawAnnouncement)
            .values(
                input_type="text",
                reference_date=date(2026, 11, 16),
                fetch_status="not_applicable",
                status="received",
            )
            .returning(RawAnnouncement.id)
        ).scalar_one()


def _add_user(engine: Engine, email: str = "a@example.com") -> uuid.UUID:
    with engine.begin() as connection:
        return connection.execute(
            insert(User).values(email=email, password_hash="h").returning(User.id)
        ).scalar_one()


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


def test_constraint_names_and_index_definitions_in_the_database(pg_models_engine: Engine) -> None:
    assert _db_names(pg_models_engine, "activities") == ACTIVITY_CONSTRAINTS
    assert _db_names(pg_models_engine, "activity_sessions") == _ddl_constraints(ActivitySession)
    assert _db_names(pg_models_engine, "activity_source_links") == _ddl_constraints(
        ActivitySourceLink
    )
    assert _db_names(pg_models_engine, "activity_revisions") == _ddl_constraints(ActivityRevision)
    with pg_models_engine.connect() as connection:
        indexes = dict(
            connection.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'activities'")
            ).all()
        )
    for name, fragment in ACTIVITY_INDEXES.items():
        assert fragment in indexes[name], name


def test_activity_defaults(pg_models_engine: Engine) -> None:
    activity_id = _add_activity(pg_models_engine)
    with pg_models_engine.connect() as connection:
        row = connection.execute(select(Activity).where(Activity.id == activity_id)).one()
    assert row.start_has_time is False and row.year_inferred is False
    assert row.attendance_requirement == "unknown"
    assert row.eligibility == {} and row.field_evidence == {} and row.field_sources == {}
    assert row.explicit_drl == [] and row.warnings == [] and row.uncertain_fields == []
    assert row.roles_offered == [] and row.tags == [] and row.missing_fields == []
    assert row.embedding is None and row.merged_into_id is None
    assert row.created_at.tzinfo is not None and row.updated_at == row.created_at


def test_activity_accepts_every_enum_value(pg_models_engine: Engine) -> None:
    for column, enum in (
        ("format", ActivityFormat),
        ("attendance_requirement", AttendanceRequirement),
        ("status", ActivityStatus),
        ("reject_reason", RejectReason),
        ("confidence_level", ConfidenceLevel),
    ):
        for value in enum_values(enum):
            _add_activity(pg_models_engine, **{column: value})


def test_activity_rejects_unknown_values_and_nulls(pg_models_engine: Engine, violation) -> None:
    for column in (
        "format",
        "attendance_requirement",
        "status",
        "reject_reason",
        "confidence_level",
    ):
        diag = violation(pg_models_engine, insert(Activity).values(**_activity(**{column: "x"})))
        assert diag.constraint_name == f"ck_activities_{column}_valid"
    for column in ("title", "status", "confidence_level"):
        values = _activity()
        del values[column]
        assert violation(pg_models_engine, insert(Activity).values(**values)).column_name == column


def test_merged_into_is_set_null_and_users_are_unlinked(pg_models_engine: Engine) -> None:
    target = _add_activity(pg_models_engine, title="Target")
    user_id = _add_user(pg_models_engine)
    source = _add_activity(
        pg_models_engine,
        title="Source",
        merged_into_id=target,
        status="rejected",
        reject_reason="merged",
        created_by=user_id,
        confirmed_by=user_id,
    )
    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": target})
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user_id})
        row = connection.execute(select(Activity).where(Activity.id == source)).one()
    assert (row.merged_into_id, row.created_by, row.confirmed_by) == (None, None, None)


def test_embedding_round_trip_and_cosine_ordering(pg_models_engine: Engine) -> None:
    near = [1.0] + [0.0] * 767
    far = [0.0] * 767 + [1.0]
    near_id = _add_activity(pg_models_engine, title="near", embedding=near)
    _add_activity(pg_models_engine, title="far", embedding=far)
    with pg_models_engine.connect() as connection:
        stored = connection.execute(
            select(Activity.embedding).where(Activity.id == near_id)
        ).scalar_one()
        nearest = connection.execute(
            select(Activity.title).order_by(Activity.embedding.cosine_distance(near)).limit(1)
        ).scalar_one()
    assert [round(float(x), 3) for x in stored][:2] == [1.0, 0.0] and len(stored) == 768
    assert nearest == "near"


def test_embedding_with_the_wrong_dimension_is_rejected(pg_models_engine: Engine) -> None:
    with pytest.raises(DBAPIError), pg_models_engine.begin() as connection:
        connection.execute(insert(Activity).values(**_activity(embedding=[0.5] * 767)))


def test_tags_and_title_queries_return_the_expected_rows(pg_models_engine: Engine) -> None:
    _add_activity(pg_models_engine, title="Ngày hội hiến máu", tags=["blood_donation", "volunteer"])
    _add_activity(pg_models_engine, title="Hội thảo AI", tags=["academic_seminar"])
    with pg_models_engine.connect() as connection:
        by_tag = (
            connection.execute(
                select(Activity.title).where(Activity.tags.contains(["blood_donation"]))
            )
            .scalars()
            .all()
        )
        by_title = (
            connection.execute(
                text("SELECT title FROM activities WHERE title % :q"), {"q": "ngày hội hiến máu"}
            )
            .scalars()
            .all()
        )
    assert by_tag == ["Ngày hội hiến máu"]
    assert by_title == ["Ngày hội hiến máu"]


@pytest.mark.parametrize(
    ("index", "query"),
    [
        ("ix_activities_tags", "SELECT id FROM activities WHERE tags @> ARRAY['volunteer']"),
        ("ix_activities_title_trgm", "SELECT id FROM activities WHERE title % 'hien mau'"),
        (
            "ix_activities_embedding",
            "SELECT id FROM activities ORDER BY embedding <=> (SELECT embedding FROM activities "
            "LIMIT 1) LIMIT 1",
        ),
        ("ix_activities_status_start_at", "SELECT id FROM activities WHERE status = 'published'"),
        ("ix_activities_canonical_url", "SELECT id FROM activities WHERE canonical_url = 'x'"),
    ],
)
def test_the_planner_can_use_each_index(pg_models_engine: Engine, index: str, query: str) -> None:
    """With sequential scans disabled the plan must use the index (opclass and type are right)."""
    _add_activity(pg_models_engine, tags=["volunteer"], embedding=[1.0] + [0.0] * 767)
    with pg_models_engine.begin() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(connection.execute(text(f"EXPLAIN {query}")).scalars())
    assert index in plan, plan


def test_sessions_cascade_and_defaults(pg_models_engine: Engine, violation) -> None:
    activity_id = _add_activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(insert(ActivitySession).values(activity_id=activity_id, position=0))
        connection.execute(insert(ActivitySession).values(activity_id=activity_id, position=1))
        row = connection.execute(select(ActivitySession).limit(1)).one()
    assert row.start_has_time is False and row.label is None
    assert (
        violation(
            pg_models_engine, insert(ActivitySession).values(activity_id=activity_id)
        ).column_name
        == "position"
    )
    diag = violation(
        pg_models_engine, insert(ActivitySession).values(activity_id=uuid.uuid4(), position=0)
    )
    assert diag.constraint_name == "fk_activity_sessions_activity_id_activities"
    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity_id})
        assert connection.execute(text("SELECT count(*) FROM activity_sessions")).scalar_one() == 0


def test_source_links_unique_defaults_and_cascades(pg_models_engine: Engine, violation) -> None:
    activity_id = _add_activity(pg_models_engine)
    raw_id = _add_raw(pg_models_engine)
    link = {"activity_id": activity_id, "raw_announcement_id": raw_id}
    with pg_models_engine.begin() as connection:
        connection.execute(insert(ActivitySourceLink).values(**link))
        row = connection.execute(select(ActivitySourceLink)).one()
    assert row.first_seen_at.tzinfo is not None and row.url is None
    diag = violation(pg_models_engine, insert(ActivitySourceLink).values(**link))
    assert diag.constraint_name == "uq_activity_source_links_activity_id_raw_announcement_id"
    with pg_models_engine.begin() as connection:
        connection.execute(text("DELETE FROM raw_announcements WHERE id = :i"), {"i": raw_id})
        assert (
            connection.execute(text("SELECT count(*) FROM activity_source_links")).scalar_one() == 0
        )
        assert connection.execute(text("SELECT count(*) FROM activities")).scalar_one() == 1


def _revision(activity_id: object, **over: object) -> dict[str, object]:
    values: dict[str, object] = {
        "activity_id": activity_id,
        "changes": [{"field": "title", "old": "a", "new": "b"}],
        "value_source": "ai",
        "is_significant": False,
        "drl_relevant": True,
        "reason": "merge",
    }
    return values | over


def test_revisions_rules(pg_models_engine: Engine, violation) -> None:
    activity_id = _add_activity(pg_models_engine)
    with pg_models_engine.begin() as connection:
        for reason in enum_values(RevisionReason):
            connection.execute(
                insert(ActivityRevision).values(**_revision(activity_id, reason=reason))
            )
        for source in enum_values(ValueSource):
            connection.execute(
                insert(ActivityRevision).values(**_revision(activity_id, value_source=source))
            )
        row = connection.execute(select(ActivityRevision).limit(1)).one()
    assert row.changes == [{"field": "title", "old": "a", "new": "b"}] and row.changed_by is None
    for column in ("value_source", "reason"):
        diag = violation(
            pg_models_engine,
            insert(ActivityRevision).values(**_revision(activity_id, **{column: "x"})),
        )
        assert diag.constraint_name == f"ck_activity_revisions_{column}_valid"
    for column in ("changes", "value_source", "is_significant", "drl_relevant", "reason"):
        values = _revision(activity_id)
        del values[column]
        assert (
            violation(pg_models_engine, insert(ActivityRevision).values(**values)).column_name
            == column
        )


def test_revision_links_are_set_null_and_cascade_with_the_activity(
    pg_models_engine: Engine,
) -> None:
    activity_id = _add_activity(pg_models_engine)
    raw_id = _add_raw(pg_models_engine)
    user_id = _add_user(pg_models_engine)
    with pg_models_engine.begin() as connection:
        connection.execute(
            insert(ActivityRevision).values(
                **_revision(activity_id, source_raw_announcement_id=raw_id, changed_by=user_id)
            )
        )
        connection.execute(text("DELETE FROM raw_announcements WHERE id = :i"), {"i": raw_id})
        connection.execute(text("DELETE FROM users WHERE id = :i"), {"i": user_id})
        row = connection.execute(select(ActivityRevision)).one()
        assert (row.source_raw_announcement_id, row.changed_by) == (None, None)
        connection.execute(text("DELETE FROM activities WHERE id = :i"), {"i": activity_id})
        assert connection.execute(text("SELECT count(*) FROM activity_revisions")).scalar_one() == 0
