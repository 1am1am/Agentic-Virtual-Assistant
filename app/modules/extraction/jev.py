"""Extract activities by asking Jev to choose only source-backed candidates."""

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field

from app.contracts.common import FrozenModel
from app.modules.extraction import prompt
from app.modules.extraction.candidates import Candidate
from app.modules.extraction.validate import fold

_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data/config/extraction_jev.yaml"


class SelectionPolicy(FrozenModel):
    """Initial thresholds, kept with the extraction data for calibration."""

    presence_min: float = Field(ge=0.5, le=1)
    absence_max: float = Field(ge=0, lt=0.5)
    choice_min: float = Field(ge=0.5, le=1)
    max_titles: int = Field(ge=5, le=30)
    max_candidates_per_field: int = Field(ge=1, le=12)


@lru_cache(maxsize=1)
def _policy() -> SelectionPolicy:
    return SelectionPolicy.model_validate(yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8")))


def _state(announcement: str, candidates: tuple[Candidate, ...]) -> dict[str, Any]:
    return {
        "notice": announcement,
        "candidates": {
            c.id: {
                "text": prompt.provider_evidence(c.text[:500]),
                "kind": c.kind,
                "role": c.role,
                "scope": c.scope,
                **(
                    {"local_start": c.value, "local_end": c.end_value}
                    if c.kind == "schedule"
                    else {}
                ),
            }
            for c in candidates
        },
    }


def _noul(system: str, instructions: str) -> dict[str, Any]:
    return {"type": "noul", "instructions": f"{system}\n{instructions}"}


def _choice(system: str, instructions: str, criteria: dict[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": f"{system}\n{instructions}", "criteria": criteria}


def _probability(answers: dict[str, Any], key: str) -> float:
    return getattr(answers.get(key), "noul", 0.0)


def _selected_label(answers: dict[str, Any], key: str, policy: SelectionPolicy) -> str | None:
    answer = answers.get(key)
    label = getattr(answer, "choice", None)
    probabilities = getattr(answer, "probabilities", {})
    return label if label and probabilities.get(label, 0.0) >= policy.choice_min else None


def _ref(item: Candidate) -> str:
    return f"`candidates.{item.id}`"


def _nearby_titles(titles: tuple[Candidate, ...]) -> tuple[Candidate, ...]:
    """Find repeated program headings that may refer to the announcement's title."""
    if len(titles) < 2:
        return ()
    words = fold(titles[0].value).split()
    if len(words) < 3:
        return ()
    return tuple(t for t in titles[1:] if fold(t.value).split()[:3] == words[:3])


def _choose_titles(
    titles: tuple[Candidate, ...],
    repeats: tuple[Candidate, ...],
    answers: dict[str, Any],
    policy: SelectionPolicy,
) -> tuple[list[Candidate], bool]:
    unique: dict[str, Candidate] = {}
    duplicates = {
        title.id
        for title in repeats
        if _probability(answers, f"same_{title.id}") >= policy.presence_min
    }
    primary_supported = (
        len(titles) == 1
        and _selected_label(answers, "article_intent", policy) == "event"
        and _probability(answers, "is_activity") >= policy.presence_min
        and _probability(answers, f"title_{titles[0].id}") > policy.absence_max
    ) or any(
        _probability(answers, f"title_{title.id}") >= policy.presence_min
        for title in repeats
        if title.id in duplicates
    )
    uncertain = False
    for title in titles:
        if title.id in duplicates:
            continue
        probability = _probability(answers, f"title_{title.id}")
        if probability >= policy.presence_min or (title == titles[0] and primary_supported):
            unique.setdefault(fold(title.value or title.text), title)
        elif probability > policy.absence_max:
            uncertain = True
    return list(unique.values()), uncertain
