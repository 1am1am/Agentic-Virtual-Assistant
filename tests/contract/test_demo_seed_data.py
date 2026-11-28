"""data/demo/seed_activities.yaml stays true to the real announcements it is taken from.

Owner: M3 | Layer: test
Every demo activity names a golden item (data/golden/items/<id>.json): its source URL, times of day,
place and ĐRL promise must be the ones of that real announcement. Only the date is moved (day_offset),
so nothing in the demo catalog is invented (AGENTS.md §4.2: no invented ĐRL points).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from scripts.seed_demo import SeedActivity, activity_edit, load_seed_activities

GOLDEN = Path(__file__).resolve().parents[2] / "data" / "golden" / "items"
ITEMS = load_seed_activities()


def golden(item: SeedActivity) -> dict[str, Any]:
    return json.loads((GOLDEN / f"{item.golden}.json").read_text(encoding="utf-8"))


def test_the_file_has_a_dozen_activities_of_several_kinds() -> None:
    assert len(ITEMS) >= 10
    assert {i.format.value for i in ITEMS} >= {"offline", "online"}
    assert any(i.explicit_drl for i in ITEMS) and any(not i.explicit_drl for i in ITEMS)


@pytest.mark.parametrize("item", ITEMS, ids=[i.key for i in ITEMS])
def test_each_activity_matches_its_real_announcement(item: SeedActivity) -> None:
    g = golden(item)
    expected = g["expected"]["activities"][0]
    assert item.source_url == g["source"]["url"]
    if expected.get("start_time"):
        assert item.start.strftime("%H:%M") == expected["start_time"]
    if expected.get("end_time"):
        assert item.end is not None and item.end.strftime("%H:%M") == expected["end_time"]
    else:
        assert item.end is None  # no end time in the announcement: none invented
    assert item.format.value == expected["format"]
    if expected.get("online_platform"):
        assert item.online_platform == expected["online_platform"]


@pytest.mark.parametrize("item", ITEMS, ids=[i.key for i in ITEMS])
def test_every_drl_promise_is_a_sentence_of_the_announcement(item: SeedActivity) -> None:
    text = golden(item)["text"]
    for claim in item.explicit_drl:
        assert claim.excerpt in text
        if claim.points_min is not None:
            assert str(int(claim.points_min)) in claim.excerpt


def test_dates_are_counted_from_the_day_of_the_run_in_local_time() -> None:
    item = next(i for i in ITEMS if i.key == "geocomply")  # day_offset 3, 14:00-16:00
    edit = activity_edit(item, date(2026, 12, 1))
    assert edit.start_at is not None and edit.end_at is not None
    assert edit.start_at.isoformat() == "2026-12-04T07:00:00+00:00"  # 14:00 Asia/Ho_Chi_Minh
    assert edit.end_at.isoformat() == "2026-12-04T09:00:00+00:00"
    assert edit.start_has_time is True
