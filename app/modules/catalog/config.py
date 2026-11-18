"""Private configuration loader and typed representation for M6 catalog dedup.

Owner: M6 | Layer: L3 | Status: implementation
Private to this module: other modules must not import it.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_DEDUP_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "dedup.yaml"

_REQUIRED_TOP_LEVEL_KEYS = frozenset({"weights", "thresholds", "blocking"})
_REQUIRED_WEIGHTS_KEYS = frozenset(
    {"semantic", "fuzzy_title", "date", "organizer", "location", "url"}
)
_REQUIRED_THRESHOLDS_KEYS = frozenset({"same", "possible"})
_REQUIRED_BLOCKING_KEYS = frozenset(
    {
        "date_window_days",
        "unknown_date_created_within_days",
        "organizer_fuzzy",
        "max_candidates",
    }
)


class DedupConfigError(ValueError):
    """Raised when dedup configuration is missing, malformed, or violates constraints."""


@dataclass(frozen=True)
class DedupWeights:
    semantic: float
    fuzzy_title: float
    date: float
    organizer: float
    location: float
    url: float


@dataclass(frozen=True)
class DedupThresholds:
    same: float
    possible: float


@dataclass(frozen=True)
class DedupBlocking:
    date_window_days: int
    unknown_date_created_within_days: int
    organizer_fuzzy: int
    max_candidates: int


@dataclass(frozen=True)
class DedupConfig:
    weights: DedupWeights
    thresholds: DedupThresholds
    blocking: DedupBlocking


def _validate_section_mapping(
    data: Any,
    expected_keys: frozenset[str],
    section_name: str,
) -> None:
    if not isinstance(data, dict):
        raise DedupConfigError(f"{section_name} must be a mapping, got {type(data).__name__}")
    for k in data:
        if not isinstance(k, str):
            raise DedupConfigError(
                f"Malformed key in {section_name}: keys must be strings, got {type(k).__name__} ({k!r})"
            )
    data_keys = set(data.keys())
    if data_keys != expected_keys:
        missing = expected_keys - data_keys
        extra = data_keys - expected_keys
        details = []
        if missing:
            details.append(f"missing: {sorted(missing)}")
        if extra:
            details.append(f"extra: {sorted(extra)}")
        raise DedupConfigError(f"Invalid {section_name} keys ({', '.join(details)})")


def _validate_numeric_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DedupConfigError(
            f"Field '{name}' must be a finite number, got {type(value).__name__}"
        )
    try:
        f_val = float(value)
    except (OverflowError, ValueError) as exc:
        raise DedupConfigError(
            f"Field '{name}' is not representable as a finite number: {exc}"
        ) from exc
    if not math.isfinite(f_val):
        raise DedupConfigError(f"Field '{name}' must be finite, got {value}")
    return f_val


def _validate_weight(value: Any, name: str) -> float:
    f_val = _validate_numeric_float(value, name)
    if f_val < 0.0:
        raise DedupConfigError(f"Weight '{name}' must be nonnegative, got {f_val}")
    return f_val


def _validate_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DedupConfigError(f"Field '{name}' must be an integer, got {type(value).__name__}")
    return value


def parse_dedup_config(data: Any) -> DedupConfig:
    """Parse and strictly validate a dictionary against the dedup configuration schema.

    Preserves exact weights, thresholds, and blocking values without normalization.
    Pure parsing/validation without file reading or mutable shared state.
    """
    _validate_section_mapping(data, _REQUIRED_TOP_LEVEL_KEYS, "top-level config")

    # 1. Weights
    raw_weights = data["weights"]
    _validate_section_mapping(raw_weights, _REQUIRED_WEIGHTS_KEYS, "'weights'")

    semantic = _validate_weight(raw_weights["semantic"], "weights.semantic")
    fuzzy_title = _validate_weight(raw_weights["fuzzy_title"], "weights.fuzzy_title")
    date = _validate_weight(raw_weights["date"], "weights.date")
    organizer = _validate_weight(raw_weights["organizer"], "weights.organizer")
    location = _validate_weight(raw_weights["location"], "weights.location")
    url = _validate_weight(raw_weights["url"], "weights.url")

    # Each term is already finite and nonnegative. At least one positive term
    # is equivalent to a positive sum, without overflowing for large weights.
    if not any(weight > 0.0 for weight in (fuzzy_title, date, organizer, location, url)):
        raise DedupConfigError("Sum of non-semantic weights must be positive for fallback support")

    weights = DedupWeights(
        semantic=semantic,
        fuzzy_title=fuzzy_title,
        date=date,
        organizer=organizer,
        location=location,
        url=url,
    )

    # 2. Thresholds
    raw_thresholds = data["thresholds"]
    _validate_section_mapping(raw_thresholds, _REQUIRED_THRESHOLDS_KEYS, "'thresholds'")

    same = _validate_numeric_float(raw_thresholds["same"], "thresholds.same")
    if not (0.0 <= same <= 1.0):
        raise DedupConfigError(f"Threshold 'same' must be within [0.0, 1.0], got {same}")

    possible = _validate_numeric_float(raw_thresholds["possible"], "thresholds.possible")
    if not (0.0 <= possible <= 1.0):
        raise DedupConfigError(f"Threshold 'possible' must be within [0.0, 1.0], got {possible}")

    if possible > same:
        raise DedupConfigError(
            f"Threshold 'possible' ({possible}) cannot be greater than 'same' ({same})"
        )

    thresholds = DedupThresholds(same=same, possible=possible)

    # 3. Blocking
    raw_blocking = data["blocking"]
    _validate_section_mapping(raw_blocking, _REQUIRED_BLOCKING_KEYS, "'blocking'")

    date_window_days = _validate_int(raw_blocking["date_window_days"], "blocking.date_window_days")
    if date_window_days < 0:
        raise DedupConfigError(
            f"'blocking.date_window_days' must be nonnegative, got {date_window_days}"
        )

    unknown_date_days = _validate_int(
        raw_blocking["unknown_date_created_within_days"],
        "blocking.unknown_date_created_within_days",
    )
    if unknown_date_days < 0:
        raise DedupConfigError(
            f"'blocking.unknown_date_created_within_days' must be nonnegative, got {unknown_date_days}"
        )

    organizer_fuzzy = _validate_int(raw_blocking["organizer_fuzzy"], "blocking.organizer_fuzzy")
    if not (0 <= organizer_fuzzy <= 100):
        raise DedupConfigError(
            f"'blocking.organizer_fuzzy' must be between 0 and 100, got {organizer_fuzzy}"
        )

    max_candidates = _validate_int(raw_blocking["max_candidates"], "blocking.max_candidates")
    if max_candidates <= 0:
        raise DedupConfigError(f"'blocking.max_candidates' must be positive, got {max_candidates}")

    blocking = DedupBlocking(
        date_window_days=date_window_days,
        unknown_date_created_within_days=unknown_date_days,
        organizer_fuzzy=organizer_fuzzy,
        max_candidates=max_candidates,
    )

    return DedupConfig(weights=weights, thresholds=thresholds, blocking=blocking)


def load_dedup_config_yaml(yaml_content: str) -> DedupConfig:
    """Parse dedup configuration from a YAML string."""
    try:
        parsed = yaml.safe_load(yaml_content)
    except yaml.YAMLError as exc:
        raise DedupConfigError(f"YAML parsing error: {exc}") from exc
    return parse_dedup_config(parsed)


def load_dedup_config(path: str | Path | None = None) -> DedupConfig:
    """Read and validate dedup configuration from a YAML file.

    If path is None, loads from data/config/dedup.yaml relative to project root.
    """
    config_path = Path(path) if path is not None else DEFAULT_DEDUP_CONFIG_PATH
    if not config_path.is_file():
        raise FileNotFoundError(f"Dedup configuration file not found at: {config_path}")

    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DedupConfigError(f"Could not read config file: {exc}") from exc

    return load_dedup_config_yaml(content)
