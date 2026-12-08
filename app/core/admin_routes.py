"""Admin router (/admin) protected by require_admin (Plan 3 RBAC).

Owner: M5 | Layer: edge | Status: implemented (Plan 3 RBAC)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.common import CurrentUser
from app.core import timeutil
from app.core.deps import get_db, require_admin
from app.core.templating import templates
from app.models.platform import AuthSession, User

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])


def _build_user_stats(db: Session, *, days: int = 14) -> dict[str, object]:
    """Compute anonymous user and session counts plus a 14-day VN-local trend."""
    now_utc = timeutil.now()
    today_vn = timeutil.to_local(now_utc).date()
    start_day = today_vn - timedelta(days=days - 1)
    start_utc = datetime(
        start_day.year, start_day.month, start_day.day, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)
    new_7d_day = today_vn - timedelta(days=6)
    new_7d_utc = datetime(
        new_7d_day.year, new_7d_day.month, new_7d_day.day, tzinfo=timeutil.LOCAL_TZ
    ).astimezone(UTC)

    user_rows = list(db.execute(select(User.is_active, User.created_at)).all())
    total_active_users = sum(1 for is_active, _ in user_rows if is_active)
    new_users_7d = sum(
        1 for is_active, created_at in user_rows if is_active and created_at >= new_7d_utc
    )

    active_sessions = len(
        list(db.scalars(select(AuthSession.digest).where(AuthSession.expires_at > now_utc)).all())
    )
    users_by_day: dict = {}
    for is_active, created_at in user_rows:
        if is_active and created_at >= start_utc:
            d = timeutil.to_local(created_at).date()
            users_by_day[d] = users_by_day.get(d, 0) + 1

    trend = []
    max_val = 1
    for offset in range(days):
        day = start_day + timedelta(days=offset)
        u_cnt = users_by_day.get(day, 0)
        max_val = max(max_val, u_cnt)
        trend.append(
            {
                "label": day.strftime("%d/%m"),
                "new_users": u_cnt,
            }
        )
    for item in trend:
        item["users_pct"] = round(item["new_users"] * 100 / max_val)

    return {
        "total_users": total_active_users,
        "new_7d": new_users_7d,
        "active_sessions": active_sessions,
        "trend": trend,
    }


@router.get("/admin", response_class=HTMLResponse)
def admin_home(
    request: Request,
    admin: CurrentUser = Depends(require_admin),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render the admin landing page."""
    return templates.TemplateResponse(
        request,
        "admin/index.html",
        {
            "user": admin,
            "user_stats": _build_user_stats(db),
        },
    )
