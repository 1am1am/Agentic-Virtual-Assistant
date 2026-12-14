"""Contract protection for service helpers re-exported from internal modules (Item 8).

`tests/contract/test_signatures.py` intentionally skips imported functions whose
`__module__ != entry_module`. These three cross-module call points are re-exported
through `service.py`, so we verify their public entry points, parameter contracts,
return types, and representative behavior independently here.
"""

from __future__ import annotations

import dataclasses
import inspect
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.contracts.enums import ActivityField
from app.core.errors import ValidationError
from app.modules.catalog import service as catalog_service
from app.modules.ingestion import service as ingestion_service


def test_catalog_service_submission_posts_contract() -> None:
    fn = catalog_service.submission_posts
    assert callable(fn)

    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["db", "viewer_id", "linked_ids", "unlinked_limit"]
    assert params[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert params[1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert params[2].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[3].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[3].default == 0
    assert "SubmissionPost" in str(sig.return_annotation)

    post_cls = catalog_service.SubmissionPost
    assert dataclasses.is_dataclass(post_cls)
    field_names = [f.name for f in dataclasses.fields(post_cls)]
    assert field_names == [
        "id",
        "created_at",
        "status",
        "title",
        "ever_published",
        "initial_rejected",
    ]

    # Representative behavior without touching DB: empty linked_ids & unlinked_limit=0 -> []
    assert fn(None, uuid4(), linked_ids=set(), unlinked_limit=0) == []  # type: ignore[arg-type]

    # Invalid viewer_id is rejected
    with pytest.raises(ValueError, match="viewer_id"):
        fn(None, "not-a-uuid", linked_ids=set())  # type: ignore[arg-type]


def test_ingestion_service_schedule_input_contract() -> None:
    fn = ingestion_service.schedule_input
    assert callable(fn)

    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["form", "key", "field"]
    assert all(p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD for p in params)
    assert sig.return_annotation in (str, "str")

    # Date-only stays date-only
    assert fn({"start_at": "2026-12-22", "start_at_time": ""}, "start_at", ActivityField.START) == (
        "2026-12-22"
    )
    # Date + explicit 00:00 composes ISO minute string
    assert (
        fn({"start_at": "2026-12-22", "start_at_time": "00:00"}, "start_at", ActivityField.START)
        == "2026-12-22T00:00"
    )
    # Time without date raises ValidationError attached to the field
    with pytest.raises(ValidationError) as exc_info:
        fn({"end_at": "", "end_at_time": "10:30"}, "end_at", ActivityField.END)
    assert ActivityField.END.value in (exc_info.value.details or {})


def test_ingestion_service_preserve_activity_form_values_contract() -> None:
    fn = ingestion_service.preserve_activity_form_values
    assert callable(fn)

    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["form", "existing"]
    assert params[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert params[1].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[1].default is None
    assert "SimpleNamespace" in str(sig.return_annotation)

    existing = SimpleNamespace(
        title="Old title",
        field_sources={"title": "ai"},
        start_has_time=True,
    )
    preserved = fn(
        {
            "title": "New title",
            "start_at": "2026-12-22",
            "start_at_time": "",
            "end_at": "",
            "end_at_time": "14:00",
        },
        existing=existing,
    )
    assert isinstance(preserved, SimpleNamespace)
    assert preserved.title == "New title"
    assert preserved.start_at == "2026-12-22"
    assert preserved.start_at_time == ""
    assert preserved.start_has_time is False
    assert preserved.end_at == ""
    assert preserved.end_at_time == "14:00"
    assert preserved.field_sources == {"title": "ai"}
