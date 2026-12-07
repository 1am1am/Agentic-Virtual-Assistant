"""Unit tests cho chan video/font va phat hien trang chan Facebook trong scrape_page_posts.py."""

from __future__ import annotations

from types import SimpleNamespace

from scrape_page_posts import handle_resource_route, is_fb_blocked


class _FakeRoute:
    def __init__(self, resource_type: str) -> None:
        self.request = SimpleNamespace(resource_type=resource_type)
        self.aborted = False
        self.continued = False

    def abort(self) -> None:
        self.aborted = True

    def continue_(self) -> None:
        self.continued = True


def test_handle_resource_route_blocks_media_and_font_only():
    for rtype in ("media", "font"):
        r = _FakeRoute(rtype)
        handle_resource_route(r)
        assert r.aborted is True
        assert r.continued is False

    for rtype in ("document", "script", "xhr", "fetch", "image", "stylesheet"):
        r = _FakeRoute(rtype)
        handle_resource_route(r)
        assert r.aborted is False
        assert r.continued is True


def test_is_fb_blocked_detects_login_and_checkpoint():
    assert is_fb_blocked("https://www.facebook.com/login/?next=...") is True
    assert is_fb_blocked("https://www.facebook.com/checkpoint/123") is True
    assert is_fb_blocked("https://www.facebook.com/two_step_verification/") is True
    assert is_fb_blocked("https://www.facebook.com/sab.ctda") is False
