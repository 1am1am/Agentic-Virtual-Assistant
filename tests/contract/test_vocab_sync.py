"""Data files stay in sync with the contract enums and DTOs (IO-27, IO-66; Module_IO_Rules.md §17).

Owner: M3 | Layer: test
Already covered elsewhere (not repeated here):
- data/vocab/activity_fields.yaml keys == ActivityField: tests/contract/test_contracts_basic.py
- data/vocab/activity_tags.yaml keys == ActivityTag: tests/unit/extraction/test_vocab_files.py
"""

from pathlib import Path

import yaml

from app.contracts.enums import ActivityField
from app.contracts.recommendation import RankComponents

DATA = Path(__file__).resolve().parents[2] / "data"


def load(relative: str) -> dict:
    return yaml.safe_load((DATA / relative).read_text(encoding="utf-8"))


def test_ranking_weights_match_rank_components() -> None:
    weights = load("config/ranking.yaml")["weights"]
    assert set(weights) == set(RankComponents.model_fields)


def test_report_fields_are_activity_fields() -> None:
    fields = load("vocab/report_fields.yaml")["fields"]
    values = {field.value for field in ActivityField}
    assert set(fields) <= values, sorted(set(fields) - values)
    assert len(fields) == len(set(fields)), "duplicate report field"
