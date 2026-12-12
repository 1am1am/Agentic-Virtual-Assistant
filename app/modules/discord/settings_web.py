"""CampusQuest's signed-in Discord settings and OAuth callback."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.core import timeutil
from app.core.deps import get_app_settings, get_db, optional_user, require_user
from app.core.errors import UnauthenticatedError
from app.core.templating import templates
from app.modules.discord import links
from app.modules.discord.config import CALLBACK_PATH, SETTINGS_PATH

router = APIRouter()
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_LINK_CONFLICT_VI = (
    "Tài khoản Discord này hoặc tài khoản CampusQuest của bạn đã có liên kết. "
    "Hãy hủy liên kết cũ trước khi thử lại."
)
_LINK_EXPIRED_VI = "Yêu cầu liên kết đã hết hạn hoặc đã được sử dụng. Hãy thử lại."
STATUS_VI = {
    "ok": "Đã gửi DM thử thành công.",
    "queued": "Đang chờ kết quả gửi DM thử.",
    "blocked": "Chưa gửi được DM. Kiểm tra quyền nhận tin và tư cách thành viên máy chủ.",
    "failed": "Chưa gửi được DM. Kiểm tra quyền nhận tin trên Discord rồi thử lại.",
    "expired": "Chưa có kết quả gửi DM thử. Yêu cầu đã hết hạn, bạn có thể thử lại.",
    None: "Bạn chưa thử nhận DM.",
}


def _session(request: Request) -> str:
    session = getattr(request.state, "session", None)
    if session is None or not session.handle:
        raise UnauthenticatedError()
    return session.handle


def _render(request: Request, *, status: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(
        request, "discord/settings.html", context, status_code=status, headers=_PRIVATE
    )


def _redirect() -> RedirectResponse:
    return RedirectResponse(SETTINGS_PATH, status_code=303, headers=_PRIVATE)


@router.get(SETTINGS_PATH)
def settings_page(
    request: Request, user: CurrentUser = Depends(require_user), db: Session = Depends(get_db)
) -> Response:
    cfg = get_app_settings(request)
    link = links.find_link(db, cfg, user_id=user.id)
    groups = [
        (key, label, bool(getattr(link, field, None)))
        for key, (field, label) in links.GROUPS.items()
    ]
    test_result = links.test_attempt_status(db, link) if link else None
    if (
        link
        and test_result == "queued"
        and link.test_requested_at is not None
        and link.test_requested_at + links.STATE_TTL <= timeutil.now()
    ):
        test_result = "expired"
    can_dm = links.dm_ready(cfg)
    return _render(
        request,
        link=link,
        groups=groups,
        can_dm=can_dm,
        dm_test_pending=can_dm and test_result == "queued",
        test_status=STATUS_VI.get(test_result),
        test_failed_with_active_link=bool(
            link and link.test_result == "ok" and test_result == "failed"
        ),
    )


@router.post(f"{SETTINGS_PATH}/connect")
def connect(
    request: Request, user: CurrentUser = Depends(require_user), db: Session = Depends(get_db)
) -> Response:
    cfg = get_app_settings(request)
    if links.find_link(db, cfg, user_id=user.id):
        return _redirect()
    url = links.start(db, cfg, user.id, _session(request))
    db.commit()
    return RedirectResponse(url, status_code=303, headers=_PRIVATE)


@router.get(CALLBACK_PATH)
def callback(
    request: Request,
    user: CurrentUser | None = Depends(optional_user),
    db: Session = Depends(get_db),
) -> Response:
    if user is None:
        # Never put Discord's OAuth code/state in the login next parameter.
        return RedirectResponse(f"/login?next={SETTINGS_PATH}", status_code=303, headers=_PRIVATE)
    cfg = get_app_settings(request)
    handle = _session(request)
    query = request.query_params
    if not links.consume(db, cfg, user.id, handle, query.get("state", "")):
        return _render(request, status=400, notice="Yêu cầu liên kết đã hết hạn. Hãy thử lại.")
    db.commit()
    identity = (
        None
        if "error" in query
        else links.identify(request.app.state.discord_client, cfg, query.get("code", ""))
    )
    if not identity:
        return _render(
            request, status=400, notice="Chưa xác minh được tài khoản Discord. Hãy thử lại."
        )
    discord_id = identity["id"]
    if links.has_conflicting_link(db, user.id, discord_id):
        return _render(request, status=409, notice=_LINK_CONFLICT_VI)
    reference = links.stage_identity(db, cfg, user.id, handle, discord_id)
    db.commit()
    if reference is None:
        return _render(request, status=409, notice="Đã có yêu cầu mới hơn. Hãy quay lại cài đặt.")
    name = identity.get("username")
    return _render(
        request,
        reference=reference,
        discord_id=discord_id,
        discord_name=name[:80] if isinstance(name, str) else None,
    )


@router.post(f"{SETTINGS_PATH}/confirm")
def confirm(
    request: Request,
    reference: Annotated[str, Form(max_length=64)],
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    result = links.confirm(db, get_app_settings(request), user.id, _session(request), reference)
    db.commit()
    if result is links.ConfirmationResult.ALREADY_LINKED:
        return _render(request, status=409, notice=_LINK_CONFLICT_VI)
    if result is links.ConfirmationResult.EXPIRED:
        return _render(request, status=409, notice=_LINK_EXPIRED_VI)
    return _redirect()


@router.post(f"{SETTINGS_PATH}/test")
def test_dm(
    request: Request, user: CurrentUser = Depends(require_user), db: Session = Depends(get_db)
) -> Response:
    cfg = get_app_settings(request)
    link = links.find_link(db, cfg, user_id=user.id, lock=True) if links.dm_ready(cfg) else None
    if link:
        from_source = f"web:{int(timeutil.now().timestamp())}"
        links.queue_test(db, link, from_source)
        db.commit()
    return _redirect()


@router.post(f"{SETTINGS_PATH}/consent")
def consent(
    request: Request,
    group: Annotated[str, Form(max_length=16)],
    enabled: Annotated[str, Form(max_length=1)],
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    cfg = get_app_settings(request)
    link = links.find_link(db, cfg, user_id=user.id, lock=True)
    if (
        not link
        or enabled not in {"0", "1"}
        or (enabled == "1" and not links.dm_ready(cfg))
        or not links.set_consent(db, link, group, enabled == "1")
    ):
        return _render(
            request,
            status=409,
            notice="Chưa thể cập nhật nhận tin. Hãy kiểm tra kết quả tin nhắn thử.",
        )
    db.commit()
    return _redirect()


@router.post(f"{SETTINGS_PATH}/unlink")
def unlink(
    request: Request, user: CurrentUser = Depends(require_user), db: Session = Depends(get_db)
) -> Response:
    link = links.find_link(db, get_app_settings(request), user_id=user.id, lock=True)
    links.unlink(db, user.id, link)
    db.commit()
    return _redirect()
