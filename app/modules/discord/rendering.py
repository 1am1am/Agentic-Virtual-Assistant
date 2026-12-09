"""Vietnamese message payloads projected from public Catalog fields."""

import re
from datetime import datetime

from app.contracts.activity import ActivitySummaryDTO
from app.core import timeutil
from app.modules.discord.commands import CAMPUSES, FORMATS

EPHEMERAL = 64


def safe_text(value: str, limit: int) -> str:
    """Escape Discord formatting and break links from announcement text."""
    text = " ".join(value.split())
    text = re.sub(r"(?i)\b(https?|www|discord)(?=[:.])", lambda m: m[0] + "\u200b", text)
    escaped = "".join("\\" + char if char in "\\*_~|[]<>#\x60()" else char for char in text)
    return escaped if len(escaped) <= limit else escaped[: limit - 1].rstrip("\\") + "…"


def activity_embed(
    activity: ActivitySummaryDTO,
    origin: str,
    *,
    location: str | None = None,
    notice: str = "",
) -> dict:
    """Show public schedule and registration facts, with a canonical web link."""
    if activity.schedule_postponed and notice != "Đã hủy":
        notice = "Tạm hoãn"
    fields = [
        {"name": "Thời gian", "value": _start(activity.start_at, activity.start_has_time, notice)},
    ]
    if (venue := location or CAMPUSES.get(activity.campus_code)) and (
        venue_text := safe_text(venue, 210)
    ):
        fields.append({"name": "Địa điểm", "value": venue_text})
    if activity.format:
        fields.append({"name": "Hình thức", "value": FORMATS[activity.format]})
    if deadline := activity.registration_deadline:
        value = timeutil.to_local(deadline).strftime("%d/%m/%Y %H:%M")
        if deadline <= timeutil.now():
            value = f"{value} · Đã hết hạn đăng ký"
        fields.append({"name": "Hạn đăng ký", "value": value})
    return {
        "title": safe_text(f"{notice} · {activity.title}" if notice else activity.title, 220)
        or "Hoạt động CampusQuest",
        "url": f"{origin.rstrip('/')}/activities/{activity.id}",
        "fields": fields,
        "description": "Mở tiêu đề để xem trên CampusQuest.",
    }


def _start(value: datetime | None, has_time: bool, notice: str) -> str:
    if notice == "Tạm hoãn":
        return "Chưa công bố thời gian mới"
    if value is None:
        return "Chưa công bố thời gian mới" if notice == "Đã đổi lịch" else "Chưa rõ giờ"
    local = timeutil.to_local(value)
    return local.strftime("%d/%m/%Y %H:%M") if has_time else f"{local:%d/%m/%Y} · Chưa rõ giờ"


def message(content: str, **extra: object) -> dict:
    """Common explicit no-mention policy for all reply and outbound payloads."""
    return {"content": content, "allowed_mentions": {"parse": []}, **extra}


def private(content: str, **extra: object) -> dict:
    return {"type": 4, "data": message(content, flags=EPHEMERAL, **extra)}
