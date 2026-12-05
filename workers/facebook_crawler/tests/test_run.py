"""run.py: doc output/ cua scraper thanh payload, chan duong dan anh ra ngoai, so ghi bai da gui."""

import io
import json

from PIL import Image
from run import load_ledger, page_payloads, read_post_images, save_ledger, write_outbox


def make_page(tmp_path, posts):
    out = tmp_path / "sab.ctda"
    (out / "images").mkdir(parents=True)
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "green").save(buf, format="JPEG")
    (out / "images" / "a_0.jpg").write_bytes(buf.getvalue())
    (tmp_path / "secret.jpg").write_bytes(buf.getvalue())
    (out / "posts.json").write_text(json.dumps(posts), encoding="utf-8")
    (out / "page.json").write_text(json.dumps({"name": "SAB"}), encoding="utf-8")
    return out


def test_page_payloads_builds_one_payload_per_useful_post(tmp_path):
    out = make_page(
        tmp_path,
        [
            {
                "id": "a",
                "permalink": "https://www.facebook.com/sab.ctda/posts/1",
                "text": "Ngày 14/12",
                "images": [{"file": "images/a_0.jpg"}],
            },
            {"id": "b", "permalink": None, "text": "", "images": []},
        ],
    )
    payloads = page_payloads(out, "https://www.facebook.com/sab.ctda", "t")
    assert [p.meta["post_id"] for p in payloads] == ["1"]
    assert payloads[0].meta["page_name"] == "SAB"
    assert len(payloads[0].images) == 1


def test_read_post_images_refuses_paths_outside_page_dir(tmp_path):
    out = make_page(tmp_path, [])
    post = {"images": [{"file": "../secret.jpg"}, {"file": "images/a_0.jpg"}, {"file": None}]}
    assert len(read_post_images(out, post)) == 1


def test_missing_posts_file_gives_nothing(tmp_path):
    assert page_payloads(tmp_path / "none", "https://www.facebook.com/x", "t") == []


def test_ledger_roundtrip_and_corrupt_file(tmp_path):
    path = tmp_path / "_sent.json"
    assert load_ledger(path) == {}
    save_ledger({"facebook:1": {"status": 201}}, path)
    assert load_ledger(path) == {"facebook:1": {"status": 201}}
    path.write_text("{broken")
    assert load_ledger(path) == {}


def test_write_outbox(tmp_path):
    out = make_page(
        tmp_path,
        [{"id": "a", "permalink": None, "text": "x", "images": [{"file": "images/a_0.jpg"}]}],
    )
    p = page_payloads(out, "https://www.facebook.com/sab.ctda", "t")[0]
    target = write_outbox(p, tmp_path / "outbox")
    assert (target / "meta.json").exists() and (target / "image0.jpg").exists()
