"""Plan 4B: pure checks of a pushed Facebook post (signature, multipart, meta, images, queue config).

Owner: M9 | Layer: test
No database and no LLM. The request bodies are built like `workers/facebook_crawler/sender.py`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.modules.ingestion import facebook as fb

JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 40 + b"\r\n--not-a-boundary\r\n\r\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SECRET = "s" * 48


def image_ref(part: str, data: bytes, mime: str = "image/jpeg") -> dict[str, str]:
    return {"part": part, "sha256": hashlib.sha256(data).hexdigest(), "mime": mime}


def make_meta(**overrides: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "source": "facebook",
        "page_id": "sab.ctda",
        "page_name": "Ban Sinh viên",
        "post_id": "pfbid0Ab",
        "post_url": "https://www.facebook.com/sab.ctda/posts/pfbid0Ab",
        "posted_at": "2026-12-03T08:00:00+07:00",
        "text": "Thông báo Ngày hội việc làm",
        "images": [image_ref("image0", JPEG)],
        "crawled_at": "2026-12-03T09:00:00+07:00",
    }
    meta.update(overrides)
    return meta


def encode(meta: dict[str, Any], images: dict[str, bytes]) -> tuple[bytes, str]:
    """Same layout as the crawler's `encode_multipart`."""
    dash = b"--cq-test-boundary"
    chunks = [
        dash,
        b'Content-Disposition: form-data; name="meta"',
        b"Content-Type: application/json; charset=utf-8",
        b"",
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
    ]
    for name, data in images.items():
        chunks += [
            dash,
            f'Content-Disposition: form-data; name="{name}"; filename="{name}.jpg"'.encode(),
            b"Content-Type: image/jpeg",
            b"",
            data,
        ]
    chunks += [dash + b"--", b""]
    return b"\r\n".join(chunks), "multipart/form-data; boundary=cq-test-boundary"


def reason(content_type: str, body: bytes) -> tuple[int, str]:
    with pytest.raises(fb.IngestRejectedError) as info:
        fb.parse_push(content_type, body)
    return info.value.status_code, info.value.reason


def test_a_crawler_body_round_trips_text_and_image_bytes() -> None:
    second = b"\xff\xd8\xff\xdb" + b"\r\n" * 100
    meta = make_meta(images=[image_ref("image0", JPEG), image_ref("image1", second)])
    body, content_type = encode(meta, {"image0": JPEG, "image1": second})
    post = fb.parse_push(content_type, body)
    assert post.meta.post_id == "pfbid0Ab" and post.meta.page_id == "sab.ctda"
    assert [i.data for i in post.images] == [JPEG, second]
    assert [(i.position, i.mime) for i in post.images] == [(0, "image/jpeg"), (1, "image/jpeg")]


def test_signature_is_the_crawler_format_and_constant_time_compared() -> None:
    body, _ = encode(make_meta(), {"image0": JPEG})
    header = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert fb.verify_signature(body, header, SECRET)
    assert not fb.verify_signature(body + b" ", header, SECRET)
    assert not fb.verify_signature(body, header.removeprefix("sha256="), SECRET)
    assert not fb.verify_signature(body, None, SECRET)
    assert not fb.verify_signature(body, fb.sign_body(body, ""), "")  # no secret = never valid


@pytest.mark.parametrize(
    ("meta", "images", "expected"),
    [
        (make_meta(images=[image_ref("image0", b"other")]), {"image0": JPEG}, "sha256 mismatch"),
        (make_meta(), {}, "missing part image0"),
        (make_meta(images=[]), {"image0": JPEG}, "unexpected parts: image0"),
        (make_meta(images=[image_ref("image0", PNG)]), {"image0": PNG}, "not a image/jpeg"),
        (make_meta(post_url="https://facebook.com.evil.io/x"), {"image0": JPEG}, "post_url"),
        (make_meta(posted_at="2026-12-03T08:00:00"), {"image0": JPEG}, "posted_at"),
        (make_meta(extra_key=1), {"image0": JPEG}, "extra_key"),
        (make_meta(source="zalo"), {"image0": JPEG}, "source"),
        (make_meta(text="", images=[]), {}, "invalid meta"),
        (
            make_meta(images=[image_ref("image0", JPEG)] * 2),
            {"image0": JPEG},
            "invalid meta",
        ),
    ],
)
def test_bodies_that_break_the_contract_are_400(
    meta: dict[str, Any], images: dict[str, bytes], expected: str
) -> None:
    body, content_type = encode(meta, images)
    status, why = reason(content_type, body)
    assert status == 400 and expected in why


def test_size_type_and_garbage_are_refused() -> None:
    body, content_type = encode(make_meta(), {"image0": JPEG})
    assert reason(content_type, b"x" * (fb.MAX_BODY_BYTES + 1))[0] == 413
    assert reason("application/json", body) == (400, "expected multipart/form-data")
    assert reason("multipart/form-data; boundary=zz", b"nope")[0] == 400
    no_meta = body.replace(b'name="meta"', b'name="other"')
    assert reason(content_type, no_meta)[0] == 400


def test_image_only_posts_and_text_only_posts_are_accepted() -> None:
    body, content_type = encode(make_meta(text=""), {"image0": JPEG})
    assert fb.parse_push(content_type, body).meta.text == ""
    body, content_type = encode(make_meta(images=[]), {})
    assert fb.parse_push(content_type, body).images == ()


def test_local_post_uses_the_same_checks() -> None:
    assert fb.parse_local_post(make_meta(), [JPEG]).images[0].data == JPEG
    with pytest.raises(fb.IngestRejectedError, match="do not match"):
        fb.parse_local_post(make_meta(), [])
    with pytest.raises(fb.IngestRejectedError, match="sha256"):
        fb.parse_local_post(make_meta(), [JPEG + b"x"])


def test_reference_date_is_the_local_posting_day() -> None:
    meta = fb.FacebookPostMeta.model_validate(make_meta(posted_at="2026-12-07T18:30:00+00:00"))
    assert fb.reference_date_for(meta, date(2026, 1, 1)) == date(2026, 12, 8)
    bare = fb.FacebookPostMeta.model_validate(make_meta(posted_at=None, crawled_at=None))
    assert fb.reference_date_for(bare, date(2026, 1, 1)) == date(2026, 1, 1)


def test_combine_text_keeps_the_post_text_first() -> None:
    assert fb.combine_text("  Bài  ", " Ảnh ") == "Bài\n\nẢnh"
    assert fb.combine_text("", None) == ""


def test_queue_config_comes_from_ingestion_yaml(tmp_path: Path) -> None:
    cfg = fb.load_queue_config()
    assert (cfg.max_items, cfg.stuck_after_minutes, cfg.max_attempts) == (3, 10, 3)
    assert cfg.min_confidence == "medium"
    assert cfg.review_policy().min_confidence == "medium"
    other = tmp_path / "ingestion.yaml"
    other.write_text("facebook_queue:\n  max_items: 1\n", encoding="utf-8")
    assert fb.load_queue_config(other).max_items == 1
    other.write_text("limits: {}\n", encoding="utf-8")
    assert fb.load_queue_config(other) == fb.QueueConfig()


def test_clean_post_text_keeps_the_post_text_whole() -> None:
    post = "Thông báo Ngày hội việc làm tại sảnh nhà E. " * 20
    text, digest = fb.clean_post_text(post, "Chữ trên ảnh poster ngày hội") or ("", "")
    assert text.startswith("Thông báo") and "Chữ trên ảnh" in text and len(digest) == 64
    # Post + images over the limit: the image text is dropped, the post text is kept whole.
    only_post = fb.clean_post_text(post, "x" * 30_000)
    assert only_post is not None and "xxx" not in only_post[0]
    assert only_post[0] == fb.clean_post_text(post, None)[0]  # type: ignore[index]
    assert fb.clean_post_text("Hi", None) is None
    assert fb.clean_post_text(None, None) is None
