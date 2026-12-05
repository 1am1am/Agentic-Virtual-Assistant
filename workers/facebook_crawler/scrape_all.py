"""
Cao lan luot tat ca fanpage trong pages.txt bang scrape_page_posts.py.

Chay:
  python scrape_all.py                        # doc pages.txt, mac dinh 20 bai/trang
  python scrape_all.py --file my_pages.txt --max-posts 30 --headless

Ket qua:
  output/<ten-trang>/posts.json, html/, images/   ket qua tung trang
  output/all_posts.json                            gop tat ca bai, co them truong "page"
  output/run_log.json                              trang nao thanh cong / loi
"""

import argparse
import json
import random
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).parent
SCRAPER = ROOT / "scrape_page_posts.py"
OUT_ROOT = ROOT / "output"


def read_pages(path: Path, default_max: int) -> list[tuple[str, int]]:
    pages = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url, _, n = line.partition("|")
        url = url.strip()
        if "facebook.com" not in url:
            print(f"Bo qua (khong phai link Facebook): {url}")
            continue
        pages.append((url, int(n.strip()) if n.strip().isdigit() else default_max))
    return pages


def page_slug(url: str) -> str:
    u = urlparse(url)
    if "id" in parse_qs(u.query):  # profile.php?id=123
        return "id_" + parse_qs(u.query)["id"][0]
    parts = [p for p in u.path.split("/") if p]
    return parts[0] if parts else "facebook"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "pages.txt"))
    ap.add_argument("--max-posts", type=int, default=20, help="so bai mac dinh moi trang")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--pause", type=int, default=30, help="nghi giua 2 trang (giay)")
    args = ap.parse_args()

    pages = read_pages(Path(args.file), args.max_posts)
    if not pages:
        sys.exit(f"Khong co link nao trong {args.file}")
    print(f"Se cao {len(pages)} trang:")
    for url, n in pages:
        print(f"  - {url}  ({n} bai)")

    OUT_ROOT.mkdir(exist_ok=True)
    all_posts, log = [], []

    for i, (url, n) in enumerate(pages, 1):
        slug = page_slug(url)
        out_dir = OUT_ROOT / slug
        print(f"\n===== [{i}/{len(pages)}] {slug} =====")

        cmd = [sys.executable, str(SCRAPER), url, "--max-posts", str(n), "--out-dir", str(out_dir)]
        if args.headless:
            cmd.append("--headless")
        if args.debug:
            cmd.append("--debug")

        started = time.time()
        code = subprocess.call(cmd)
        entry = {
            "page": slug,
            "url": url,
            "exit_code": code,
            "seconds": round(time.time() - started),
            "posts": 0,
        }

        posts_file = out_dir / "posts.json"
        if code == 0 and posts_file.exists():
            posts = json.loads(posts_file.read_text(encoding="utf-8"))
            for p in posts:
                p["page"] = slug
                if p.get("html_file"):
                    p["html_file"] = f"{slug}/{p['html_file']}"
                for img in p.get("images", []):
                    if img.get("file"):
                        img["file"] = f"{slug}/{img['file']}"
            all_posts.extend(posts)
            entry["posts"] = len(posts)
            print(f"-> {slug}: {len(posts)} bai")
        else:
            print(f"-> {slug}: LOI (exit code {code})")
        log.append(entry)

        if i < len(pages):
            wait = args.pause + random.randint(0, 15)
            print(f"Nghi {wait}s truoc trang tiep theo...")
            time.sleep(wait)

    (OUT_ROOT / "all_posts.json").write_text(
        json.dumps(all_posts, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_ROOT / "run_log.json").write_text(
        json.dumps(
            {"finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "pages": log},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print("\n===== TONG KET =====")
    for e in log:
        status = "OK " if e["exit_code"] == 0 else "LOI"
        print(f"  [{status}] {e['page']:<25} {e['posts']:>3} bai  ({e['seconds']}s)")
    print(f"Tong: {len(all_posts)} bai -> {OUT_ROOT / 'all_posts.json'}")


if __name__ == "__main__":
    main()
