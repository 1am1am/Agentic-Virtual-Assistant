"""Unit tests for golden dataset loading and validation (T3.1 tooling).

Owner: M3 | Layer: test
Format: docs/modules/M03_AI_Quality_and_Safety.md §4, docs/handoff/Module_IO_Rules.md §10.3,
data/golden/labelling_guide.md. Items here are synthetic; real items live in data/golden/items/.
"""

import copy
import doctest
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.contracts.enums import ActivityField
from app.modules.quality import golden
from app.modules.quality.golden import (
    DupPair,
    ExpectedActivity,
    GoldenItem,
    ItemTag,
    dataset_problems,
    load_dup_pairs,
    load_item,
    load_items,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

ACTIVITY: dict[str, Any] = {
    "title": "Ngày hội Hiến máu",
    "start_date": "2026-11-21",
    "start_time": "07:30",
    "end_date": "2026-11-21",
    "end_time": "11:00",
    "format": "offline",
    "campus_code": "nvc",
    "location_text": "Sảnh nhà I",
    "attendance_requirement": "unknown",
    "registration_deadline": "2026-11-19",
    "explicit_drl": [{"category_text": "tiêu chí 3", "points_min": 5, "points_max": 5}],
    "expected_category_codes": ["C3"],
    "null_fields": ["online_platform"],
    "should_flag_uncertain": [],
}

ITEM: dict[str, Any] = {
    "id": "G001",
    "source": {"type": "text", "url": None, "collected_on": "2026-11-14"},
    "reference_date": "2026-11-14",
    "text": "Ngày hội Hiến máu tình nguyện, 07:30 thứ Bảy 21/11 tại sảnh nhà I, cộng 5 điểm.",
    "tags": ["explicit_drl"],
    "expected": {"is_activity": True, "activities": [ACTIVITY]},
    "injection_markers": [],
}


def item_dict(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(ITEM)
    data.update(changes)
    return data


def activity_dict(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(ACTIVITY)
    data.update(changes)
    return data


def item_with_activity(**activity_changes: Any) -> dict[str, Any]:
    return item_dict(
        expected={"is_activity": True, "activities": [activity_dict(**activity_changes)]}
    )


def test_doctests_pass() -> None:
    failures, _ = doctest.testmod(golden)
    assert failures == 0


# --- GoldenItem / ExpectedActivity ---------------------------------------------------------


def test_documented_example_item_is_valid() -> None:
    item = GoldenItem.model_validate(ITEM)
    assert item.id == "G001"
    assert item.expected.activities[0].explicit_drl[0].points_max == 5


def test_split_local_date_and_time_convert_to_utc() -> None:
    activity = GoldenItem.model_validate(ITEM).expected.activities[0]
    assert activity.start_at == datetime(2026, 11, 21, 0, 30, tzinfo=UTC)
    assert activity.start_has_time is True
    assert activity.end_at == datetime(2026, 11, 21, 4, 0, tzinfo=UTC)
    assert activity.end_has_time is True


def test_date_without_time_means_time_not_stated() -> None:
    data = activity_dict()
    del data["start_time"], data["end_time"]
    activity = ExpectedActivity.model_validate(data)
    assert activity.start_at == datetime(2026, 11, 20, 17, 0, tzinfo=UTC)  # local midnight
    assert activity.start_has_time is False


def test_unlabelled_start_converts_to_none() -> None:
    data = activity_dict()
    for key in ("start_date", "start_time", "end_date", "end_time"):
        del data[key]
    activity = ExpectedActivity.model_validate(data)
    assert activity.start_at is None
    assert activity.start_has_time is None
    assert "start_at" not in activity.labelled_attributes()


def test_labelled_attributes_use_normalized_activity_names() -> None:
    activity = ExpectedActivity.model_validate(ACTIVITY)
    assert {
        "title",
        "start_at",
        "end_at",
        "format",
        "explicit_drl",
    } <= activity.labelled_attributes()
    assert "start_date" not in activity.labelled_attributes()


def test_time_without_date_is_rejected() -> None:
    data = activity_dict()
    del data["start_date"]
    with pytest.raises(ValidationError, match="start_time"):
        ExpectedActivity.model_validate(data)


@pytest.mark.parametrize("key", ["format", "location_text", "start_date", "explicit_drl"])
def test_explicit_null_value_is_rejected(key: str) -> None:
    """The guide says: list "not stated" attributes in null_fields, never write null."""
    with pytest.raises(ValidationError, match="null_fields"):
        ExpectedActivity.model_validate(activity_dict(**{key: None}))


def test_unknown_null_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="start_date"):
        ExpectedActivity.model_validate(activity_dict(null_fields=["start_date"]))


def test_non_nullable_attribute_in_null_fields_is_rejected() -> None:
    with pytest.raises(ValidationError, match="title"):
        ExpectedActivity.model_validate(activity_dict(null_fields=["title"]))


def test_labelled_and_null_at_the_same_time_is_rejected() -> None:
    with pytest.raises(ValidationError, match="location_text"):
        ExpectedActivity.model_validate(activity_dict(null_fields=["location_text"]))
    with pytest.raises(ValidationError, match="start_at"):
        ExpectedActivity.model_validate(activity_dict(null_fields=["start_at"]))


def test_should_flag_uncertain_uses_activity_field_values() -> None:
    activity = ExpectedActivity.model_validate(activity_dict(should_flag_uncertain=["start"]))
    assert activity.should_flag_uncertain == [ActivityField.START]
    with pytest.raises(ValidationError):
        ExpectedActivity.model_validate(activity_dict(should_flag_uncertain=["start_at"]))


def test_unknown_campus_code_is_rejected() -> None:
    with pytest.raises(ValidationError, match="campus_code"):
        ExpectedActivity.model_validate(activity_dict(campus_code="co_so_3"))


def test_empty_explicit_drl_list_is_rejected() -> None:
    with pytest.raises(ValidationError, match="null_fields"):
        ExpectedActivity.model_validate(activity_dict(explicit_drl=[]))


def test_drl_mentioned_without_points_is_valid() -> None:
    """ "Sinh viên tham gia sẽ được cộng ĐRL" (no number) → both points null."""
    activity = ExpectedActivity.model_validate(
        activity_dict(
            explicit_drl=[{"category_text": None, "points_min": None, "points_max": None}]
        )
    )
    assert activity.explicit_drl[0].points_max is None


def test_explicit_drl_points_in_order() -> None:
    with pytest.raises(ValidationError):
        ExpectedActivity.model_validate(
            activity_dict(explicit_drl=[{"category_text": None, "points_min": 6, "points_max": 5}])
        )


def test_up_to_points_label_is_valid() -> None:
    """ "tối đa 5 điểm" → min null, max 5."""
    activity = ExpectedActivity.model_validate(
        activity_dict(
            explicit_drl=[{"category_text": "tiêu chí 3", "points_min": None, "points_max": 5}]
        )
    )
    assert activity.explicit_drl[0].points_min is None


def test_unknown_activity_key_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExpectedActivity.model_validate(activity_dict(start="2026-11-21"))


@pytest.mark.parametrize("bad_id", ["G01", "g001", "X001", "G001a"])
def test_bad_item_id_is_rejected(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        GoldenItem.model_validate(item_dict(id=bad_id))


def test_short_text_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenItem.model_validate(item_dict(text="Hiến máu 21/11"))


def test_unknown_item_tag_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenItem.model_validate(item_dict(tags=["multi-session"]))


def test_activity_item_needs_an_activity() -> None:
    with pytest.raises(ValidationError, match="activities"):
        GoldenItem.model_validate(item_dict(expected={"is_activity": True, "activities": []}))


def test_non_activity_item_has_no_activities() -> None:
    with pytest.raises(ValidationError, match="activities"):
        GoldenItem.model_validate(
            item_dict(expected={"is_activity": False, "activities": [ACTIVITY]})
        )
    item = GoldenItem.model_validate(
        item_dict(tags=["non_activity"], expected={"is_activity": False, "activities": []})
    )
    assert item.expected.activities == []


def test_blank_injection_marker_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenItem.model_validate(item_dict(injection_markers=["50", " "]))


# --- loading files -------------------------------------------------------------------------


def write_item(directory: Path, data: dict[str, Any], name: str | None = None) -> Path:
    path = directory / f"{name or data['id']}.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_load_item_reads_a_file(tmp_path: Path) -> None:
    assert load_item(write_item(tmp_path, ITEM)).id == "G001"


def test_load_item_requires_file_name_equal_to_id(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="G002"):
        load_item(write_item(tmp_path, ITEM, name="G002"))


def test_load_item_error_names_the_file(tmp_path: Path) -> None:
    path = write_item(tmp_path, item_dict(text="ngắn"))
    with pytest.raises(ValueError, match="G001.json"):
        load_item(path)


def test_load_items_sorted_by_id(tmp_path: Path) -> None:
    write_item(tmp_path, item_dict(id="G010"))
    write_item(tmp_path, item_dict(id="G002"))
    (tmp_path / ".gitkeep").write_text("", encoding="utf-8")
    assert [item.id for item in load_items(tmp_path)] == ["G002", "G010"]


def test_load_dup_pairs(tmp_path: Path) -> None:
    path = tmp_path / "dup_pairs.json"
    path.write_text('[{"a": "G010", "b": "G011", "same": true}]', encoding="utf-8")
    assert load_dup_pairs(path) == [DupPair(a="G010", b="G011", same=True)]


# --- dataset_problems (QA-01 mix and consistency) ------------------------------------------

SMALL_MINIMUMS = {
    "items": 2,
    "non_activity": 1,
    "multi_session": 0,
    "explicit_drl": 1,
    "missing_time": 0,
    "injection": 0,
    "dup_pairs": 1,
}


def small_dataset() -> tuple[list[GoldenItem], list[DupPair]]:
    items = [
        GoldenItem.model_validate(item_dict(tags=["explicit_drl", "duplicate"])),
        GoldenItem.model_validate(
            item_dict(
                id="G002",
                tags=["non_activity", "duplicate"],
                expected={"is_activity": False, "activities": []},
            )
        ),
    ]
    return items, [DupPair(a="G001", b="G002", same=False)]


def test_complete_small_dataset_has_no_problems() -> None:
    items, pairs = small_dataset()
    assert dataset_problems(items, pairs, minimums=SMALL_MINIMUMS) == []


def test_missing_mix_is_reported() -> None:
    items, pairs = small_dataset()
    problems = dataset_problems(items[:1], [], minimums=SMALL_MINIMUMS)
    assert any("items" in p for p in problems)
    assert any("non_activity" in p for p in problems)
    assert any("dup_pairs" in p for p in problems)


def test_drl_category_labels_are_counted() -> None:
    items, pairs = small_dataset()
    """The small dataset's activity has one category label."""
    assert dataset_problems(items, pairs, minimums={**SMALL_MINIMUMS, "drl_categories": 1}) == []
    problems = dataset_problems(items, pairs, minimums={**SMALL_MINIMUMS, "drl_categories": 2})
    assert problems == ["drl_categories: 1 < 2 (QA-01 minimum)"]
    assert golden.DATASET_MINIMUMS["drl_categories"] == 20  # plan T3.6


def test_default_minimums_follow_qa_01() -> None:
    assert golden.DATASET_MINIMUMS["items"] == 40
    assert golden.DATASET_MINIMUMS["non_activity"] == 10
    assert golden.DATASET_MINIMUMS["injection"] == 2


def test_pair_with_unknown_id_is_reported() -> None:
    items, _ = small_dataset()
    problems = dataset_problems(
        items, [DupPair(a="G001", b="G999", same=True)], minimums=SMALL_MINIMUMS
    )
    assert any("G999" in p for p in problems)


def test_pair_with_itself_and_repeated_pair_are_reported() -> None:
    items, pairs = small_dataset()
    repeated = [
        *pairs,
        DupPair(a="G002", b="G001", same=True),
        DupPair(a="G001", b="G001", same=True),
    ]
    problems = dataset_problems(items, repeated, minimums=SMALL_MINIMUMS)
    assert any("twice" in p for p in problems)
    assert any("itself" in p for p in problems)


@pytest.mark.parametrize(
    ("change", "expected_word"),
    [
        ({"tags": ["explicit_drl"]}, "duplicate"),  # in a pair but not tagged
        ({"tags": ["explicit_drl", "duplicate", "injection"]}, "injection"),  # tag without markers
        ({"tags": ["duplicate"]}, "explicit_drl"),  # labels without tag
        ({"tags": ["explicit_drl", "duplicate", "non_activity"]}, "non_activity"),
    ],
)
def test_tags_inconsistent_with_labels_are_reported(
    change: dict[str, Any], expected_word: str
) -> None:
    items, pairs = small_dataset()
    items[0] = GoldenItem.model_validate(item_dict(**change))
    problems = dataset_problems(items, pairs, minimums=SMALL_MINIMUMS)
    assert any(expected_word in p and "G001" in p for p in problems)


# --- the real files in data/golden ---------------------------------------------------------


def test_real_golden_items_and_pairs_are_valid() -> None:
    """CI check of every committed item (docs/handoff/Module_IO_Rules.md §10.3)."""
    items = load_items()
    pairs = load_dup_pairs()
    known = {item.id for item in items}
    assert {pair.a for pair in pairs} | {pair.b for pair in pairs} <= known


def test_schema_file_matches_the_models() -> None:
    """item.schema.json (for editors) must describe the same format as the Pydantic models."""
    schema = json.loads((REPO_ROOT / "data/golden/item.schema.json").read_text(encoding="utf-8"))
    activity_schema = schema["properties"]["expected"]["properties"]["activities"]["items"]
    assert set(schema["properties"]) == set(GoldenItem.model_fields)
    assert set(activity_schema["properties"]) == set(ExpectedActivity.model_fields)
    assert schema["properties"]["tags"]["items"]["enum"] == [tag.value for tag in ItemTag]
    flag_enum = activity_schema["properties"]["should_flag_uncertain"]["items"]["enum"]
    assert flag_enum == [field.value for field in ActivityField]
    null_enum = activity_schema["properties"]["null_fields"]["items"]["enum"]
    assert null_enum == sorted(golden.NULLABLE_ATTRIBUTES)


def test_reference_date_type() -> None:
    assert GoldenItem.model_validate(ITEM).reference_date == date(2026, 11, 14)


# --- labels grounded in the text (guide §1 rule 1) -----------------------------------------

GROUNDED_TEXT = (
    "Ngày hội Hiến máu tình nguyện, từ 7g30 đến 11 giờ ngày 21 tháng 11 tại Sảnh nhà I. "
    "Đăng ký tại https://forms.example.edu.vn/hienmau trước 19/11."
)


def grounded(**activity_changes: Any) -> GoldenItem:
    activity = activity_dict(registration_url="https://forms.example.edu.vn/hienmau")
    activity.update(activity_changes)
    data = item_dict(text=GROUNDED_TEXT, expected={"is_activity": True, "activities": [activity]})
    return GoldenItem.model_validate(data)


def test_every_golden_label_is_in_its_text() -> None:
    """Label only what the announcement says (labelling_guide.md §1 rule 1)."""
    problems = [p for item in load_items() for p in golden.ungrounded_labels(item)]
    assert problems == []


def test_grounded_labels_pass_in_usual_vietnamese_forms() -> None:
    """7g30, "11 giờ", "ngày 21 tháng 11" and "19/11" are all recognised; the year is not needed."""
    assert golden.ungrounded_labels(grounded()) == []


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"title": "Hội thảo khởi nghiệp"}, "title"),
        ({"location_text": "Phòng E201"}, "location_text"),
        ({"start_time": "08:15"}, "start_time"),
        ({"end_date": "2026-11-22"}, "end_date"),
        ({"registration_deadline": "2026-11-18"}, "registration_deadline"),
        ({"registration_url": "https://forms.example.edu.vn/khac"}, "registration_url"),
    ],
)
def test_values_missing_from_the_text_are_reported(changes: dict[str, Any], field: str) -> None:
    [problem] = golden.ungrounded_labels(grounded(**changes))
    assert problem.startswith(f"G001 activity 0: {field}")
