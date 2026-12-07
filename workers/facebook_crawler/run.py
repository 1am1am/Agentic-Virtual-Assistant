"""Cao cac fanpage trong pages.txt roi gui tung bai len CampusQuest (Planning 05, Plan 4B).

Owner: nguoi lam crawler (M3) | Chay tren may nguoi lam crawler, co cua so trinh duyet
(headless bi Facebook dang xuat). Khong chay trong app hay tren Vercel.

Chay:
  python run.py --dry-run          # cao + ghi payload ra outbox/, khong gui
  python run.py                    # cao + gui (can INGEST_WEBHOOK_URL, INGEST_WEBHOOK_SECRET)
  python run.py --send-only        # chi gui bai da cao trong output/, khong mo trinh duyet

Dung lai: Ctrl+C bat cu luc nao. Bai da gui ghi trong output/_sent.json nen lan sau khong gui lai.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from payload import Payload, build_payload
from proxy import (
    check_proxy_alive,
    load_proxy_config,
    mask_proxy_url,
    select_proxy_for_cycle,
    trigger_ip_rotation,
)
from scrape_all import page_slug, read_pages
from sender import PermanentSendError, SendError, send
from settings import ROOT, load_ingest_config

SCRAPER = ROOT / "scrape_page_posts.py"
OUT_ROOT = ROOT / "output"
OUTBOX = ROOT / "outbox"
LEDGER = OUT_ROOT / "_sent.json"
PAUSE_BETWEEN_POSTS_S = 1.0


def load_ledger(path: Path = LEDGER) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def save_ledger(ledger: dict[str, Any], path: Path = LEDGER) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_post_images(out_dir: Path, post: dict[str, Any]) -> list[bytes]:
    """Doc anh scraper da tai ve; bo duong dan ra ngoai out_dir."""
    base = out_dir.resolve()
    images = []
    for img in post.get("images", []):
        rel = img.get("file")
        if not rel:
            continue
        path = (out_dir / rel).resolve()
        if base in path.parents and path.is_file():
            images.append(path.read_bytes())
    return images


def page_payloads(out_dir: Path, page_url: str, crawled_at: str) -> list[Payload]:
    posts_file = out_dir / "posts.json"
    if not posts_file.exists():
        return []
    posts = json.loads(posts_file.read_text(encoding="utf-8"))
    page_file = out_dir / "page.json"
    page = json.loads(page_file.read_text(encoding="utf-8")) if page_file.exists() else {}
    payloads = []
    for post in posts:
        p = build_payload(post, page, page_url, read_post_images(out_dir, post), crawled_at)
        if p.meta["text"] or p.images:
            payloads.append(p)
    return payloads


def write_outbox(p: Payload, outbox: Path = OUTBOX) -> Path:
    target = outbox / p.meta["post_id"]
    target.mkdir(parents=True, exist_ok=True)
    (target / "meta.json").write_text(
        json.dumps(p.meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for img in p.images:
        (target / f"{img.name}.jpg").write_bytes(img.data)
    return target


def scrape(
    url: str,
    max_posts: int,
    out_dir: Path,
    debug: bool,
    proxy: str | None = None,
    no_proxy: bool = False,
) -> bool:
    cmd = [sys.executable, str(SCRAPER), url, "--max-posts", str(max_posts)]
    cmd += ["--out-dir", str(out_dir)] + (["--debug"] if debug else [])
    if no_proxy:
        cmd.append("--no-proxy")
    elif proxy:
        cmd += ["--proxy", proxy]
    return subprocess.call(cmd) == 0


def resolve_cycle_proxy(
    explicit_proxy: str | None = None,
    fallback_direct: bool = False,
) -> tuple[str | None, bool]:
    """Chon 1 proxy cho toan bo chu ky crawl; neu proxy loi thi fallback sang IP may neu duoc phep."""
    proxy_cfg = load_proxy_config()
    allow_fallback = fallback_direct or proxy_cfg.fallback_direct

    if explicit_proxy:
        chosen: str | None = explicit_proxy
        print(f"Proxy chu ky nay (CLI): {mask_proxy_url(chosen)}")
    else:
        if proxy_cfg.rotate_url:
            ok, detail = trigger_ip_rotation(proxy_cfg.rotate_url)
            status = "OK" if ok else "LOI"
            print(f"Goi doi IP (CRAWLER_PROXY_ROTATE_URL): {status} - {detail}")
            if ok:
                time.sleep(3)
        chosen = select_proxy_for_cycle(proxy_cfg.proxies)
        if chosen:
            print(f"Proxy chu ky nay: {mask_proxy_url(chosen)}")

    if not chosen:
        return None, False

    alive, reason = check_proxy_alive(chosen)
    if alive:
        return chosen, False

    masked = mask_proxy_url(chosen)
    if allow_fallback:
        print(
            f"Canh bao: proxy {masked} khong dung duoc ({reason}). Chuyen sang IP truc tiep cua may."
        )
        return None, True

    sys.exit(
        f"Proxy {masked} khong ket noi duoc ({reason}). "
        "Bat CRAWLER_PROXY_FALLBACK_DIRECT=true hoac --fallback-direct neu muon dung IP may lam backup."
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--file", default=str(ROOT / "pages.txt"))
    ap.add_argument("--max-posts", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true", help="ghi ra outbox/, khong gui")
    ap.add_argument("--send-only", action="store_true", help="khong cao, chi gui output/ da co")
    ap.add_argument("--pause", type=int, default=30, help="nghi giua 2 trang (giay)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--proxy", default=None, help="proxy URL cho ca chu ky (bo qua xoay vong)")
    ap.add_argument(
        "--fallback-direct",
        action="store_true",
        help="tu dong dung IP truc tiep cua may neu proxy khong ket noi duoc",
    )
    args = ap.parse_args()

    cfg = load_ingest_config()
    if not args.dry_run and not (cfg.url and cfg.secret):
        sys.exit(
            "Thieu INGEST_WEBHOOK_URL hoac INGEST_WEBHOOK_SECRET (xem README). Dung --dry-run."
        )
    pages = read_pages(Path(args.file), args.max_posts)
    if not pages:
        sys.exit(f"Khong co link nao trong {args.file}")

    cycle_proxy, no_proxy = (
        (None, False)
        if args.send_only
        else resolve_cycle_proxy(args.proxy, fallback_direct=args.fallback_direct)
    )

    ledger = load_ledger()
    totals = {"sent": 0, "skipped": 0, "failed": 0, "outbox": 0}
    for i, (url, n) in enumerate(pages, 1):
        slug = page_slug(url)
        out_dir = OUT_ROOT / slug
        print(f"\n===== [{i}/{len(pages)}] {slug} =====")
        if not args.send_only and not scrape(
            url, n, out_dir, args.debug, proxy=cycle_proxy, no_proxy=no_proxy
        ):
            print(f"-> {slug}: cao loi, bo qua trang nay")
            continue
        crawled_at = datetime.now().astimezone().isoformat(timespec="seconds")
        for p in page_payloads(out_dir, url, crawled_at):
            for note in p.notes:
                print(f"  [{p.meta['post_id']}] {note}")
            if p.key in ledger:
                totals["skipped"] += 1
                continue
            if args.dry_run:
                print(f"  outbox: {write_outbox(p)}")
                totals["outbox"] += 1
                continue
            try:
                code = send(p, cfg.url, cfg.secret)
            except PermanentSendError as exc:
                print(f"  [{p.meta['post_id']}] bi tu choi: {exc}")
                totals["failed"] += 1
                continue
            except SendError as exc:
                print(f"  [{p.meta['post_id']}] {exc}; lan chay sau se thu lai")
                totals["failed"] += 1
                continue
            ledger[p.key] = {"status": code, "sent_at": crawled_at, "page": slug}
            save_ledger(ledger)
            totals["sent"] += 1
            print(f"  [{p.meta['post_id']}] da gui (HTTP {code}, {len(p.images)} anh)")
            time.sleep(PAUSE_BETWEEN_POSTS_S)
        if i < len(pages) and not args.send_only:
            wait = args.pause + random.randint(0, 15)
            print(f"Nghi {wait}s truoc trang tiep theo...")
            time.sleep(wait)

    print("\n===== TONG KET =====")
    print(", ".join(f"{k}: {v}" for k, v in totals.items()))


if __name__ == "__main__":
    main()
