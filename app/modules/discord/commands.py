"""Guild command definitions and Catalog query construction share one filter vocabulary."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

from app.contracts.activity import ActivitySearchQuery
from app.contracts.enums import ActivityFormat, ActivityTag
from app.core import timeutil

_DATA = Path(__file__).resolve().parents[3] / "data"


def _read_yaml(path: str) -> Any:
    return yaml.safe_load((_DATA / path).read_text(encoding="utf-8"))


CAMPUSES = {code: row["name"] for code, row in _read_yaml("vocab/campuses.yaml").items()}
TOPICS = _read_yaml("vocab/activity_tags.yaml")
CATEGORIES = {
    row["code"]: f"{row['code']} · {row['name']}"
    for row in _read_yaml("regulation/hcmus_drl_tt40_2026.yaml")["categories"]
}
FORMATS = {
    ActivityFormat.OFFLINE: "Trực tiếp",
    ActivityFormat.ONLINE: "Trực tuyến",
    ActivityFormat.HYBRID: "Kết hợp",
}
WINDOWS = {7: "7 ngày", 30: "30 ngày"}
PAGE_SIZE = 5
MAX_KEYWORD = 100


def _choice(name: str, description: str, choices: dict, kind: int = 3) -> dict:
    return {
        "name": name,
        "description": description,
        "type": kind,
        "choices": [{"name": label[:100], "value": code} for code, label in choices.items()],
    }


def search_command() -> dict:
    """Return the guild-scoped slash command using canonical values."""
    return {
        "name": "hoat-dong",
        "description": "Tìm hoạt động sắp tới của CampusQuest",
        "type": 1,
        "options": [
            {
                "name": "tu-khoa",
                "description": "Từ khóa tìm kiếm",
                "type": 3,
                "max_length": MAX_KEYWORD,
            },
            _choice("thoi-gian", "Số ngày tính từ hôm nay", WINDOWS, kind=4),
            _choice("co-so", "Cơ sở tổ chức", CAMPUSES),
            _choice("hinh-thuc", "Hình thức tham gia", FORMATS),
            _choice("chu-de", "Chủ đề hoạt động", TOPICS),
            _choice("hang-muc", "Hạng mục điểm rèn luyện", CATEGORIES),
            {"name": "con-dang-ky", "description": "Chỉ lấy hoạt động còn hạn đăng ký", "type": 5},
        ],
    }


def linked_commands() -> list[dict]:
    return [
        {
            "name": "lien-ket",
            "description": "Mở cài đặt liên kết Discord với CampusQuest",
            "type": 1,
        },
        {
            "name": "nhan-tin",
            "description": "Quản lý tin nhắn CampusQuest",
            "type": 1,
            "options": [
                {
                    "name": "trang-thai",
                    "type": 1,
                    "description": "Xem trạng thái liên kết và nhận tin",
                },
                {"name": "bat", "type": 1, "description": "Chọn loại tin nhắn trong CampusQuest"},
                {"name": "thu", "type": 1, "description": "Gửi một tin nhắn thử"},
                {"name": "tat", "type": 1, "description": "Mở trang để tắt nhận tin"},
            ],
        },
    ]


def _optional_choice(options: dict, name: str, choices: dict) -> list[str]:
    if name not in options:
        return []
    value = options[name]
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Invalid choice")
    return [value]


def parse_search(options: object) -> ActivitySearchQuery:
    """Bound the search to local calendar days and values registered with Discord."""
    if not isinstance(options, list) or len(options) > 7:
        raise ValueError("Invalid search options")
    valid_names = {option["name"] for option in search_command()["options"]}
    values = {}
    for option in options:
        if not isinstance(option, dict):
            raise ValueError("Invalid option")
        name = option.get("name")
        if not isinstance(name, str) or name not in valid_names or name in values:
            raise ValueError("Invalid option name")
        values[name] = option.get("value")
    keyword = values.get("tu-khoa", "")
    days = values.get("thoi-gian", 7)
    only_open = values.get("con-dang-ky", False)
    if (
        not isinstance(keyword, str)
        or len(keyword) > MAX_KEYWORD
        or (keyword and not keyword.isprintable())
        or type(days) is not int
        or days not in WINDOWS
        or type(only_open) is not bool
    ):
        raise ValueError("Invalid search filter")
    # Catalog's include_past=False keeps in-progress rows. Only supply an upper date bound.
    today = timeutil.to_local(timeutil.now()).date()
    return ActivitySearchQuery(
        text=keyword.strip() or None,
        date_to=today + timedelta(days=days - 1),
        campus_codes=_optional_choice(values, "co-so", CAMPUSES),
        formats=[ActivityFormat(v) for v in _optional_choice(values, "hinh-thuc", FORMATS)],
        tags=[ActivityTag(v) for v in _optional_choice(values, "chu-de", TOPICS)],
        category_codes=_optional_choice(values, "hang-muc", CATEGORIES),
        registration_open_only=only_open,
        page_size=PAGE_SIZE,
    )
