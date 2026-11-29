"""Recommendation ranking configuration loaded from ``data/config/ranking.yaml``.

Owner: M7 | Layer: L6 | Status: implemented (T7.3)
Private to this module: other modules must not import it.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md §4
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from app.contracts.recommendation import RankComponents

_RANKING_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "ranking.yaml"


class UrgencyConfig(BaseModel):
    """Urgency curve parameters for registration deadline proximity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_within_days: float
    zero_after_days: float
    no_deadline: float


class CertaintyConfig(BaseModel):
    """Certainty sub-scores mapped to ĐRL evaluation basis and confidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    explicit: float
    estimated_medium: float
    estimated_low: float
    unknown: float


class PreferenceConfig(BaseModel):
    """Interest/format preference scoring parameters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    no_interests_default: float
    format_bonus: float
    embedding_weight: float = 0.0


class RankingConfig(BaseModel):
    """Immutable configuration validated against ``RankComponents`` fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    weights: dict[str, float]
    drl_points_for_full_score: float
    schedule_fit: dict[str, float]
    location_fit: dict[str, float]
    urgency: UrgencyConfig
    certainty: CertaintyConfig
    preference: PreferenceConfig

    @model_validator(mode="after")
    def _validate_weights(self) -> RankingConfig:
        expected = set(RankComponents.model_fields)
        if set(self.weights) != expected:
            raise ValueError(
                f"ranking.yaml weights {sorted(self.weights)} must match RankComponents {sorted(expected)}"
            )
        if self.drl_points_for_full_score <= 0:
            raise ValueError("drl_points_for_full_score must be positive")
        return self


@lru_cache(maxsize=1)
def load_ranking_config(path: Path = _RANKING_CONFIG_PATH) -> RankingConfig:
    """Load and validate ``data/config/ranking.yaml`` (cached)."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return RankingConfig.model_validate(raw)


def reload_ranking_config() -> RankingConfig:
    """Clear the cached ranking configuration and reload from disk."""
    load_ranking_config.cache_clear()
    return load_ranking_config()
