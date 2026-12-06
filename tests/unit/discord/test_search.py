"""Local time, canonical filters and safe Discord renders."""

from datetime import timedelta

import pytest

from app.modules.discord.commands import parse_search
from app.modules.discord.rendering import activity_embed, safe_text
from app.modules.discord.service import Pages


def test_filters_keep_topic_and_drl_separate(freeze_now):
    freeze_now("2026-11-12T17:00:00+00:00")
    options = [
        {"name": "tu-khoa", "value": "  hội thảo "},
        {"name": "thoi-gian", "value": 30},
        {"name": "co-so", "value": "nvc"},
        {"name": "hinh-thuc", "value": "offline"},
        {"name": "chu-de", "value": "volunteer"},
        {"name": "hang-muc", "value": "C2"},
        {"name": "con-dang-ky", "value": True},
    ]
    query = parse_search(options)
    assert query.date_to.isoformat() == "2026-12-12"
    assert query.text == "hội thảo" and query.page_size == 5
    assert query.tags == ["volunteer"] and query.category_codes == ["C2"]
    assert query.campus_codes == ["nvc"] and query.formats == ["offline"]
    assert query.registration_open_only and not query.include_cancelled
    with pytest.raises(ValueError):
        parse_search([{"name": "chu-de", "value": "C2"}])


def test_expired_or_restarted_page_has_no_state(freeze_now):
    now = freeze_now()
    owner = ("100", "200")
    pages = Pages()
    key = pages.create(owner, parse_search([]), 2)
    assert Pages().advance(f"cq-page:{key}:next", owner) is None
    assert pages.advance(f"cq-page:{key}:back", owner) is None
    freeze_now((now + timedelta(minutes=5)).isoformat())
    assert pages.advance(f"cq-page:{key}:next", owner) is None


def test_render_escapes_untrusted_title_and_localizes_date(fixture_activities, freeze_now):
    now = freeze_now()
    activity = next(iter(fixture_activities.values())).model_copy(
        update={
            "title": "[lạ](https://outside.invalid)\n@everyone",
            "start_at": now,
            "start_has_time": False,
            "registration_deadline": now,
        }
    )
    embed = activity_embed(activity, "https://stage.example.org")
    assert "https://" not in embed["title"]
    assert "\\[" in embed["title"] and "\n" not in embed["title"]
    assert embed["fields"][0]["value"] == "12/11/2026 · Chưa rõ giờ"
    assert "Đã hết hạn đăng ký" in embed["fields"][-1]["value"]
    assert len(safe_text("*" * 300, 220)) <= 220
