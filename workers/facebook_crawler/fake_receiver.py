"""Server gia de thu crawler khi CampusQuest chua co webhook /internal/ingest/facebook.

Owner: nguoi lam crawler (M3) | CHI DE THU TREN MAY, khong phai code cua app.
Lam dung nhung gi hop dong Plan 4B yeu cau phia nhan kiem tra:
  HMAC sai -> 401; body > 4 MB -> 413; meta sai hoac sha256 anh khong khop -> 400;
  bai moi -> 201; gui lai cung (source, post_id) -> 200, khong luu ban moi.

Chay:  python fake_receiver.py --port 8900
Roi:   INGEST_WEBHOOK_URL=http://127.0.0.1:8900/internal/ingest/facebook python run.py --send-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from payload import MAX_BODY_BYTES, MAX_IMAGES
from sender import SIGNATURE_HEADER, verify
from settings import ROOT, load_ingest_config

PATH = "/internal/ingest/facebook"
REQUIRED_META = (
    "source",
    "page_id",
    "page_name",
    "post_id",
    "post_url",
    "posted_at",
    "text",
    "images",
    "crawled_at",
)


def parse_multipart(body: bytes, content_type: str) -> dict[str, bytes]:
    """{ten phan: noi dung} cua mot body multipart/form-data."""
    msg = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body
    )
    if not msg.is_multipart():
        raise ValueError("khong phai multipart")
    parts: dict[str, bytes] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name:
            parts[str(name)] = part.get_payload(decode=True) or b""
    return parts


def check_payload(parts: dict[str, bytes]) -> dict[str, Any]:
    """Meta hop le va anh khop sha256; sai thi ValueError."""
    meta = json.loads(parts["meta"].decode("utf-8"))
    missing = [k for k in REQUIRED_META if k not in meta]
    if missing:
        raise ValueError(f"meta thieu {missing}")
    if meta["source"] != "facebook" or not meta["post_id"]:
        raise ValueError("source/post_id sai")
    if len(meta["images"]) > MAX_IMAGES:
        raise ValueError("qua 4 anh")
    for img in meta["images"]:
        data = parts.get(img["part"])
        if data is None or hashlib.sha256(data).hexdigest() != img["sha256"]:
            raise ValueError(f"anh {img['part']} thieu hoac sai sha256")
    return meta


def make_server(port: int, secret: str, out_dir: Path) -> ThreadingHTTPServer:
    seen: set[tuple[str, str]] = set()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802 (ten do http.server dat)
            if self.path != PATH:
                return self._reply(404, {"error": "not found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                return self._reply(413, {"error": "body qua 4 MB"})
            body = self.rfile.read(length)
            if not verify(body, secret, self.headers.get(SIGNATURE_HEADER)):
                return self._reply(401, {"error": "chu ky sai"})
            try:
                parts = parse_multipart(body, self.headers.get("Content-Type", ""))
                meta = check_payload(parts)
            except (ValueError, KeyError) as exc:
                return self._reply(400, {"error": str(exc)})
            key = (meta["source"], meta["post_id"])
            with lock:
                if key in seen:
                    return self._reply(200, {"status": "duplicate"})
                seen.add(key)
            target = out_dir / meta["post_id"]
            target.mkdir(parents=True, exist_ok=True)
            (target / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            for img in meta["images"]:
                (target / f"{img['part']}.jpg").write_bytes(parts[img["part"]])
            print(f"[nhan] {meta['page_id']}/{meta['post_id']}: {len(meta['images'])} anh")
            return self._reply(201, {"status": "created"})

        def log_message(self, *args: Any) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8900)
    ap.add_argument("--out-dir", default=str(ROOT / "received"))
    args = ap.parse_args()
    secret = load_ingest_config().secret
    if not secret:
        raise SystemExit("Dat INGEST_WEBHOOK_SECRET (bien moi truong hoac .env) truoc.")
    server = make_server(args.port, secret, Path(args.out_dir))
    print(f"Server gia nghe tai http://127.0.0.1:{args.port}{PATH} (Ctrl+C de dung)")
    server.serve_forever()


if __name__ == "__main__":
    main()
