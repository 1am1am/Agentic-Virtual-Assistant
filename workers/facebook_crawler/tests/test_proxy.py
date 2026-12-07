"""Unit tests cho proxy.py: parse, mask log, xoay vong theo chu ky va rotate URL."""

from __future__ import annotations

import http.server
import threading

import pytest
from proxy import (
    check_proxy_alive,
    load_proxy_config,
    mask_proxy_url,
    read_proxy_file,
    select_proxy_for_cycle,
    to_playwright_proxy,
    trigger_ip_rotation,
)


def test_to_playwright_proxy_parses_auth_and_schemes():
    assert to_playwright_proxy("http://user1:p%40ss@1.2.3.4:8080") == {
        "server": "http://1.2.3.4:8080",
        "username": "user1",
        "password": "p@ss",
    }
    assert to_playwright_proxy("socks5://127.0.0.1:1080") == {
        "server": "socks5://127.0.0.1:1080",
    }


def test_to_playwright_proxy_rejects_invalid_scheme():
    with pytest.raises(ValueError):
        to_playwright_proxy("ftp://1.2.3.4:21")


def test_mask_proxy_url_hides_credentials():
    assert mask_proxy_url("http://alice:s3cr3t@10.0.0.1:3128") == "http://***:***@10.0.0.1:3128"
    assert mask_proxy_url("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"


def test_read_proxy_file_ignores_comments_and_blanks(tmp_path):
    p = tmp_path / "proxies.txt"
    p.write_text(
        "# comment\n\nhttp://1.1.1.1:8000\n  socks5://127.0.0.1:1080  \n", encoding="utf-8"
    )
    assert read_proxy_file(p) == ["http://1.1.1.1:8000", "socks5://127.0.0.1:1080"]


def test_load_proxy_config_combines_and_deduplicates(tmp_path, monkeypatch):
    proxies_file = tmp_path / "proxies.txt"
    proxies_file.write_text("http://p2:8000\nhttp://p1:8000\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"CRAWLER_PROXY_URL=http://p1:8000\n"
        f"CRAWLER_PROXIES=http://p3:8000;http://p2:8000\n"
        f"CRAWLER_PROXY_FILE={proxies_file}\n"
        f"CRAWLER_PROXY_ROTATE_URL=http://127.0.0.1:9999/rotate\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("CRAWLER_PROXY_URL", raising=False)
    monkeypatch.delenv("CRAWLER_PROXIES", raising=False)
    monkeypatch.delenv("CRAWLER_PROXY_FILE", raising=False)
    monkeypatch.delenv("CRAWLER_PROXY_ROTATE_URL", raising=False)

    cfg = load_proxy_config(env_file)
    assert cfg.proxies == ["http://p1:8000", "http://p3:8000", "http://p2:8000"]
    assert cfg.rotate_url == "http://127.0.0.1:9999/rotate"


def test_select_proxy_for_cycle_rotates_round_robin(tmp_path):
    state = tmp_path / "output" / "_proxy_state.json"
    pool = ["http://p1:8000", "http://p2:8000", "http://p3:8000"]

    assert select_proxy_for_cycle(pool, state) == "http://p1:8000"
    assert select_proxy_for_cycle(pool, state) == "http://p2:8000"
    assert select_proxy_for_cycle(pool, state) == "http://p3:8000"
    assert select_proxy_for_cycle(pool, state) == "http://p1:8000"
    assert select_proxy_for_cycle([], state) is None


def test_trigger_ip_rotation_hits_local_endpoint():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"rotated")

        def log_message(self, *_args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        ok, detail = trigger_ip_rotation(f"http://127.0.0.1:{srv.server_address[1]}/rotate")
        assert ok is True
        assert "HTTP 200" in detail
    finally:
        srv.shutdown()
        srv.server_close()


def test_load_proxy_config_reads_fallback_direct(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("CRAWLER_PROXY_FALLBACK_DIRECT=true\n", encoding="utf-8")
    monkeypatch.delenv("CRAWLER_PROXY_FALLBACK_DIRECT", raising=False)
    assert load_proxy_config(env_file).fallback_direct is True


def test_check_proxy_alive_detects_unreachable_proxy():
    ok, reason = check_proxy_alive("http://127.0.0.1:1", timeout=1.0)
    assert ok is False
    assert reason
