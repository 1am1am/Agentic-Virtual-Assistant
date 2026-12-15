"""/, /recommendations, hide / not interested, /partials/for-me/{activity_id}.

Owner: M7 | Layer: L6 | Status: implemented (T7.4)
Routes and partials of this module. Edge layer: may call any module's service.py.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime, timedelta
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

import app.modules.drl.regulation as drl_regulation
import app.modules.drl.service as drl_service
import app.modules.profile.service as profile_service
from app.contracts.common import CurrentUser
from app.contracts.drl import CategoryDTO, ScoreSummary
from app.contracts.enums import ActivityFormat, ActivityStatus, ActivityTag, ConflictStatus
from app.contracts.profile import ProfileDTO
from app.contracts.recommendation import RecommendationFilters
from app.contracts.tracker import ParticipationDTO
from app.core import timeutil
from app.core.deps import get_db, optional_user, require_user
from app.core.errors import NotFoundError, ValidationError
from app.core.templating import templates
from app.core.urls import safe_next
from app.modules.notifications import service as notifications_service
from app.modules.recommendation import assistant, service
from app.modules.tracker import service as tracker_service
from app.web.filters import campus_label, register_filters

public_router = APIRouter(tags=["recommendation"])
router = APIRouter(tags=["recommendation"])
register_filters(templates.env)

_FORMAT_LABELS = [
    (ActivityFormat.OFFLINE.value, "Trực tiếp"),
    (ActivityFormat.ONLINE.value, "Trực tuyến"),
    (ActivityFormat.HYBRID.value, "Kết hợp"),
]


_TOPICS = {
    "academic": (
        "Học thuật",
        {
            ActivityTag.ACADEMIC_SEMINAR,
            ActivityTag.COMPETITION_ACADEMIC,
            ActivityTag.WORKSHOP_SKILLS,
        },
    ),
    "volunteer": (
        "Tình nguyện",
        {
            ActivityTag.VOLUNTEER,
            ActivityTag.COMMUNITY_SERVICE,
            ActivityTag.BLOOD_DONATION,
        },
    ),
}
_CAMPUS_CODES = ("nvc", "linh_trung", "online", "other")
_PERIODS = {"week": ("7 ngày tới", 7), "month": ("30 ngày tới", 30)}
ASSISTANT_QUESTIONS = {
    "free-this-week": "Tuần này có hoạt động nào hợp lịch tôi?",
    "drl-gap": "Tôi còn thiếu bao nhiêu ĐRL để đạt mục tiêu?",
    "recent-changes": "Kế hoạch nào vừa thay đổi?",
}
_TODAY = "today"


def _search_text(value: str) -> str:
    """Case-fold and remove Vietnamese diacritics for recommendation search."""
    decomposed = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _recommendation_url(request: Request, *, topic: str | None) -> str:
    """Change only the selected topic, preserving current query filters."""
    query = [(key, value) for key, value in request.query_params.multi_items() if key != "topic"]
    if topic:
        query.append(("topic", topic))
    return f"/recommendations?{urlencode(query)}" if query else "/recommendations"


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _profile_incomplete(profile: ProfileDTO) -> bool:
    return (
        not profile.onboarding_completed
        or profile.faculty_code is None
        or not profile.interest_tags
    )


def _category_names(db: Session) -> list[CategoryDTO]:
    get_active = getattr(drl_regulation, "get_active_regulation", None)
    if not callable(get_active):
        return []
    reg = get_active(db)
    if reg is None:
        return []
    return sorted(reg.categories, key=lambda c: c.position)


def _safe_summary(db: Session, user_id: UUID, term_id: UUID) -> ScoreSummary | None:
    try:
        return drl_service.get_score_summary(db, user_id, term_id)
    except ValidationError:
        return None


def _parse_date(raw: str | None) -> tuple[date | None, bool]:
    if not raw or not raw.strip():
        return None, True
    try:
        return date.fromisoformat(raw.strip()), True
    except ValueError:
        return None, False


def _parse_formats(values: list[str]) -> list[ActivityFormat]:
    parsed: list[ActivityFormat] = []
    for raw in values:
        try:
            fmt = ActivityFormat(raw)
        except ValueError:
            continue
        if fmt not in parsed:
            parsed.append(fmt)
    return parsed


@public_router.get("/", response_class=HTMLResponse, response_model=None)
def home_page(
    request: Request,
    user: CurrentUser | None = Depends(optional_user),
    db: Session = Depends(get_db),
) -> Response:
    """GET / — public landing when anonymous; onboarding redirect or student home when signed in."""
    if user is None:
        return templates.TemplateResponse(
            request,
            "legal/landing.html",
            {"show_regulation_footer": False},
        )

    profile = profile_service.get_profile(db, user.id)
    if not profile.onboarding_completed:
        return RedirectResponse("/onboarding", status_code=303)

    term = profile_service.resolve_term(db, user.id)
    summary = _safe_summary(db, user.id, term.id)
    now = timeutil.now()
    plans = tracker_service.list_participations(db, user.id, statuses=assistant.PLAN_STATUSES)
    next_plan = assistant.next_plan(db, plans, now)
    today_ctx = _today_context(db, user.id, now, plans)

    return templates.TemplateResponse(
        request,
        "recommendation/home.html",
        {
            "user": user,
            "term": term,
            "summary": summary,
            "next_plan": next_plan,
            "next_activity": next_plan.activity if next_plan is not None else None,
            "assistant_questions": ASSISTANT_QUESTIONS,
            **today_ctx,
        },
        headers={"Cache-Control": "private, no-store"},
    )


def _recent_changes(
    db: Session,
    user_id: UUID,
    now: datetime,
    plans: list[ParticipationDTO],
    *,
    limit: int | None = 3,
) -> list[notifications_service.DeliveredNotification]:
    return notifications_service.recent_activity_changes(
        db,
        user_id,
        [plan.activity.id for plan in plans],
        since=now - timedelta(days=7),
        until=now,
        limit=limit,
    )


def _today_context(
    db: Session, user_id: UUID, now: datetime, plans: list[ParticipationDTO]
) -> dict[str, object]:
    plans_by_activity = {plan.activity.id: plan for plan in plans}
    alerts: list[tuple[int, str, str, str]] = []
    for entry in _recent_changes(db, user_id, now, plans, limit=None):
        item = entry.notification
        review_url = notifications_service.plan_review_link(item)
        if item.read or not review_url:
            continue
        plan = plans_by_activity[item.activity_id]
        activity = plan.activity
        if activity.status == ActivityStatus.CANCELLED:
            reason = "Hoạt động đã hủy. Bạn có thể xem lại kế hoạch của mình."
            priority = 0
        elif activity.schedule_postponed:
            reason = "Hoạt động tạm hoãn và chưa có lịch mới."
            priority = 0
        elif plan.conflict and plan.conflict.status == ConflictStatus.CONFLICT:
            reason = "Lịch hiện tại trùng với khoảng bận của bạn."
            priority = 1
        else:
            reason = "Kiểm tra lịch hiện tại để xem thay đổi có ảnh hưởng đến kế hoạch của bạn."
            priority = 2
        alerts.append((priority, activity.title, reason, review_url))

    if alerts:
        _, title, reason, review_url = min(alerts, key=lambda alert: alert[0])
        return {
            "question": _TODAY,
            "attention": {"title": title, "reason": reason, "url": review_url},
        }

    last_day = timeutil.to_local(now).date() + timedelta(days=13)
    return {
        "question": _TODAY,
        "suggestions": assistant.suggestions(db, user_id, now, last_day, limit=1),
    }


@router.get("/assistant/{question}", response_class=HTMLResponse, response_model=None)
def quick_answer(
    request: Request,
    question: str,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
    window: Literal["week", "weekend"] = "week",
    drl: bool = False,
) -> Response:
    if not profile_service.get_profile(db, user.id).onboarding_completed:
        if _is_htmx(request):
            return Response(status_code=204, headers={"HX-Redirect": "/onboarding"})
        return RedirectResponse("/onboarding", status_code=303)

    context: dict[str, object] = {
        "user": user,
        "question": question,
        "title": ASSISTANT_QUESTIONS.get(question),
        "assistant_questions": ASSISTANT_QUESTIONS,
    }
    now = timeutil.now()
    if question == _TODAY:
        plans = tracker_service.list_participations(db, user.id, statuses=assistant.PLAN_STATUSES)
        context.update(_today_context(db, user.id, now, plans))
    elif question == "free-this-week":
        today = timeutil.to_local(now).date()
        sunday = today + timedelta(days=6 - today.weekday())
        first_day = max(today, sunday - timedelta(days=1)) if window == "weekend" else today
        context["suggestions"] = assistant.suggestions(
            db,
            user.id,
            now,
            sunday,
            limit=2,
            first_day=first_day,
            prioritize_drl=drl,
            show_alternatives=True,
        )
        context["week_from"] = first_day
        context["week_to"] = sunday
        context["window"] = window
        context["prioritize_drl"] = drl
    elif question == "drl-gap":
        term = profile_service.resolve_term(db, user.id)
        summary = _safe_summary(db, user.id, term.id)
        context["summary"] = summary
        context["term"] = term
        context["gap"] = (
            max(0.0, round(summary.target_total - summary.total_current, 2)) if summary else None
        )
        context["available_categories"] = (
            [
                category
                for category in summary.categories
                if category.potential_min < category.max_points
            ][:3]
            if summary
            else []
        )
    elif question == "recent-changes":
        plans = tracker_service.list_participations(db, user.id, statuses=assistant.PLAN_STATUSES)
        changes = _recent_changes(db, user.id, now, plans)
        activities = {plan.activity.id: plan.activity for plan in plans}
        context["changes"] = [
            (
                assistant.plan_change(
                    activities[entry.notification.activity_id], entry.notification
                ),
                entry,
                notifications_service.plan_review_link(entry.notification),
            )
            for entry in changes
            if entry.notification.activity_id in activities
        ]

    return templates.TemplateResponse(
        request,
        "recommendation/assistant_answer.html"
        if _is_htmx(request)
        else "recommendation/assistant_page.html",
        context,
        status_code=200 if question == _TODAY or question in ASSISTANT_QUESTIONS else 404,
        headers={"Cache-Control": "private, no-store", "Vary": "HX-Request"},
    )


_RECOMMENDATIONS_PAGE_SIZE = 20
_MAX_RECOMMENDATION_ITEMS = 200


@router.get("/recommendations", response_class=HTMLResponse)
def recommendations_page(
    request: Request,
    category_codes: list[str] = Query(default=[]),
    category_code: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    formats: list[str] = Query(default=[]),
    q: str = Query(default="", max_length=150),
    topic: str = Query(default=""),
    period: str = Query(default=""),
    campus: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /recommendations — filtered, ranked recommendations with explanations and warnings."""
    selected_categories = [c.strip() for c in category_codes if c.strip()]
    if category_code and category_code.strip() and category_code.strip() not in selected_categories:
        selected_categories.append(category_code.strip())

    parsed_from, from_ok = _parse_date(date_from)
    parsed_to, to_ok = _parse_date(date_to)
    parsed_formats = _parse_formats(formats)

    filter_error_vi: str | None = None
    if not from_ok or not to_ok:
        filter_error_vi = "Định dạng ngày không hợp lệ (dùng YYYY-MM-DD)."
    elif parsed_from is not None and parsed_to is not None and parsed_from > parsed_to:
        filter_error_vi = "Ngày bắt đầu không được sau ngày kết thúc."

    selected_topic = topic if topic in _TOPICS else ""
    selected_campus = campus if campus in _CAMPUS_CODES else ""
    selected_period = period if period in _PERIODS else ""
    search = _search_text(q.strip())
    topic_tags = _TOPICS[selected_topic][1] if selected_topic else set()
    filtered_by_card = bool(search or selected_campus or topic_tags)

    start, end = (parsed_from, parsed_to) if filter_error_vi is None else (None, None)
    if selected_period:
        today = timeutil.to_local(timeutil.now()).date()
        period_end = today + timedelta(days=_PERIODS[selected_period][1] - 1)
        start = max(start, today) if start else today
        end = min(end, period_end) if end else period_end

    filters = RecommendationFilters(
        category_codes=selected_categories,
        date_from=start,
        date_to=end,
        formats=parsed_formats,
        limit=_MAX_RECOMMENDATION_ITEMS,
    )
    profile = profile_service.get_profile(db, user.id)
    rec_list = service.get_recommendations(db, user.id, filters)
    items = rec_list.items if start is None or end is None or start <= end else []
    if filtered_by_card:
        items = [
            item
            for item in items
            if (not topic_tags or topic_tags.intersection(item.activity.tags))
            and (not selected_campus or item.activity.campus_code == selected_campus)
            and (
                not search
                or search
                in _search_text(
                    " ".join(
                        filter(
                            None,
                            (
                                item.activity.title,
                                item.activity.organizer,
                                item.activity.summary,
                            ),
                        )
                    )
                )
            )
        ]

    total_recommendations = len(items)
    total_rec_pages = max(
        1, (total_recommendations + _RECOMMENDATIONS_PAGE_SIZE - 1) // _RECOMMENDATIONS_PAGE_SIZE
    )
    current_page = min(page, total_rec_pages)
    start_idx = (current_page - 1) * _RECOMMENDATIONS_PAGE_SIZE
    items = items[start_idx : start_idx + _RECOMMENDATIONS_PAGE_SIZE]
    rec_pagination_params: dict[str, object] = {
        "q": q.strip() or None,
        "topic": selected_topic or None,
        "period": selected_period or None,
        "campus": selected_campus or None,
        "category_codes": selected_categories,
        "formats": [f.value for f in parsed_formats],
        "date_from": date_from or None,
        "date_to": date_to or None,
    }

    categories = _category_names(db)

    # Only fill blank cards. A conditional award is not a personal gain or a ranking input.
    missing_gain_ids = [item.activity.id for item in items if item.useful_gain.max <= 0]
    card_evaluations = (
        drl_service.get_current_evaluations(db, missing_gain_ids) if missing_gain_ids else {}
    )

    return templates.TemplateResponse(
        request,
        "recommendation/list.html",
        {
            "card_evaluations": card_evaluations,
            "recommendations": rec_list,
            "items": items,
            "total_recommendations": total_recommendations,
            "rec_pagination": {
                "total": total_recommendations,
                "page": current_page,
                "page_size": _RECOMMENDATIONS_PAGE_SIZE,
            },
            "rec_pagination_params": rec_pagination_params,
            "search_query": q.strip(),
            "selected_topic": selected_topic,
            "selected_period": selected_period,
            "selected_campus": selected_campus,
            "topic_links": [
                (value, label, _recommendation_url(request, topic=value))
                for value, label in [
                    ("", "Dành cho bạn"),
                    *((code, topic_data[0]) for code, topic_data in _TOPICS.items()),
                ]
            ],
            "period_options": [(value, data[0]) for value, data in _PERIODS.items()],
            "campus_options": [(code, campus_label(code)) for code in _CAMPUS_CODES],
            "return_to": _recommendation_url(request, topic=selected_topic),
            "profile": profile,
            "profile_incomplete": _profile_incomplete(profile),
            "categories": categories,
            "selected_categories": selected_categories,
            "selected_formats": [f.value for f in parsed_formats],
            "format_options": _FORMAT_LABELS,
            "date_from": date_from or "",
            "date_to": date_to or "",
            "filter_error_vi": filter_error_vi,
            "user_interest_tags": [t.value for t in profile.interest_tags],
            "bookmarks": {
                p.activity.id: p
                for p in tracker_service.list_participations(db, user.id)
                if not tracker_service.is_removed_bookmark(p)
            },
        },
    )


@router.post("/recommendations/hide", response_model=None)
def hide_recommendation(
    request: Request,
    activity_id: UUID = Form(...),
    next_path: str | None = Form(default=None, alias="next"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /recommendations/hide — hide one activity (HTMX removes card; non-HTMX redirects 303)."""
    service.hide_activity(db, user.id, activity_id)
    db.commit()
    if _is_htmx(request):
        return HTMLResponse("", status_code=200)
    return RedirectResponse(safe_next(next_path, "/recommendations"), status_code=303)


@router.post("/recommendations/not-interested", response_model=None)
def not_interested_tag(
    request: Request,
    tag: ActivityTag = Form(...),
    next_path: str | None = Form(default=None, alias="next"),
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    """POST /recommendations/not-interested — drop tag from interests and re-rank."""
    service.mark_not_interested(db, user.id, tag)
    db.commit()
    target = safe_next(next_path, "/recommendations")
    if _is_htmx(request):
        return Response(status_code=200, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


@router.get("/partials/for-me/{activity_id}", response_class=HTMLResponse)
def for_me_partial(
    request: Request,
    activity_id: UUID,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """GET /partials/for-me/{activity_id} — 'Dành cho bạn' fragment on activity detail."""
    item = service.explain_for_user(db, user.id, activity_id)
    if item is None:
        raise NotFoundError("Không tìm thấy hoạt động.")
    return templates.TemplateResponse(
        request,
        "components/for_me_box.html",
        {
            "item": item,
            "activity_id": activity_id,
        },
    )
