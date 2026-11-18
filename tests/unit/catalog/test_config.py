"""Unit tests for M6 dedup configuration loader and schema validation."""

import math
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app.modules.catalog.config import (
    DEFAULT_DEDUP_CONFIG_PATH,
    DedupConfig,
    DedupConfigError,
    load_dedup_config,
    load_dedup_config_yaml,
    parse_dedup_config,
)


@pytest.fixture
def valid_config_dict():
    return {
        "weights": {
            "semantic": 0.35,
            "fuzzy_title": 0.15,
            "date": 0.20,
            "organizer": 0.10,
            "location": 0.10,
            "url": 0.10,
        },
        "thresholds": {
            "same": 0.85,
            "possible": 0.65,
        },
        "blocking": {
            "date_window_days": 7,
            "unknown_date_created_within_days": 30,
            "organizer_fuzzy": 85,
            "max_candidates": 20,
        },
    }


def test_baseline_yaml_loads_as_is():
    """Verify data/config/dedup.yaml loads with exact expected baseline values."""
    config = load_dedup_config()

    assert isinstance(config, DedupConfig)
    assert config.weights.semantic == 0.35
    assert config.weights.fuzzy_title == 0.15
    assert config.weights.date == 0.20
    assert config.weights.organizer == 0.10
    assert config.weights.location == 0.10
    assert config.weights.url == 0.10

    assert config.thresholds.same == 0.85
    assert config.thresholds.possible == 0.65

    assert config.blocking.date_window_days == 7
    assert config.blocking.unknown_date_created_within_days == 30
    assert config.blocking.organizer_fuzzy == 85
    assert config.blocking.max_candidates == 20


def test_config_is_immutable(valid_config_dict):
    """Parsed config instances must be immutable to prevent shared mutable state."""
    config = parse_dedup_config(valid_config_dict)

    with pytest.raises(FrozenInstanceError):
        config.weights = None  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        config.weights.semantic = 0.5  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        config.thresholds.same = 0.9  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        config.blocking.max_candidates = 50  # type: ignore[misc]


def test_valid_boundary_values(valid_config_dict):
    """Test valid edge cases including zero semantic weight and equal thresholds."""
    # possible == same boundary
    cfg_data = dict(valid_config_dict)
    cfg_data["thresholds"] = {"same": 0.80, "possible": 0.80}
    cfg = parse_dedup_config(cfg_data)
    assert cfg.thresholds.same == 0.80
    assert cfg.thresholds.possible == 0.80

    # thresholds at [0.0, 1.0] boundaries
    cfg_data["thresholds"] = {"same": 1.0, "possible": 0.0}
    cfg = parse_dedup_config(cfg_data)
    assert cfg.thresholds.same == 1.0
    assert cfg.thresholds.possible == 0.0

    # zero semantic weight is valid as long as non-semantic sum > 0
    cfg_data = dict(valid_config_dict)
    w = dict(cfg_data["weights"])
    w["semantic"] = 0.0
    cfg_data["weights"] = w
    cfg = parse_dedup_config(cfg_data)
    assert cfg.weights.semantic == 0.0

    # blocking boundaries
    cfg_data = dict(valid_config_dict)
    cfg_data["blocking"] = {
        "date_window_days": 0,
        "unknown_date_created_within_days": 0,
        "organizer_fuzzy": 0,
        "max_candidates": 1,
    }
    cfg = parse_dedup_config(cfg_data)
    assert cfg.blocking.date_window_days == 0
    assert cfg.blocking.unknown_date_created_within_days == 0
    assert cfg.blocking.organizer_fuzzy == 0
    assert cfg.blocking.max_candidates == 1

    cfg_data["blocking"]["organizer_fuzzy"] = 100
    cfg = parse_dedup_config(cfg_data)
    assert cfg.blocking.organizer_fuzzy == 100


def test_preserve_weights_without_normalization(valid_config_dict):
    """Values must be kept as-is, with no silent normalization to sum to 1.0."""
    cfg_data = dict(valid_config_dict)
    cfg_data["weights"] = {
        "semantic": 2.0,
        "fuzzy_title": 1.0,
        "date": 1.0,
        "organizer": 1.0,
        "location": 1.0,
        "url": 1.0,
    }
    cfg = parse_dedup_config(cfg_data)
    assert cfg.weights.semantic == 2.0
    assert cfg.weights.fuzzy_title == 1.0


@pytest.mark.parametrize("invalid_top", [None, "string", [1, 2, 3], 42])
def test_invalid_top_level_type(invalid_top):
    with pytest.raises(DedupConfigError):
        parse_dedup_config(invalid_top)


def test_missing_top_level_keys(valid_config_dict):
    for key in ["weights", "thresholds", "blocking"]:
        data = dict(valid_config_dict)
        del data[key]
        with pytest.raises(DedupConfigError, match="missing"):
            parse_dedup_config(data)


def test_extra_top_level_keys(valid_config_dict):
    data = dict(valid_config_dict)
    data["extra_section"] = {}
    with pytest.raises(DedupConfigError, match="extra"):
        parse_dedup_config(data)


def test_invalid_weights_structure(valid_config_dict):
    data = dict(valid_config_dict)
    data["weights"] = "not-a-dict"
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)

    # Missing weight key
    data = dict(valid_config_dict)
    data["weights"] = dict(data["weights"])
    del data["weights"]["semantic"]
    with pytest.raises(DedupConfigError, match="missing"):
        parse_dedup_config(data)

    # Extra weight key
    data = dict(valid_config_dict)
    data["weights"] = dict(data["weights"])
    data["weights"]["extra"] = 0.1
    with pytest.raises(DedupConfigError, match="extra"):
        parse_dedup_config(data)


@pytest.mark.parametrize(
    "bad_weight",
    [
        True,
        False,
        "0.35",
        None,
        -0.1,
        math.nan,
        math.inf,
        -math.inf,
    ],
)
def test_invalid_weight_values(valid_config_dict, bad_weight):
    data = dict(valid_config_dict)
    data["weights"] = dict(data["weights"])
    data["weights"]["semantic"] = bad_weight
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)


def test_nonsemantic_weights_sum_must_be_positive(valid_config_dict):
    """When all non-semantic weights are 0, fallback is impossible and config must be rejected."""
    data = dict(valid_config_dict)
    data["weights"] = {
        "semantic": 1.0,
        "fuzzy_title": 0.0,
        "date": 0.0,
        "organizer": 0.0,
        "location": 0.0,
        "url": 0.0,
    }
    with pytest.raises(DedupConfigError, match="Sum of non-semantic weights"):
        parse_dedup_config(data)


def test_invalid_thresholds_structure(valid_config_dict):
    data = dict(valid_config_dict)
    data["thresholds"] = "not-a-dict"
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)

    # Missing threshold key
    data = dict(valid_config_dict)
    data["thresholds"] = {"same": 0.85}
    with pytest.raises(DedupConfigError, match="missing"):
        parse_dedup_config(data)

    # Extra threshold key
    data = dict(valid_config_dict)
    data["thresholds"] = {"same": 0.85, "possible": 0.65, "different": 0.3}
    with pytest.raises(DedupConfigError, match="extra"):
        parse_dedup_config(data)


@pytest.mark.parametrize(
    "bad_threshold",
    [
        True,
        False,
        "0.85",
        None,
        -0.01,
        1.01,
        math.nan,
        math.inf,
        -math.inf,
    ],
)
def test_invalid_threshold_values(valid_config_dict, bad_threshold):
    data = dict(valid_config_dict)
    data["thresholds"] = {"same": bad_threshold, "possible": 0.5}
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)


def test_threshold_possible_greater_than_same(valid_config_dict):
    data = dict(valid_config_dict)
    data["thresholds"] = {"same": 0.60, "possible": 0.75}
    with pytest.raises(DedupConfigError, match="cannot be greater"):
        parse_dedup_config(data)


def test_invalid_blocking_structure(valid_config_dict):
    data = dict(valid_config_dict)
    data["blocking"] = [1, 2, 3]
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)

    # Missing key
    data = dict(valid_config_dict)
    data["blocking"] = dict(data["blocking"])
    del data["blocking"]["max_candidates"]
    with pytest.raises(DedupConfigError, match="missing"):
        parse_dedup_config(data)

    # Extra key
    data = dict(valid_config_dict)
    data["blocking"] = dict(data["blocking"])
    data["blocking"]["extra"] = 10
    with pytest.raises(DedupConfigError, match="extra"):
        parse_dedup_config(data)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        # Booleans rejected for integer fields
        ("date_window_days", True),
        ("unknown_date_created_within_days", False),
        ("organizer_fuzzy", True),
        ("max_candidates", True),
        # Float rejected for integer fields
        ("date_window_days", 7.5),
        ("organizer_fuzzy", 85.0),
        ("max_candidates", 20.0),
        # Negative windows
        ("date_window_days", -1),
        ("unknown_date_created_within_days", -5),
        # organizer_fuzzy out of 0..100
        ("organizer_fuzzy", -1),
        ("organizer_fuzzy", 101),
        # max_candidates non-positive
        ("max_candidates", 0),
        ("max_candidates", -10),
    ],
)
def test_invalid_blocking_values(valid_config_dict, field, bad_value):
    data = dict(valid_config_dict)
    data["blocking"] = dict(data["blocking"])
    data["blocking"][field] = bad_value
    with pytest.raises(DedupConfigError):
        parse_dedup_config(data)


def test_load_dedup_config_yaml_string():
    yaml_text = """
    weights: {semantic: 0.35, fuzzy_title: 0.15, date: 0.20, organizer: 0.10, location: 0.10, url: 0.10}
    thresholds: {same: 0.85, possible: 0.65}
    blocking: {date_window_days: 7, unknown_date_created_within_days: 30, organizer_fuzzy: 85, max_candidates: 20}
    """
    cfg = load_dedup_config_yaml(yaml_text)
    assert cfg.weights.semantic == 0.35
    assert cfg.thresholds.same == 0.85
    assert cfg.blocking.max_candidates == 20


def test_load_dedup_config_yaml_malformed():
    with pytest.raises(DedupConfigError, match="YAML parsing error"):
        load_dedup_config_yaml(": : malformed yaml [}")


def test_load_dedup_config_file_not_found():
    with pytest.raises(FileNotFoundError):
        load_dedup_config(Path("/nonexistent/path/to/dedup.yaml"))


def test_load_dedup_config_explicit_path():
    cfg = load_dedup_config(DEFAULT_DEDUP_CONFIG_PATH)
    assert cfg.weights.semantic == 0.35
    assert cfg.thresholds.same == 0.85
    assert cfg.blocking.max_candidates == 20


def test_overflow_numbers_raise_dedup_config_error(valid_config_dict):
    """Numbers that cannot be represented as float (e.g. 10**1000) must raise DedupConfigError."""
    data = dict(valid_config_dict)
    data["weights"] = dict(data["weights"])
    data["weights"]["semantic"] = 10**1000
    with pytest.raises(DedupConfigError, match="not representable as a finite number"):
        parse_dedup_config(data)

    data = dict(valid_config_dict)
    data["thresholds"] = dict(data["thresholds"])
    data["thresholds"]["same"] = 10**1000
    with pytest.raises(DedupConfigError, match="not representable as a finite number"):
        parse_dedup_config(data)


def test_large_finite_weights_preserved_without_sum_overflow(valid_config_dict):
    """Positivity validation must not impose an undocumented aggregate limit."""
    data = {**valid_config_dict, "weights": {key: 1e308 for key in valid_config_dict["weights"]}}
    config = parse_dedup_config(data)
    for name, expected in data["weights"].items():
        assert getattr(config.weights, name) == expected


@pytest.mark.parametrize(
    "section",
    ["top", "weights", "thresholds", "blocking"],
)
def test_malformed_key_types_raise_dedup_config_error(valid_config_dict, section):
    """Sections with non-string keys (e.g. integer 1 mixed with strings) must raise DedupConfigError."""
    data = {
        "weights": dict(valid_config_dict["weights"]),
        "thresholds": dict(valid_config_dict["thresholds"]),
        "blocking": dict(valid_config_dict["blocking"]),
    }
    if section == "top":
        data[1] = "bad_key"  # type: ignore[index]
        data["extra"] = "another_bad_key"
    elif section == "weights":
        data["weights"][1] = 0.5  # type: ignore[index]
        data["weights"]["extra"] = 0.1
    elif section == "thresholds":
        data["thresholds"][1] = 0.5  # type: ignore[index]
        data["thresholds"]["extra"] = 0.1
    elif section == "blocking":
        data["blocking"][1] = 10  # type: ignore[index]
        data["blocking"]["extra"] = 10

    with pytest.raises(DedupConfigError, match="Malformed key"):
        parse_dedup_config(data)
