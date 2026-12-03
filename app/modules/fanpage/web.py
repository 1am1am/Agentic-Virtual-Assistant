"""/fanpages: nhap link fanpage -> gui sang bot cao; xem tien do, logo Page va bai da cao.

Owner: nhom bot cao | Layer: L5 (edge) | Status: thu nghiem
Routes:
  GET  /fanpages                      form nhap fanpage + danh sach trang da cao + job gan day
  POST /fanpages                      giao viec cao cho bot (app/api_server.py)
  GET  /partials/fanpage-live         phan job + trang (HTMX tu lam moi khi co job dang chay)
  GET  /fanpages/files/{path}         chuyen tiep ANH tu bot (API key giu o server, khong lo ra trinh duyet)
  GET  /fanpages/{slug}               bai dang cua mot trang, moi bai co nut "Gui thong bao nay"
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.templating import templates
from app.modules.fanpage import client

router = APIRouter(tags=["fanpage"])

ACTIVE = ("queued", "running")


def _live_context() -> dict[str, Any]:
    """Job gan day + cac trang da cao; loi ket noi bot thanh `error_vi` thay vi vo trang."""
    try:
        jobs = client.list_jobs()
        pages = client.list_pages()
        error_vi = None
    except client.ScraperUnavailableError as exc:
        jobs, pages, error_vi = [], [], exc.message_vi
    return {
        "jobs": jobs,
        "pages": sorted(pages, key=lambda p: p.get("updated_at") or "", reverse=True),
        "has_active": any(j.get("status") in ACTIVE for j in jobs),
        "live_error_vi": error_vi,
    }


def _index(
    request: Request,
    *,
    form_url: str = "",
    form_max: int = 20,
    error_vi: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "fanpage/index.html",
        {
            "form_url": form_url,
            "form_max": form_max,
            "error_message_vi": error_vi,
            **_live_context(),
        },
        status_code=status_code,
    )


@router.get("/fanpages", response_class=HTMLResponse)
def get_fanpages(request: Request) -> HTMLResponse:
    return _index(request)


@router.post("/fanpages")
def post_fanpage(
    request: Request, url: str = Form(default=""), max_posts: str = Form(default="20")
) -> Response:
    url = url.strip()
    try:
        n = max(1, min(int(max_posts), client.MAX_POSTS_LIMIT))
    except ValueError:
        n = 20
    if not client.is_facebook_url(url):
        return _index(
            request,
            form_url=url,
            form_max=n,
            status_code=422,
            error_vi="Hãy nhập link fanpage Facebook, ví dụ https://www.facebook.com/sab.ctda",
        )
    try:
        job = client.submit_job(url, n)
    except client.ScraperUnavailableError as exc:
        return _index(request, form_url=url, form_max=n, error_vi=exc.message_vi, status_code=422)
    if job.get("error"):
        return _index(request, form_url=url, form_max=n, error_vi=job["error"], status_code=422)
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": "/fanpages"})
    return RedirectResponse(url="/fanpages", status_code=303)


@router.get("/partials/fanpage-live", response_class=HTMLResponse)
def get_fanpage_live(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "fanpage/_live.html", _live_context())


@router.get("/fanpages/files/{rel:path}")
def get_fanpage_file(rel: str) -> Response:
    """Chi chuyen tiep anh (image/*): HTML cao ve la noi dung khong tin cay, khong phuc vu tu origin nay."""
    try:
        content, ctype = client.fetch_file(rel)
    except client.ScraperUnavailableError:
        return Response(status_code=404)
    if not ctype.startswith("image/"):
        return Response(status_code=404)
    return Response(
        content=content,
        media_type=ctype,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


def _clean_posts(slug: str, posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Noi dung cao ve la du lieu khong tin cay: chi giu link facebook.com, anh di qua proxy cua app."""
    out = []
    for p in posts:
        images = [
            f"{slug}/{img['file']}"
            for img in p.get("images", [])
            if img.get("file") and client.is_safe_file_path(f"{slug}/{img['file']}")
        ]
        permalink = p.get("permalink")
        out.append(
            {
                "author": p.get("author"),
                "time_label": p.get("time_label"),
                "text": p.get("text") or "",
                "permalink": permalink if permalink and client.is_facebook_url(permalink) else None,
                "images": images,
            }
        )
    return out


@router.get("/fanpages/{slug}", response_class=HTMLResponse)
def get_fanpage_posts(request: Request, slug: str) -> HTMLResponse:
    try:
        data = client.page_posts(slug)
        error_vi = None
    except client.ScraperUnavailableError as exc:
        data, error_vi = {"page": slug, "posts": []}, exc.message_vi
    return templates.TemplateResponse(
        request,
        "fanpage/page.html",
        {
            "slug": slug,
            "name": data.get("name") or slug,
            "page_url": data.get("url")
            if data.get("url") and client.is_facebook_url(data["url"])
            else None,
            "avatar_file": data.get("avatar_file"),
            "posts": _clean_posts(slug, data.get("posts", [])),
            "error_message_vi": error_vi,
        },
        status_code=200 if error_vi is None else 404,
    )
