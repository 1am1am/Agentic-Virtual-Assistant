"""Signed Discord HTTP ingress. Catalog work runs after the initial acknowledgement."""

import json
import logging
from threading import BoundedSemaphore

from fastapi import APIRouter, BackgroundTasks, FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.config import Settings
from app.contracts.activity import ActivitySearchQuery
from app.core.accounts import account_is_active
from app.core.deps import get_app_settings
from app.db import get_session_factory
from app.modules.discord import links, settings_web
from app.modules.discord.client import INTERACTION_TOKEN, DiscordClient
from app.modules.discord.commands import parse_search
from app.modules.discord.config import INTERACTIONS_PATH, SETTINGS_PATH, ready
from app.modules.discord.rendering import EPHEMERAL, message, private
from app.modules.discord.security import MAX_BODY_BYTES, snowflake, valid_signature
from app.modules.discord.service import Pages, search

router = APIRouter()
logger = logging.getLogger(__name__)


def configure(app: FastAPI, settings: Settings) -> None:
    """Give this app instance its own search capacity and pagination tokens."""
    if not ready(settings):
        if settings.feature_discord_enabled:
            logger.warning(
                "Discord disabled: check app, guild, channel, public key and HTTPS origin settings"
            )
        return
    app.state.discord_interactions_endpoint = interactions
    app.state.discord_pages = Pages()
    app.state.discord_capacity = BoundedSemaphore(8)
    app.state.discord_client = DiscordClient(settings)
    app.include_router(router)
    if links.link_ready(settings):
        app.state.discord_settings_enabled = True
        app.include_router(settings_web.router)


@router.post(INTERACTIONS_PATH)
async def interactions(request: Request, background: BackgroundTasks) -> Response:
    settings = get_app_settings(request)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            return Response(status_code=413)
        body.extend(chunk)
    timestamp = request.headers.get("X-Signature-Timestamp", "")
    signature = request.headers.get("X-Signature-Ed25519", "")
    if not valid_signature(settings.discord_public_key, timestamp, signature, bytes(body)):
        return Response(status_code=401)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return Response(status_code=400)
    if (
        not isinstance(payload, dict)
        or payload.get("application_id") != settings.discord_app_id
        or type(payload.get("type")) is not int
    ):
        return Response(status_code=400)
    if payload["type"] == 1:
        return JSONResponse({"type": 1})
    # Validation is bounded in memory. Blocking work is performed after the acknowledgement.
    result = _route(request, payload, background)
    return JSONResponse(result, background=background)


def _route(request: Request, payload: dict, background: BackgroundTasks) -> dict:
    settings = get_app_settings(request)
    state = request.app.state
    member = payload.get("member")
    user = member.get("user") if isinstance(member, dict) else None
    user_id = user.get("id") if isinstance(user, dict) else None
    if (
        payload.get("guild_id") != settings.discord_guild_id
        or payload.get("channel_id") != settings.discord_command_channel_id
        or not snowflake(user_id)
    ):
        return private("Lệnh CampusQuest chỉ dùng trong kênh tra cứu của máy chủ.")
    data = payload.get("data")
    token = payload.get("token")
    if (
        not isinstance(data, dict)
        or not isinstance(token, str)
        or not INTERACTION_TOKEN.fullmatch(token)
    ):
        return private("Yêu cầu Discord không hợp lệ.")
    if payload["type"] == 2 and data.get("name") in ("lien-ket", "nhan-tin"):
        return _linked_command(request, payload, data, user_id, token, background)
    owner = (settings.discord_guild_id, user_id)
    if payload["type"] == 2 and data.get("name") == "hoat-dong":
        try:
            query = parse_search(data.get("options", []))
        except ValueError:
            return private("Bộ lọc không hợp lệ. Hãy chạy lại /hoat-dong.")
        callback = {"type": 5, "data": {"flags": EPHEMERAL}}
    elif payload["type"] == 3:
        custom_id = data.get("custom_id")
        query = (
            state.discord_pages.advance(custom_id, owner) if isinstance(custom_id, str) else None
        )
        if query is None:
            return private("Bộ lọc đã hết hạn. Hãy chạy lại /hoat-dong.")
        callback = {"type": 6}
    else:
        return private("Lệnh CampusQuest không được hỗ trợ.")
    if not state.discord_capacity.acquire(blocking=False):
        return private("CampusQuest đang bận. Vui lòng thử lại sau.")
    background.add_task(
        _reply,
        state.discord_client,
        state.discord_pages,
        state.discord_capacity,
        token,
        query,
        owner,
        settings.public_base_url,
    )
    return callback


def _reply(
    client: DiscordClient,
    pages: Pages,
    capacity: BoundedSemaphore,
    token: str,
    query: ActivitySearchQuery,
    owner: tuple[str, str],
    origin: str,
) -> None:
    try:
        try:
            with get_session_factory()() as db:
                reply = search(db, query, origin, pages, owner)
        except Exception as exc:
            logger.warning("Discord catalog lookup failed (%s)", type(exc).__name__)
            reply = message(
                "Chưa thể tra cứu. Hãy chạy lại /hoat-dong sau.", embeds=[], components=[]
            )
        client.finish_interaction(token, reply)
    finally:
        capacity.release()


def _settings_button(cfg: Settings) -> list[dict]:
    return [
        {
            "type": 1,
            "components": [
                {
                    "type": 2,
                    "style": 5,
                    "label": "Mở cài đặt Discord",
                    "url": cfg.public_base_url.rstrip("/") + SETTINGS_PATH,
                }
            ],
        }
    ]


def _linked_command(
    request: Request,
    payload: dict,
    data: dict,
    user_id: str,
    token: str,
    background: BackgroundTasks,
) -> dict:
    cfg = get_app_settings(request)
    if not links.link_ready(cfg):
        return private("Tính năng liên kết Discord chưa sẵn sàng.")
    if data["name"] == "lien-ket":
        return private(
            "Mở CampusQuest để liên kết tài khoản Discord.", components=_settings_button(cfg)
        )
    options = data.get("options")
    if not isinstance(options, list) or len(options) != 1 or not isinstance(options[0], dict):
        return private("Lệnh nhận tin không hợp lệ.")
    action = options[0].get("name")
    if action in ("bat", "tat"):
        return private(
            "Mở CampusQuest để thay đổi lựa chọn nhận tin.", components=_settings_button(cfg)
        )
    interaction_id = payload.get("id")
    if action not in ("trang-thai", "thu") or not snowflake(interaction_id):
        return private("Lệnh nhận tin không hợp lệ.")
    if action == "thu" and not links.dm_ready(cfg):
        return private("Tính năng gửi DM đang tạm tắt.")
    capacity = request.app.state.discord_capacity
    if not capacity.acquire(blocking=False):
        return private("CampusQuest đang bận. Vui lòng thử lại sau.")
    background.add_task(
        _reply_link,
        cfg,
        request.app.state.discord_client,
        capacity,
        action,
        user_id,
        interaction_id,
        token,
    )
    return {"type": 5, "data": {"flags": EPHEMERAL}}


def _reply_link(
    cfg: Settings,
    client: DiscordClient,
    capacity: BoundedSemaphore,
    action: str,
    discord_id: str,
    interaction_id: str,
    token: str,
) -> None:
    try:
        try:
            with get_session_factory().begin() as db:
                link = links.find_link(db, cfg, discord_id=discord_id, lock=action == "thu")
                if not link or not account_is_active(db, link.user_id):
                    info = "Bạn chưa liên kết tài khoản CampusQuest."
                elif action == "thu":
                    queued = links.queue_test(db, link, f"interaction:{interaction_id}")
                    info = (
                        "Đã nhận yêu cầu gửi DM thử. Xem kết quả trong cài đặt."
                        if queued == "queued"
                        else "Bạn vừa yêu cầu DM thử. Hãy đợi hai phút."
                    )
                else:
                    settings = [
                        label for field, label in links.GROUPS.values() if getattr(link, field)
                    ]
                    groups = ", ".join(settings) if settings else "Chưa bật nhóm nào"
                    status = settings_web.STATUS_VI.get(links.test_attempt_status(db, link), "")
                    info = f"Đã liên kết CampusQuest. {groups}. {status}"
                    if not links.dm_ready(cfg):
                        info += " Tính năng gửi DM đang tạm tắt."
        except Exception as exc:
            logger.warning("Discord settings command failed (%s)", type(exc).__name__)
            info = "Chưa thể mở thông tin nhận tin. Hãy thử lại sau."
        client.finish_interaction(token, message(info, components=_settings_button(cfg)))
    finally:
        capacity.release()
