"""payload.py: id tu link, anh <= 2000 px JPEG, toi da 4 anh, tong <= 4 MB, meta dung hop dong."""

import hashlib
import io
import os

import pytest
from payload import (
    MAX_IMAGES,
    MAX_SIDE,
    build_payload,
    fit_images,
    page_id_from_url,
    post_id_from_permalink,
    prepare_image,
)
from PIL import Image

CONTRACT_KEYS = [
    "source",
    "page_id",
    "page_name",
    "post_id",
    "post_url",
    "posted_at",
    "text",
    "images",
    "crawled_at",
]


def png(w: int, h: int, color: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, format="PNG")
    return out.getvalue()


def noisy_jpeg(w: int, h: int) -> bytes:
    """Anh nhieu ngau nhien: kho nen, de ep vuot gioi han dung luong."""
    img = Image.frombytes("RGB", (w, h), os.urandom(w * h * 3))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95)
    return out.getvalue()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.facebook.com/photo/?fbid=1&set=pcb.122157095847123302", "122157095847123302"),
        ("https://www.facebook.com/photo/?fbid=777&set=a.1211", "777"),
        ("https://www.facebook.com/permalink.php?story_fbid=55&id=9", "55"),
        ("https://www.facebook.com/sab.ctda/posts/pfbid02xyz", "pfbid02xyz"),
        ("https://www.facebook.com/sab.ctda/videos/123/", "123"),
        ("https://www.facebook.com/sab.ctda", None),
        ("https://evil.io/posts/1", None),
        ("", None),
    ],
)
def test_post_id_from_permalink(url, expected):
    assert post_id_from_permalink(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.facebook.com/profile.php?id=61583699079021", "61583699079021"),
        ("https://www.facebook.com/sab.ctda", "sab.ctda"),
        ("https://m.facebook.com/sab.ctda/posts/1", "sab.ctda"),
    ],
)
def test_page_id_from_url(url, expected):
    assert page_id_from_url(url) == expected


@pytest.mark.parametrize(
    "url", ["https://facebook.com.evil.io/x", "https://www.facebook.com/profile.php", ""]
)
def test_page_id_rejects_bad_urls(url):
    with pytest.raises(ValueError):
        page_id_from_url(url)


def test_prepare_image_shrinks_to_max_side_and_outputs_jpeg():
    data = prepare_image(png(4000, 1000))
    with Image.open(io.BytesIO(data)) as img:
        assert img.format == "JPEG"
        assert max(img.size) == MAX_SIDE


@pytest.mark.parametrize("raw", [png(100, 900), b"not an image", b""])
def test_prepare_image_drops_tiny_or_broken(raw):
    assert prepare_image(raw) is None


def test_fit_images_keeps_at_most_four():
    kept, notes = fit_images([png(800, 600)] * 6)
    assert len(kept) == MAX_IMAGES
    assert any("4/6" in n for n in notes)


def test_fit_images_respects_budget():
    raws = [noisy_jpeg(1800, 1800) for _ in range(4)]
    kept, notes = fit_images(raws, budget=1_500_000)
    assert sum(map(len, kept)) <= 1_500_000
    assert notes


def test_build_payload_matches_contract():
    post = {
        "id": "eb33f79676b7",
        "permalink": "http://www.facebook.com/photo/?fbid=1&set=pcb.99",
        "text": "  Ngày 14/12 tại I.34  ",
        "time_label": "Không có mô tả ảnh.",
    }
    p = build_payload(
        post,
        {"name": "Đoàn khoa"},
        "https://www.facebook.com/profile.php?id=615",
        [png(800, 600), b"broken"],
        "2026-12-05T15:00:00+07:00",
    )
    assert list(p.meta) == CONTRACT_KEYS
    assert p.meta["source"] == "facebook"
    assert p.meta["page_id"] == "615"
    assert p.meta["post_id"] == "99"
    assert p.meta["post_url"] == "https://www.facebook.com/photo/?fbid=1&set=pcb.99"
    assert p.meta["posted_at"] is None
    assert p.meta["text"] == "Ngày 14/12 tại I.34"
    assert p.key == "facebook:99"
    assert len(p.images) == 1
    img = p.images[0]
    assert p.meta["images"] == [
        {"part": "image0", "sha256": hashlib.sha256(img.data).hexdigest(), "mime": "image/jpeg"}
    ]


def test_build_payload_falls_back_to_scraper_id_without_permalink():
    p = build_payload(
        {"id": "abc123", "permalink": None, "text": "x"},
        {},
        "https://www.facebook.com/sab.ctda",
        [],
        "t",
    )
    assert p.meta["post_id"] == "h_abc123"
    assert p.meta["post_url"] is None
    assert p.meta["page_name"] is None
    assert p.meta["images"] == []
