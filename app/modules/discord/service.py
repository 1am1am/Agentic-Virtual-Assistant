"""Discord read-only search and bounded single-worker pagination."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from secrets import token_urlsafe
from threading import Lock

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.contracts.activity import ActivitySearchQuery
from app.contracts.enums import ActivityStatus
from app.core import timeutil
from app.modules.catalog import service as catalog
from app.modules.discord.rendering import activity_embed, message

MAX_PAGES = 200
PAGE_TTL = timedelta(minutes=5)


@dataclass(frozen=True)
class PageState:
    owner: tuple[str, str]
    query: ActivitySearchQuery
    last_page: int
    expires_at: datetime


class Pages:
    """Bounded, ephemeral tokens. A foreign click never consumes the owner's token."""

    def __init__(self) -> None:
        self._entries: OrderedDict[str, PageState] = OrderedDict()
        self._lock = Lock()

    def create(self, owner: tuple[str, str], query: ActivitySearchQuery, last_page: int) -> str:
        key = token_urlsafe(18)
        with self._lock:
            self._entries[key] = PageState(owner, query, last_page, timeutil.now() + PAGE_TTL)
            if len(self._entries) > 512:
                self._entries.popitem(last=False)
        return key

    def advance(self, custom_id: str, owner: tuple[str, str]) -> ActivitySearchQuery | None:
        prefix, separator, rest = custom_id.partition(":")
        key, _, direction = rest.partition(":")
        if prefix != "cq-page" or not separator or direction not in {"back", "next"}:
            return None
        with self._lock:
            state = self._entries.get(key)
            if not state or state.owner != owner or state.expires_at <= timeutil.now():
                return None
            page = state.query.page + (1 if direction == "next" else -1)
            if not 1 <= page <= state.last_page:
                return None
            del self._entries[key]
        return state.query.model_copy(update={"page": page})


def search(
    db: Session, query: ActivitySearchQuery, origin: str, pages: Pages, owner: tuple[str, str]
) -> dict:
    """Read only a bounded public page and build the next navigation controls."""
    db.execute(text("SET LOCAL statement_timeout = '2000ms'"))
    result = catalog.search_activities(db, query)
    embeds = [
        activity_embed(activity, origin)
        for activity in result.items
        if activity.status is ActivityStatus.PUBLISHED
    ]
    if not embeds:
        return message(
            "Chưa có hoạt động phù hợp. Hãy thử đổi bộ lọc với /hoat-dong.",
            embeds=[],
            components=[],
        )
    last = min(MAX_PAGES, (result.total + query.page_size - 1) // query.page_size)
    buttons = []
    if last > 1:
        key = pages.create(owner, query, last)
        if query.page > 1:
            buttons.append(_button(key, "back", "Trang trước"))
        if query.page < last:
            buttons.append(_button(key, "next", "Trang sau"))
    components = [{"type": 1, "components": buttons}] if buttons else []
    return message(
        f"Hoạt động sắp tới · Trang {query.page}/{last}", embeds=embeds, components=components
    )


def _button(key: str, direction: str, label: str) -> dict:
    return {"type": 2, "style": 2, "label": label, "custom_id": f"cq-page:{key}:{direction}"}
