"""
Crawl bài đăng của một fanpage Facebook qua SOCKS tunnel về Mac ở nhà.

Cách dùng:
  1) Trên Mac (lần đầu, đăng nhập thủ công, có giao diện):
       python crawl_fanpage.py --login
     -> tạo file fb_state.json, rồi copy lên VPS:
       scp fb_state.json <user>@<vps>:~/fb-bot/

  2) Trên VPS (cron gọi định kỳ):
       python crawl_fanpage.py --page https://www.facebook.com/<ten_fanpage>

Script tự bỏ qua lượt chạy nếu Mac đang tắt (proxy không sống),
và tự dừng nếu Facebook đưa về trang login/checkpoint.
"""

import argparse
import json
import random
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "fb_state.json"      # cookie/session đăng nhập
SEEN_FILE = BASE_DIR / "seen_posts.json"     # các bài đã lấy (để không lấy trùng)
OUT_DIR = BASE_DIR / "output"

PROXY_HOST, PROXY_PORT = "127.0.0.1", 1080
MAX_SCROLLS = 8                               # mỗi lượt chỉ cuộn vài lần, đủ lấy bài mới

# Dùng CÙNG một cấu hình trình duyệt lúc đăng nhập (Mac) và lúc crawl (VPS),
# để Facebook thấy cùng một "thiết bị" và không đăng xuất session.
CONTEXT_OPTS = dict(
    user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    locale="vi-VN",
    timezone_id="Asia/Ho_Chi_Minh",
    viewport={"width": 1440, "height": 900},
)


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def proxy_alive() -> bool:
    try:
        socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=3).close()
        return True
    except OSError:
        return False


def human_pause(a: float = 2.0, b: float = 5.0) -> None:
    time.sleep(random.uniform(a, b))


def is_blocked(url: str) -> bool:
    return any(k in url for k in ("/login", "/checkpoint", "/two_step_verification"))


def do_login() -> None:
    """Chạy trên Mac: mở trình duyệt thật để đăng nhập tay, rồi lưu session."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(**CONTEXT_OPTS)
        page = context.new_page()
        page.goto("https://www.facebook.com/")
        input("Đăng nhập xong, ĐỢI THẤY BẢNG FEED, rồi nhấn Enter ở đây... ")
        if not any(ck["name"] == "c_user" for ck in context.cookies()):
            log("Chưa thấy cookie c_user -> có vẻ CHƯA đăng nhập xong. Không lưu. Chạy lại --login.")
            browser.close()
            return
        context.storage_state(path=str(STATE_FILE))
        browser.close()
    log(f"Đã lưu session vào {STATE_FILE}")


def load_seen() -> set:
    if SEEN_FILE.exists():
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    return set()


def save_seen(seen: set) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen), ensure_ascii=False), encoding="utf-8")


def expand_see_more(page) -> None:
    """Bấm 'Xem thêm' trong phần nội dung bài để lấy đủ text (không đụng tới comment)."""
    try:
        page.evaluate(
            """
            () => {
              const sel = '[data-ad-rendering-role="story_message"], [data-ad-comet-preview="message"], [data-ad-preview="message"]';
              for (const msg of document.querySelectorAll(sel)) {
                for (const b of msg.querySelectorAll('div[role="button"]')) {
                  const t = (b.innerText || '').trim();
                  if (t === 'Xem thêm' || t === 'See more') b.click();
                }
              }
            }
            """
        )
    except Exception:
        pass


def extract_posts(page) -> list[dict]:
    """Lấy NỘI DUNG BÀI + ẢNH của page (bỏ qua bình luận).
    Facebook đổi DOM thường xuyên -> nếu sai, chụp debug và chỉnh selector."""
    return page.evaluate(
        """
        () => {
          const MSG = '[data-ad-rendering-role="story_message"], [data-ad-comet-preview="message"], [data-ad-preview="message"]';
          // mỗi bài trên feed của page: phần tử có aria-posinset, hoặc con trực tiếp của role=feed
          const cands = new Set([
            ...document.querySelectorAll('div[aria-posinset]'),
            ...document.querySelectorAll('div[role="feed"] > div'),
          ]);
          const posts = [];
          for (const box of cands) {
            // bình luận nằm trong role=article -> loại mọi thứ bên trong đó
            const outsideComments = el => !el.closest('div[role="article"]') || el.closest('div[role="article"]') === box;

            const link = [...box.querySelectorAll('a[href]')]
              .filter(outsideComments)
              .map(a => a.href)
              .filter(h => !h.includes('comment_id'))
              .map(h => h.split('?')[0])
              .find(h => /\\/posts\\/|story_fbid|pfbid|\\/photos\\/|\\/videos\\//.test(h));
            if (!link) continue;

            const msgEl = [...box.querySelectorAll(MSG)].find(outsideComments);
            const text = msgEl ? msgEl.innerText.trim() : '';

            const images = [...new Set(
              [...box.querySelectorAll('img[src*="scontent"]')]
                .filter(outsideComments)
                .filter(img => Math.max(img.naturalWidth, img.width, img.getBoundingClientRect().width) >= 200)
                .map(img => img.src)
            )];

            if (text || images.length) posts.push({ url: link, text, images });
          }
          return posts;
        }
        """
    )


def crawl(page_url: str) -> int:
    if not proxy_alive():
        log("Proxy không sống (Mac tắt/ngủ hoặc tunnel đứt) -> bỏ qua lượt này.")
        return 0
    if not STATE_FILE.exists():
        log("Chưa có fb_state.json. Chạy --login trên Mac rồi copy lên VPS.")
        return 1

    seen = load_seen()
    new_posts: dict[str, dict] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            proxy={"server": f"socks5://{PROXY_HOST}:{PROXY_PORT}"},
        )
        context = browser.new_context(storage_state=str(STATE_FILE), **CONTEXT_OPTS)
        page = context.new_page()

        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=180_000)
        except Exception as e:
            log(f"Không mở được trang (có thể proxy rớt giữa chừng): {e}")
            browser.close()
            return 1

        human_pause(4, 7)
        logged_in = any(ck["name"] == "c_user" for ck in context.cookies())
        if not logged_in or page.locator('input[name="email"]').count() > 0:
            log("Session KHÔNG còn đăng nhập (thấy form login / thiếu cookie c_user) -> DỪNG. "
                "Chạy lại --login trên Mac rồi copy fb_state.json lên VPS.")
            page.screenshot(path=str(BASE_DIR / "debug_login.png"))
            browser.close()
            return 2
        if is_blocked(page.url):
            log(f"Bị chuyển tới {page.url} -> DỪNG. Đăng nhập lại tay trên Mac rồi cập nhật fb_state.json.")
            browser.close()
            return 2

        log(f"Đã vào trang: {page.url}")
        for i in range(MAX_SCROLLS):
            try:
                expand_see_more(page)
                human_pause(1, 2)
                found = extract_posts(page)
            except Exception as e:
                # trang tự chuyển hướng giữa chừng -> đợi tải lại rồi thử tiếp
                log(f"Trang vừa chuyển hướng ({e.__class__.__name__}), URL hiện tại: {page.url}")
                if is_blocked(page.url):
                    log("Bị chuyển tới login/checkpoint -> DỪNG.")
                    break
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=60_000)
                except Exception:
                    pass
                human_pause(3, 5)
                continue
            for post in found:
                if post["url"] not in seen and post["url"] not in new_posts:
                    post["crawled_at"] = datetime.now().isoformat(timespec="seconds")
                    new_posts[post["url"]] = post
            page.mouse.wheel(0, random.randint(1200, 2200))
            human_pause(3, 6)
            if is_blocked(page.url):
                log("Gặp checkpoint giữa chừng -> DỪNG.")
                break

        # cập nhật cookie mới để session sống lâu hơn
        context.storage_state(path=str(STATE_FILE))
        browser.close()

    if new_posts:
        OUT_DIR.mkdir(exist_ok=True)
        out = OUT_DIR / f"posts_{datetime.now():%Y%m%d_%H%M%S}.json"
        out.write_text(json.dumps(list(new_posts.values()), ensure_ascii=False, indent=2), encoding="utf-8")
        save_seen(seen | set(new_posts))
        log(f"Lấy được {len(new_posts)} bài mới -> {out}")
    else:
        log("Không có bài mới.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true", help="Đăng nhập tay (chạy trên Mac)")
    ap.add_argument("--page", help="URL fanpage cần crawl")
    args = ap.parse_args()

    if args.login:
        do_login()
    elif args.page:
        sys.exit(crawl(args.page))
    else:
        ap.print_help()
