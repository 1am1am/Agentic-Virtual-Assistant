"""Dung payload gui CampusQuest theo hop dong Planning 05, Plan 4B (muc 2-4).

Owner: nguoi lam crawler (M3)
- `meta` dung mau: source, page_id, page_name, post_id, post_url, posted_at, text, images, crawled_at.
- Anh: thu nho canh dai <= 2000 px, JPEG, toi da 4 anh, tong <= ~4 MB moi request.
Ham thuan, khong goi mang; Pillow la dependency rieng cua worker (requirements.txt).
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageOps, UnidentifiedImageError

SOURCE = "facebook"
MAX_IMAGES = 4
MAX_BODY_BYTES = 4_000_000  # tong body 1 request (Vercel gioi han 4,5 MB)
META_RESERVE_BYTES = 64_000  # cho phan meta JSON va header multipart
MAX_SIDE = 2000
MIN_SIDE = 200  # nho hon: icon, emoji, avatar -> bo
JPEG_QUALITIES = (85, 70, 55)


@dataclass(frozen=True)
class ImagePart:
    name: str
    data: bytes
    sha256: str
    mime: str = "image/jpeg"


@dataclass(frozen=True)
class Payload:
    meta: dict[str, Any]
    images: list[ImagePart]
    notes: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.meta['source']}:{self.meta['post_id']}"


def is_facebook_url(url: str) -> bool:
    """>>> is_facebook_url("https://m.facebook.com/x"), is_facebook_url("https://facebook.com.evil.io")
    (True, False)
    """
    try:
        u = urlparse(url or "")
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (
        host == "facebook.com" or host.endswith(".facebook.com")
    )


def page_id_from_url(url: str) -> str:
    """So id cua profile.php?id=..., hoac ten trang trong duong dan.

    >>> page_id_from_url("https://www.facebook.com/profile.php?id=615836")
    '615836'
    >>> page_id_from_url("https://www.facebook.com/sab.ctda/")
    'sab.ctda'
    """
    if not is_facebook_url(url):
        raise ValueError(f"khong phai link facebook: {url!r}")
    u = urlparse(url)
    ids = parse_qs(u.query).get("id")
    if ids and ids[0].isdigit():
        return ids[0]
    parts = [p for p in u.path.split("/") if p]
    if not parts or parts[0] == "profile.php":
        raise ValueError(f"khong lay duoc page_id tu {url!r}")
    return parts[0]


def post_id_from_permalink(url: str) -> str | None:
    """Id bai dang tu permalink; None neu khong doc duoc.

    Uu tien: set=pcb.<id> (anh trong bai), story_fbid, /posts|videos|reel/<id>, fbid.

    >>> post_id_from_permalink("https://www.facebook.com/photo/?fbid=11&set=pcb.22")
    '22'
    >>> post_id_from_permalink("https://www.facebook.com/photo/?fbid=11&set=a.33")
    '11'
    >>> post_id_from_permalink("https://www.facebook.com/sab.ctda/posts/pfbid0Ab")
    'pfbid0Ab'
    """
    if not is_facebook_url(url):
        return None
    u = urlparse(url)
    q = parse_qs(u.query)
    for value in q.get("set", []):
        if value.startswith("pcb.") and value[4:]:
            return value[4:]
    if q.get("story_fbid"):
        return q["story_fbid"][0]
    parts = [p for p in u.path.split("/") if p]
    for i, part in enumerate(parts[:-1]):
        if part in ("posts", "videos", "reel"):
            return parts[i + 1]
    if q.get("fbid"):
        return q["fbid"][0]
    return None


def normalize_post_url(url: str | None) -> str | None:
    """Ep https; link khong phai facebook.com thi bo.

    >>> normalize_post_url("http://www.facebook.com/a/posts/1")
    'https://www.facebook.com/a/posts/1'
    >>> normalize_post_url("https://evil.io/x") is None
    True
    """
    if not url or not is_facebook_url(url):
        return None
    return urlparse(url)._replace(scheme="https").geturl()


def prepare_image(raw: bytes, quality: int = JPEG_QUALITIES[0]) -> bytes | None:
    """Xoay theo EXIF, thu nho canh dai <= MAX_SIDE, luu JPEG. None neu hong hoac qua nho."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img = ImageOps.exif_transpose(img)
            if min(img.size) < MIN_SIDE:
                return None
            img = img.convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return None


def fit_images(
    raws: list[bytes], budget: int = MAX_BODY_BYTES - META_RESERVE_BYTES
) -> tuple[list[bytes], list[str]]:
    """Chon toi da MAX_IMAGES anh doc duoc, ha chat luong roi bo anh cuoi cho toi khi vua `budget`."""
    notes: list[str] = []
    usable = [r for r in raws if prepare_image(r) is not None]
    if len(usable) < len(raws):
        notes.append(f"bo {len(raws) - len(usable)} anh hong hoac nho hon {MIN_SIDE}px")
    if len(usable) > MAX_IMAGES:
        notes.append(f"chi gui {MAX_IMAGES}/{len(usable)} anh")
        usable = usable[:MAX_IMAGES]
    prepared: list[bytes] = []
    for quality in JPEG_QUALITIES:
        prepared = [p for p in (prepare_image(r, quality) for r in usable) if p]
        if sum(map(len, prepared)) <= budget:
            if quality != JPEG_QUALITIES[0]:
                notes.append(f"nen JPEG chat luong {quality} de vua gioi han")
            return prepared, notes
    while prepared and sum(map(len, prepared)) > budget:
        prepared.pop()
        notes.append("bo bot anh cuoi de vua gioi han 4 MB")
    return prepared, notes


def build_payload(
    post: dict[str, Any],
    page: dict[str, Any],
    page_url: str,
    image_bytes: list[bytes],
    crawled_at: str,
) -> Payload:
    """Mot bai cao ve (posts.json) -> payload dung hop dong.

    `posted_at` luon None: scraper chua doc duoc gio dang dang tin cay (time_label hay sai).
    Khong co permalink doc duoc thi post_id = "h_" + id ma scraper tinh tu noi dung bai.
    """
    post_id = post_id_from_permalink(post.get("permalink") or "") or f"h_{post['id']}"
    images, notes = fit_images(image_bytes)
    parts = [
        ImagePart(name=f"image{i}", data=data, sha256=hashlib.sha256(data).hexdigest())
        for i, data in enumerate(images)
    ]
    meta = {
        "source": SOURCE,
        "page_id": page_id_from_url(page_url),
        "page_name": page.get("name") or None,
        "post_id": post_id,
        "post_url": normalize_post_url(post.get("permalink")),
        "posted_at": None,
        "text": (post.get("text") or "").strip(),
        "images": [{"part": p.name, "sha256": p.sha256, "mime": p.mime} for p in parts],
        "crawled_at": crawled_at,
    }
    return Payload(meta=meta, images=parts, notes=notes)
