"""Unit tests for M6 field sources and revision classification helpers."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from app.contracts.activity import (
    DRL_RELEVANT_FIELDS,
    FIELD_COLUMNS,
    LLM_FIELD_KEYS,
    SIGNIFICANT_FIELDS,
    FieldChange,
)
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityStatus,
    ValueSource,
)
from app.modules.catalog.fields import (
    ChangeClassification,
    classify_changes,
    initial_field_sources,
)

# --- Tests for initial_field_sources -----------------------------------------------------------


def test_initial_field_sources_covers_all_seventeen_fields():
    """initial_field_sources must cover all 17 ActivityField groups."""
    sources_ai = initial_field_sources(ValueSource.AI)
    sources_user = initial_field_sources(ValueSource.USER)

    assert len(sources_ai) == 17
    assert len(sources_user) == 17

    assert set(sources_ai.keys()) == set(ActivityField)
    assert set(sources_user.keys()) == set(ActivityField)

    assert set(sources_ai.keys()) == set(FIELD_COLUMNS.keys())
    assert set(sources_ai.keys()) == set(LLM_FIELD_KEYS.keys())


def test_initial_field_sources_values_mapping():
    """All fields must map to the provided ValueSource."""
    sources_ai = initial_field_sources(ValueSource.AI)
    for field, source in sources_ai.items():
        assert isinstance(field, ActivityField)
        assert source is ValueSource.AI

    sources_user = initial_field_sources(ValueSource.USER)
    for field, source in sources_user.items():
        assert isinstance(field, ActivityField)
        assert source is ValueSource.USER


def test_initial_field_sources_string_acceptance():
    """String values for source are accepted and normalized to ValueSource."""
    sources_ai = initial_field_sources("ai")  # type: ignore[arg-type]
    assert all(source is ValueSource.AI for source in sources_ai.values())

    sources_user = initial_field_sources("user")  # type: ignore[arg-type]
    assert all(source is ValueSource.USER for source in sources_user.values())


def test_initial_field_sources_independent_fresh_dicts():
    """Each invocation must return an independent fresh dictionary."""
    s1 = initial_field_sources(ValueSource.AI)
    s2 = initial_field_sources(ValueSource.AI)

    assert s1 is not s2
    assert s1 == s2

    s1[ActivityField.TITLE] = ValueSource.USER
    assert s2[ActivityField.TITLE] is ValueSource.AI


def test_initial_field_sources_invalid_source():
    """Invalid source inputs must raise appropriate exceptions."""
    with pytest.raises(ValueError, match="Invalid ValueSource"):
        initial_field_sources("unsupported")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="source must be a ValueSource"):
        initial_field_sources(None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="source must be a ValueSource"):
        initial_field_sources(123)  # type: ignore[arg-type]


# --- Tests for ChangeClassification -------------------------------------------------------------


def test_change_classification_dataclass_properties():
    """ChangeClassification must be typed, frozen, and immutable."""
    classification = ChangeClassification(is_significant=True, drl_relevant=False)
    assert classification.is_significant is True
    assert classification.drl_relevant is False

    # Positional args work
    c_pos = ChangeClassification(False, True)
    assert c_pos.is_significant is False
    assert c_pos.drl_relevant is True

    # Immutability
    with pytest.raises(FrozenInstanceError):
        classification.is_significant = False  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        classification.drl_relevant = True  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        classification.new_attr = "val"  # type: ignore[attr-defined]


def test_change_classification_equality():
    """ChangeClassification instances with same attributes must compare equal."""
    c1 = ChangeClassification(is_significant=True, drl_relevant=True)
    c2 = ChangeClassification(is_significant=True, drl_relevant=True)
    c3 = ChangeClassification(is_significant=False, drl_relevant=True)

    assert c1 == c2
    assert c1 != c3
    assert hash(c1) == hash(c2)


# --- Tests for classify_changes: individual field mapping ---------------------------------------


@pytest.mark.parametrize(
    ("field", "old_val", "new_val", "expected_sig", "expected_drl"),
    [
        (ActivityField.TITLE, "Old Title", "New Title", False, True),
        (ActivityField.SUMMARY, "Old Summary", "New Summary", False, True),
        (ActivityField.ORGANIZER, "Old Org", "New Org", False, True),
        (
            ActivityField.FORMAT,
            ActivityFormat.OFFLINE.value,
            ActivityFormat.ONLINE.value,
            True,
            True,
        ),
        (ActivityField.LOCATION, "Campus 1", "Campus 2", True, False),
        (ActivityField.START, "2026-11-20T08:00:00Z", "2026-11-20T09:00:00Z", True, False),
        (ActivityField.END, "2026-11-20T10:00:00Z", "2026-11-20T11:00:00Z", True, False),
        (ActivityField.SESSIONS, [], [{"label": "Session 1"}], True, False),
        (ActivityField.ATTENDANCE, "all_sessions", "any_one_session", False, False),
        (
            ActivityField.REGISTRATION_DEADLINE,
            None,
            "2026-11-19T23:59:00Z",
            True,
            False,
        ),
        (
            ActivityField.REGISTRATION_URL,
            None,
            "https://example.com/register",
            True,
            False,
        ),
        (ActivityField.ELIGIBILITY, None, {"faculties": ["CNTT"]}, False, False),
        (ActivityField.ROLES, ["participant"], ["volunteer"], False, True),
        (ActivityField.EVIDENCE, None, "Check-in QR", False, False),
        (ActivityField.TAGS, ["sports"], ["volunteer"], False, True),
        (ActivityField.EXPLICIT_DRL, [], [{"points": 5.0}], True, True),
        (
            ActivityField.STATUS,
            ActivityStatus.PUBLISHED.value,
            ActivityStatus.CANCELLED.value,
            True,
            False,
        ),
    ],
)
def test_classify_changes_all_seventeen_fields_individually(
    field: ActivityField,
    old_val: object,
    new_val: object,
    expected_sig: bool,
    expected_drl: bool,
):
    """Every ActivityField must be classified matching contract SIGNIFICANT_FIELDS and DRL_RELEVANT_FIELDS."""
    change = FieldChange(field=field, old=old_val, new=new_val)
    classification = classify_changes([change])

    assert classification.is_significant is expected_sig, f"Failed for field {field}"
    assert classification.drl_relevant is expected_drl, f"Failed for field {field}"


# --- Tests for classify_changes: STATUS transitions -------------------------------------------


@pytest.mark.parametrize(
    ("status_new", "expected_sig"),
    [
        (ActivityStatus.CANCELLED, True),
        (ActivityStatus.CANCELLED.value, True),
        ("cancelled", True),
        ("CANCELLED", False),
        ("  cancelled  ", False),
        ("Cancelled", False),
        ("canceled", False),
        (ActivityStatus.PUBLISHED, False),
        (ActivityStatus.PUBLISHED.value, False),
        ("published", False),
        (ActivityStatus.PENDING_CONFIRMATION, False),
        (ActivityStatus.PENDING_CONFIRMATION.value, False),
        ("pending_confirmation", False),
        (ActivityStatus.REJECTED, False),
        (ActivityStatus.REJECTED.value, False),
        ("rejected", False),
        (ActivityStatus.DRAFT, False),
        (ActivityStatus.DRAFT.value, False),
        ("draft", False),
        (None, False),
        ("", False),
    ],
)
def test_classify_changes_status_values(status_new: object, expected_sig: bool):
    """STATUS is significant only when new value is cancelled; status is never DRL-relevant."""
    change = FieldChange(
        field=ActivityField.STATUS,
        old=ActivityStatus.PUBLISHED.value,
        new=status_new,
    )
    result = classify_changes([change])
    assert result.is_significant is expected_sig
    assert result.drl_relevant is False


def test_classify_changes_status_uncancelled_not_significant():
    """If old status was cancelled and new status is published, status is NOT significant under IO-26."""
    change = FieldChange(
        field=ActivityField.STATUS,
        old=ActivityStatus.CANCELLED.value,
        new=ActivityStatus.PUBLISHED.value,
    )
    result = classify_changes([change])
    assert result.is_significant is False
    assert result.drl_relevant is False


# --- Tests for classify_changes: empty and mixed sequences ------------------------------------


def test_classify_changes_empty_sequence():
    """Empty changes sequence must return neither significant nor drl-relevant."""
    result_list = classify_changes([])
    assert result_list == ChangeClassification(is_significant=False, drl_relevant=False)

    result_tuple = classify_changes(())
    assert result_tuple == ChangeClassification(is_significant=False, drl_relevant=False)


def test_classify_changes_mixed_changes():
    """Test multiple changes combined into a sequence."""
    # 1. Location (sig) + Title (drl) -> both True
    c1 = [
        FieldChange(field=ActivityField.LOCATION, old="A", new="B"),
        FieldChange(field=ActivityField.TITLE, old="Old", new="New"),
    ]
    res1 = classify_changes(c1)
    assert res1.is_significant is True
    assert res1.drl_relevant is True

    # 2. Attendance (neither) + Evidence (neither) -> both False
    c2 = [
        FieldChange(field=ActivityField.ATTENDANCE, old="any_one_session", new="all_sessions"),
        FieldChange(field=ActivityField.EVIDENCE, old=None, new="Note"),
    ]
    res2 = classify_changes(c2)
    assert res2.is_significant is False
    assert res2.drl_relevant is False

    # 3. Format (both) + Eligibility (neither) -> both True
    c3 = [
        FieldChange(field=ActivityField.FORMAT, old="offline", new="online"),
        FieldChange(field=ActivityField.ELIGIBILITY, old=None, new={}),
    ]
    res3 = classify_changes(c3)
    assert res3.is_significant is True
    assert res3.drl_relevant is True

    # 4. Status cancelled (sig) + Roles (drl) -> both True
    c4 = [
        FieldChange(field=ActivityField.STATUS, old="published", new="cancelled"),
        FieldChange(field=ActivityField.ROLES, old=[], new=["volunteer"]),
    ]
    res4 = classify_changes(c4)
    assert res4.is_significant is True
    assert res4.drl_relevant is True

    # 5. Status published (not sig) + Attendance (neither) -> both False
    c5 = [
        FieldChange(field=ActivityField.STATUS, old="pending_confirmation", new="published"),
        FieldChange(field=ActivityField.ATTENDANCE, old="all_sessions", new="any_one_session"),
    ]
    res5 = classify_changes(c5)
    assert res5.is_significant is False
    assert res5.drl_relevant is False


def test_classify_changes_all_seventeen_fields_together():
    """Sequence with all 17 fields together is both significant and drl-relevant."""
    all_changes = [
        FieldChange(
            field=f,
            old=None,
            new="cancelled" if f == ActivityField.STATUS else "updated",
        )
        for f in ActivityField
    ]
    res = classify_changes(all_changes)
    assert res.is_significant is True
    assert res.drl_relevant is True


def test_contract_constants_remain_unmodified():
    """SIGNIFICANT_FIELDS and DRL_RELEVANT_FIELDS must remain untouched."""
    sig_before = frozenset(SIGNIFICANT_FIELDS)
    drl_before = frozenset(DRL_RELEVANT_FIELDS)

    classify_changes(
        [
            FieldChange(field=ActivityField.STATUS, old="published", new="cancelled"),
            FieldChange(field=ActivityField.FORMAT, old="offline", new="online"),
            FieldChange(field=ActivityField.TITLE, old="Old", new="New"),
        ]
    )

    assert sig_before == SIGNIFICANT_FIELDS
    assert drl_before == DRL_RELEVANT_FIELDS


# --- Tests for classify_changes: input validation ----------------------------------------------


def test_classify_changes_invalid_inputs():
    """classify_changes must strictly reject invalid inputs with TypeError."""
    with pytest.raises(TypeError, match="changes must be a Sequence"):
        classify_changes(None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="changes must be a Sequence"):
        classify_changes("not-a-sequence")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="changes must be a Sequence"):
        classify_changes(b"not-a-sequence")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="changes must be a Sequence"):
        classify_changes(123)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="Expected FieldChange element"):
        classify_changes([None])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="Expected FieldChange element"):
        classify_changes(["not_a_dto"])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="Expected FieldChange element"):
        classify_changes(
            [
                FieldChange(field=ActivityField.TITLE, old="A", new="B"),
                123,  # type: ignore[list-item]
            ]
        )

    # Even when prior changes already satisfy both significant and DRL-relevant,
    # trailing invalid elements must still be consistently validated and rejected.
    with pytest.raises(TypeError, match="Expected FieldChange element"):
        classify_changes(
            [
                FieldChange(field=ActivityField.FORMAT, old="offline", new="online"),
                "trailing_invalid",  # type: ignore[list-item]
            ]
        )
