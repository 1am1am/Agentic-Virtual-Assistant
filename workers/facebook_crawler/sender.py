"""Gui payload len CampusQuest: multipart/form-data, ky HMAC-SHA256 tren toan bo body.

Owner: nguoi lam crawler (M3) | Hop dong: Planning 05, Plan 4B muc 3a, 5
- Header `X-Signature: sha256=<hex>` (dinh dang can M9 xac nhan).
- 2xx = xong (200 cho bai da gui truoc do: idempotent theo (source, post_id)).
- 5xx, 429, loi mang: thu lai; 4xx khac: loi vinh vien, khong thu lai.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from payload import MAX_BODY_BYTES, ImagePart, Payload

SIGNATURE_HEADER = "X-Signature"
USER_AGENT = "CampusQuestFacebookCrawler/1.0 (university course project)"
# host.docker.internal: may chu cua container (app chay tren cung may voi crawler Docker).
# app: container app cua docker-compose.prod.yml, goi qua mang noi bo Docker tren VPS
# (docker-compose.vps.yml); khong di ra Internet nen http khong lo du lieu.
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "host.docker.internal", "app")


class SendError(Exception):
    """Gui that bai, co the thu lai sau."""


class PermanentSendError(SendError):
    """Server tu choi (4xx khac 429) hoac payload sai: thu lai cung vo ich."""


def sign(body: bytes, secret: str) -> str:
    """>>> sign(b"abc", "k")[:7]
    'sha256='
    """
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify(body: bytes, secret: str, header: str | None) -> bool:
    """>>> verify(b"abc", "k", sign(b"abc", "k")), verify(b"abd", "k", sign(b"abc", "k"))
    (True, False)
    """
    return bool(secret) and hmac.compare_digest(sign(body, secret), header or "")


def check_endpoint(url: str) -> None:
    """Chi https, hoac http toi chinh may nay (fake_receiver, app chay local, may chu cua Docker)."""
    u = urlparse(url or "")
    if u.scheme == "https" and u.hostname:
        return
    if u.scheme == "http" and u.hostname in LOCAL_HOSTS:
        return
    raise PermanentSendError(
        f"INGEST_WEBHOOK_URL phai la https, hoac http toi may nay / container app: {url!r}"
    )


def encode_multipart(
    meta: dict[str, Any], images: list[ImagePart], boundary: str | None = None
) -> tuple[bytes, str]:
    """Phan `meta` (JSON) roi `image0..3`; tra ve (body, content-type)."""
    boundary = boundary or "cq-" + secrets.token_hex(16)
    dash = f"--{boundary}".encode()
    chunks = [
        dash,
        b'Content-Disposition: form-data; name="meta"',
        b"Content-Type: application/json; charset=utf-8",
        b"",
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
    ]
    for img in images:
        chunks += [
            dash,
            f'Content-Disposition: form-data; name="{img.name}"; filename="{img.name}.jpg"'.encode(),
            f"Content-Type: {img.mime}".encode(),
            b"",
            img.data,
        ]
    chunks += [dash + b"--", b""]
    return b"\r\n".join(chunks), f"multipart/form-data; boundary={boundary}"


def send(
    payload: Payload,
    url: str,
    secret: str,
    *,
    attempts: int = 3,
    timeout: float = 60,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> int:
    """Gui 1 bai; tra ve ma HTTP 2xx. Loi -> SendError / PermanentSendError."""
    if not secret:
        raise PermanentSendError("Chua dat INGEST_WEBHOOK_SECRET.")
    check_endpoint(url)
    body, content_type = encode_multipart(payload.meta, payload.images)
    if len(body) > MAX_BODY_BYTES:
        raise PermanentSendError(f"body {len(body)} byte vuot {MAX_BODY_BYTES}")
    headers = {
        "Content-Type": content_type,
        SIGNATURE_HEADER: sign(body, secret),
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    last = "khong ro"
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        try:
            with opener(req, timeout=timeout) as resp:
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:200].decode("utf-8", "replace")
            if exc.code != 429 and exc.code < 500:
                raise PermanentSendError(f"HTTP {exc.code}: {detail}") from None
            last = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = type(exc).__name__
        if attempt < attempts:
            sleep(2**attempt)
    raise SendError(f"gui that bai sau {attempts} lan ({last})")
