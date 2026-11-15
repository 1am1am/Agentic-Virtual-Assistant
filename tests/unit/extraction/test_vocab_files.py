"""Shape checks for the vocabulary files drafted by M2 (T2.1).

Owner: M2 | Layer: test
The cross-module key check against the ActivityTag enum belongs to M3's
tests/contract/test_vocab_sync.py; until the contracts land (T1.2) the expected tag
values are copied from docs/03 §2.
"""

import re
from pathlib import Path

import pytest
import yaml

VOCAB_DIR = Path(__file__).resolve().parents[3] / "data" / "vocab"

# docs/03 §2 ActivityTag values. Replace with `[t.value for t in ActivityTag]` after T1.2.
ACTIVITY_TAG_VALUES = [
    "volunteer",
    "community_service",
    "academic_seminar",
    "workshop_skills",
    "competition_academic",
    "competition_sports",
    "sports",
    "arts_culture",
    "political_education",
    "youth_union",
    "career",
    "blood_donation",
    "environment",
    "survey_or_online_test",
    "club_activity",
    "other",
]
CAMPUS_CODES = ["nvc", "linh_trung", "online", "other"]  # spec A-10, docs/02 §8
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


def load(name: str) -> dict:
    """Load one vocabulary file as a mapping."""
    data = yaml.safe_load((VOCAB_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{name} must be a mapping"
    return data


def test_activity_tags_keys_match_enum_values() -> None:
    tags = load("activity_tags.yaml")
    assert list(tags) == ACTIVITY_TAG_VALUES


def test_activity_tags_have_vietnamese_labels() -> None:
    for key, label in load("activity_tags.yaml").items():
        assert isinstance(label, str) and label.strip(), key


def test_campus_codes_are_the_fixed_set() -> None:
    assert sorted(load("campuses.yaml")) == sorted(CAMPUS_CODES)


@pytest.mark.parametrize("name", ["campuses.yaml", "faculties.yaml"])
def test_code_entries_have_name_and_lowercase_aliases(name: str) -> None:
    for code, entry in load(name).items():
        assert CODE_PATTERN.match(code), code
        assert set(entry) == {"name", "aliases"}, code
        assert isinstance(entry["name"], str) and entry["name"].strip(), code
        assert isinstance(entry["aliases"], list), code
        for alias in entry["aliases"]:
            assert isinstance(alias, str) and alias.strip(), code
            assert alias == alias.lower().strip(), f"{code}: alias {alias!r} must be lowercase"


@pytest.mark.parametrize("name", ["campuses.yaml", "faculties.yaml"])
def test_each_alias_belongs_to_one_code(name: str) -> None:
    owner: dict[str, str] = {}
    for code, entry in load(name).items():
        for alias in entry["aliases"]:
            assert alias not in owner, f"alias {alias!r} used by {owner.get(alias)} and {code}"
            owner[alias] = code
