"""Quan ly proxy va doi IP theo chu ky crawl cho crawler Facebook.

Ho tro:
- Mot rotating proxy URL (`CRAWLER_PROXY_URL`) hoac danh sach proxy (`CRAWLER_PROXIES`, `proxies.txt`).
- Xoay vong round-robin giua cac chu ky crawl (`output/_proxy_state.json`), giu nguyen 1 IP cho ca chu ky.
- Goi `CRAWLER_PROXY_ROTATE_URL` (neu co, vi du proxy 4G) truoc khi mo trinh duyet.
- Che thong tin dang nhap (`user:pass`) khi ghi log.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from settings import ENV_FILE, ROOT, read_env_file

DEFAULT_PROXY_FILE = ROOT / "proxies.txt"
PROXY_STATE_FILE = ROOT / "output" / "_proxy_state.json"


@dataclass(frozen=True)
class ProxyConfig:
    proxies: list[str]
    rotate_url: str = ""
    fallback_direct: bool = False


def _parse_bool(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes", "on")


def read_proxy_file(path: Path) -> list[str]:
    """Doc danh sach proxy tu file; bo dong trong va dong bat dau bang #."""
    if not path.exists():
        return []
    items: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        items.append(line)
    return items


def load_proxy_config(env_file: Path = ENV_FILE) -> ProxyConfig:
    """Doc cau hinh proxy tu bien moi truong va .env (bien moi truong uu tien hon)."""
    file_values = read_env_file(env_file)

    def get(name: str) -> str:
        return (os.environ.get(name) or file_values.get(name, "")).strip()

    raw_items: list[str] = []
    single = get("CRAWLER_PROXY_URL")
    if single:
        raw_items.append(single)

    multi = get("CRAWLER_PROXIES")
    if multi:
        for part in multi.replace(";", ",").split(","):
            item = part.strip()
            if item:
                raw_items.append(item)

    proxy_file_raw = get("CRAWLER_PROXY_FILE")
    proxy_file = Path(proxy_file_raw) if proxy_file_raw else DEFAULT_PROXY_FILE
    if not proxy_file.is_absolute():
        proxy_file = ROOT / proxy_file
    raw_items.extend(read_proxy_file(proxy_file))

    deduped = list(dict.fromkeys(raw_items))
    return ProxyConfig(
        proxies=deduped,
        rotate_url=get("CRAWLER_PROXY_ROTATE_URL"),
        fallback_direct=_parse_bool(get("CRAWLER_PROXY_FALLBACK_DIRECT")),
    )


def to_playwright_proxy(proxy_url: str) -> dict[str, str]:
    """Chuyen URL proxy (`http://user:pass@host:port` / `socks5://...`) sang dict cua Playwright."""
    u = urlparse((proxy_url or "").strip())
    if u.scheme not in ("http", "https", "socks5") or not u.hostname:
        raise ValueError(f"Proxy URL khong hop le: {mask_proxy_url(proxy_url)!r}")
    port = f":{u.port}" if u.port else ""
    server = f"{u.scheme}://{u.hostname}{port}"
    cfg: dict[str, str] = {"server": server}
    if u.username is not None:
        cfg["username"] = unquote(u.username)
    if u.password is not None:
        cfg["password"] = unquote(u.password)
    return cfg


def mask_proxy_url(proxy_url: str) -> str:
    """Che username/password khi in proxy ra log."""
    raw = (proxy_url or "").strip()
    if not raw:
        return ""
    u = urlparse(raw)
    if not u.hostname:
        return "<invalid-proxy>"
    port = f":{u.port}" if u.port else ""
    auth = "***:***@" if (u.username is not None or u.password is not None) else ""
    return f"{u.scheme}://{auth}{u.hostname}{port}"


def select_proxy_for_cycle(
    proxies: list[str],
    state_path: Path = PROXY_STATE_FILE,
) -> str | None:
    """Chon proxy ke tiep theo vong tron (round-robin) cho chu ky crawl moi."""
    if not proxies:
        return None
    last_index = -1
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("last_index"), int):
            last_index = data["last_index"]
    except (OSError, ValueError):
        pass

    idx = (last_index + 1) % len(proxies)
    chosen = proxies[idx]

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"last_index": idx, "proxy": mask_proxy_url(chosen)}, indent=2),
        encoding="utf-8",
    )
    tmp.replace(state_path)
    return chosen


def trigger_ip_rotation(rotate_url: str, timeout: float = 15.0) -> tuple[bool, str]:
    """Goi webhook/API doi IP (vi du proxy 4G) truoc khi bat dau chu ky crawl."""
    url = (rotate_url or "").strip()
    if not url:
        return False, "empty rotate_url"
    req = urllib.request.Request(
        url, method="GET", headers={"User-Agent": "campusquest-crawler/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(200).decode("utf-8", errors="replace").strip()
            return 200 <= resp.status < 300, f"HTTP {resp.status}" + (f" ({body})" if body else "")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)


def check_proxy_alive(
    proxy_url: str,
    probe_url: str = "https://www.facebook.com/favicon.ico",
    timeout: float = 10.0,
) -> tuple[bool, str]:
    """Kiem tra nhanh proxy co ket noi duoc truoc khi mo trinh duyet."""
    u = urlparse((proxy_url or "").strip())
    if u.scheme not in ("http", "https", "socks5") or not u.hostname:
        return False, f"Proxy URL khong hop le: {mask_proxy_url(proxy_url)!r}"
    if u.scheme == "socks5":
        port = u.port or 1080
        try:
            with socket.create_connection((u.hostname, port), timeout=timeout):
                return True, f"TCP {u.hostname}:{port} OK"
        except OSError as exc:
            return False, str(exc)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    req = urllib.request.Request(
        probe_url, method="HEAD", headers={"User-Agent": "campusquest-crawler/1.0"}
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status < 500, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        if exc.code < 500 and exc.code != 407:
            return True, f"HTTP {exc.code}"
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)
