"""
API server: mot may giu phien dang nhap (fb_profile/) va chay bot, cac may khac goi API.

Cai dat & chay (tren may chay bot):
  pip install flask
  export SCRAPER_API_KEY="dat-mot-chuoi-bi-mat-dai"      # Windows: set SCRAPER_API_KEY=...
  python api_server.py                                    # mac dinh 127.0.0.1:8800 (8000 la cua CampusQuest)

Goi tu may khac (thay 192.168.1.10 bang IP may chay bot):
  # 1. Giao viec cao
  curl -X POST http://192.168.1.10:8800/jobs -H "X-API-Key: $KEY" \
       -H "Content-Type: application/json" -d '{"url": "https://www.facebook.com/sab.ctda", "max_posts": 20}'
  # 2. Xem tien do
  curl http://192.168.1.10:8800/jobs/<job_id> -H "X-API-Key: $KEY"
  # 3. Lay ket qua
  curl http://192.168.1.10:8800/pages/sab.ctda/posts -H "X-API-Key: $KEY"

Endpoint:
  GET  /health                     kiem tra server (khong can key)
  POST /jobs                       {"url": ..., "max_posts": 20}  hoac  {"urls": [...], "max_posts": 20}
  GET  /jobs                       danh sach job
  GET  /jobs/<id>                  trang thai + log cuoi cua 1 job
  GET  /pages                      cac trang da cao (so bai, lan cao gan nhat)
  GET  /pages/<slug>/posts         bai dang cua 1 trang   (?limit=10)
  GET  /posts                      tat ca bai cua moi trang
  GET  /files/<duong-dan>          anh / html (dung ?key=... khi nhung vao <img>)

Luu y: chi mot job chay tai mot thoi diem (dung chung 1 phien trinh duyet), cac job khac xep hang.
Server dung phien dang nhap Facebook cua ban - chi mo trong mang noi bo, dung de lo ra Internet.
"""

import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from flask import Flask, abort, jsonify, request, send_from_directory

ROOT = Path(__file__).parent
SCRAPER = ROOT / "scrape_page_posts.py"
OUT_ROOT = ROOT / "output"
LOG_DIR = OUT_ROOT / "_logs"
JOBS_FILE = OUT_ROOT / "_jobs.json"


def _key_from_dotenv() -> str:
    """Doc rieng dong SCRAPER_API_KEY trong .env cua CampusQuest (cung key voi phia app)."""
    env_file = ROOT.parent / ".env"
    if not env_file.exists():
        return ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "SCRAPER_API_KEY":
            return value.strip().strip("\"'")
    return ""


API_KEY = os.environ.get("SCRAPER_API_KEY") or _key_from_dotenv()
MAX_POSTS_LIMIT = 100  # chan so bai qua lon moi lan
PAUSE_BETWEEN_JOBS = 30  # nghi giua 2 job (giay)
# Headless bi Facebook nhan ra va dang xuat phien -> mac dinh chay co cua so.
# Dat SCRAPER_HEADLESS=1 de chay an (chi khi chac chan khong bi dang xuat).
HEADLESS = os.environ.get("SCRAPER_HEADLESS", "0") == "1"

app = Flask(__name__)
jobs: dict[str, dict] = {}
job_queue: "queue.Queue[str]" = queue.Queue()
lock = threading.Lock()


# ------------------------------------------------------------------ tien ich
def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def page_slug(url: str) -> str:
    u = urlparse(url)
    if "id" in parse_qs(u.query):
        return "id_" + parse_qs(u.query)["id"][0]
    parts = [p for p in u.path.split("/") if p]
    return parts[0] if parts else "facebook"


def valid_fb_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (
        host == "facebook.com" or host.endswith(".facebook.com")
    )


def save_jobs() -> None:
    OUT_ROOT.mkdir(exist_ok=True)
    with lock:
        data = list(jobs.values())
    JOBS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_jobs() -> None:
    if not JOBS_FILE.exists():
        return
    for j in json.loads(JOBS_FILE.read_text(encoding="utf-8")):
        if j["status"] in ("queued", "running"):  # server tat giua chung -> danh dau loi
            j["status"] = "interrupted"
        jobs[j["id"]] = j


def read_page_info(page_dir: Path) -> dict:
    """Noi dung page.json (ten Page, logo, link) do scrape_page_posts.py ghi; {} neu chua co."""
    f = page_dir / "page.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def file_url(rel: str) -> str:
    return request.host_url.rstrip("/") + "/files/" + rel


def with_file_urls(posts: list[dict], slug: str) -> list[dict]:
    for p in posts:
        if p.get("html_file"):
            p["html_url"] = file_url(f"{slug}/{p['html_file']}")
        for img in p.get("images", []):
            if img.get("file"):
                img["url"] = file_url(f"{slug}/{img['file']}")
    return posts


# ------------------------------------------------------------------ worker
def worker() -> None:
    while True:
        job_id = job_queue.get()
        job = jobs.get(job_id)
        if not job or job["status"] != "queued":
            continue
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / f"{job_id}.log"
        out_dir = OUT_ROOT / job["page"]
        cmd = [
            sys.executable,
            str(SCRAPER),
            job["url"],
            "--max-posts",
            str(job["max_posts"]),
            "--out-dir",
            str(out_dir),
        ]
        if HEADLESS:
            cmd.append("--headless")

        with lock:
            job.update(status="running", started_at=now())
        save_jobs()

        with open(log_path, "w", encoding="utf-8") as log:
            code = subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT))

        posts_file = out_dir / "posts.json"
        n = len(json.loads(posts_file.read_text(encoding="utf-8"))) if posts_file.exists() else 0
        with lock:
            job.update(
                status="done" if code == 0 else "failed", exit_code=code, finished_at=now(), posts=n
            )
        save_jobs()
        time.sleep(PAUSE_BETWEEN_JOBS)


# ------------------------------------------------------------------ xac thuc
@app.before_request
def check_key():
    if request.path == "/health":
        return
    key = request.headers.get("X-API-Key") or request.args.get("key")
    if not API_KEY or not secrets.compare_digest(key or "", API_KEY):
        abort(401)


@app.errorhandler(401)
def unauthorized(_):
    return jsonify(error="Sai hoac thieu API key (header X-API-Key)"), 401


@app.errorhandler(404)
def not_found(_):
    return jsonify(error="Khong tim thay"), 404


# ------------------------------------------------------------------ endpoint
@app.get("/health")
def health():
    return jsonify(
        ok=True,
        queued=job_queue.qsize(),
        running=[j["id"] for j in jobs.values() if j["status"] == "running"],
    )


@app.post("/jobs")
def create_jobs():
    body = request.get_json(silent=True) or {}
    urls = body.get("urls") or ([body["url"]] if body.get("url") else [])
    if not urls:
        return jsonify(error='Can "url" hoac "urls"'), 400
    try:
        max_posts = max(1, min(int(body.get("max_posts", 20)), MAX_POSTS_LIMIT))
    except (TypeError, ValueError):
        return jsonify(error="max_posts phai la so"), 400

    created = []
    for url in urls:
        url = str(url).strip()
        if not valid_fb_url(url):
            created.append({"url": url, "error": "Khong phai link facebook.com"})
            continue
        # Da co job cho trang nay dang cho/chay -> tra ve job cu, khong tao trung
        existing = next(
            (j for j in jobs.values() if j["url"] == url and j["status"] in ("queued", "running")),
            None,
        )
        if existing:
            created.append(existing)
            continue
        job = {
            "id": uuid.uuid4().hex[:10],
            "url": url,
            "page": page_slug(url),
            "max_posts": max_posts,
            "status": "queued",
            "created_at": now(),
        }
        with lock:
            jobs[job["id"]] = job
        job_queue.put(job["id"])
        created.append(job)
    save_jobs()
    return jsonify(jobs=created), 202


@app.get("/jobs")
def list_jobs():
    return jsonify(jobs=sorted(jobs.values(), key=lambda j: j["created_at"], reverse=True))


@app.get("/jobs/<job_id>")
def get_job(job_id):
    job = jobs.get(job_id) or abort(404)
    log_path = LOG_DIR / f"{job_id}.log"
    tail = (
        log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
        if log_path.exists()
        else []
    )
    return jsonify(job=job, log_tail=tail)


@app.get("/pages")
def list_pages():
    pages = []
    if OUT_ROOT.exists():
        for d in sorted(OUT_ROOT.iterdir()):
            f = d / "posts.json"
            if d.is_dir() and f.exists():
                info = read_page_info(d)
                pages.append(
                    {
                        "page": d.name,
                        "name": info.get("name") or d.name,
                        "url": info.get("url"),
                        "avatar_file": f"{d.name}/{info['avatar_file']}"
                        if info.get("avatar_file")
                        else None,
                        "posts": len(json.loads(f.read_text(encoding="utf-8"))),
                        "updated_at": datetime.fromtimestamp(f.stat().st_mtime).isoformat(
                            timespec="seconds"
                        ),
                        "posts_url": request.host_url.rstrip("/") + f"/pages/{d.name}/posts",
                    }
                )
    return jsonify(pages=pages)


@app.get("/pages/<slug>/posts")
def page_posts(slug):
    f = OUT_ROOT / slug / "posts.json"
    if "/" in slug or slug.startswith(".") or not f.exists():
        abort(404)
    posts = json.loads(f.read_text(encoding="utf-8"))
    limit = request.args.get("limit", type=int)
    if limit:
        posts = posts[:limit]
    info = read_page_info(OUT_ROOT / slug)
    return jsonify(
        page=slug,
        name=info.get("name") or slug,
        url=info.get("url"),
        avatar_file=f"{slug}/{info['avatar_file']}" if info.get("avatar_file") else None,
        count=len(posts),
        posts=with_file_urls(posts, slug),
    )


@app.get("/posts")
def all_posts():
    out = []
    if OUT_ROOT.exists():
        for f in sorted(OUT_ROOT.glob("*/posts.json")):
            slug = f.parent.name
            for p in with_file_urls(json.loads(f.read_text(encoding="utf-8")), slug):
                p["page"] = slug
                out.append(p)
    return jsonify(count=len(out), posts=out)


@app.get("/files/<path:rel>")
def files(rel):
    if rel.startswith("_"):  # khong cho tai log / jobs qua duong nay
        abort(404)
    return send_from_directory(OUT_ROOT, rel)  # send_from_directory chan ../


# ------------------------------------------------------------------ chay
def main() -> None:
    global API_KEY
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 = cho may khac trong LAN goi")
    ap.add_argument("--port", type=int, default=8800)
    args = ap.parse_args()

    if not (ROOT / "fb_profile").exists():
        sys.exit("Chua co fb_profile/. Chay browser_login.py de dang nhap truoc.")
    if not API_KEY:
        API_KEY = secrets.token_urlsafe(24)
        print(f"Chua dat SCRAPER_API_KEY (env hoac .env) -> dung key tam thoi: {API_KEY}")

    load_jobs()
    threading.Thread(target=worker, daemon=True).start()
    print(f"API dang chay tai http://{args.host}:{args.port}  (header X-API-Key)")
    print("Che do trinh duyet:", "an (headless)" if HEADLESS else "co cua so (khuyen dung)")
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
