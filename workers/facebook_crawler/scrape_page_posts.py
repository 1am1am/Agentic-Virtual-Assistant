"""
Lay bai dang + nguoi dang + anh (poster) tu mot fanpage, dung phien da luu trong fb_profile/
(chay browser_login.py truoc de dang nhap).

Cach lam: xu ly TUNG BAI MOT - cuon bai vao giua man hinh, cho noi dung tai xong,
bam "Xem them", roi moi trich du lieu + HTML. (Facebook xoa noi dung cua bai da troi
khoi man hinh, nen khong the quet ca trang cung luc.)

Chay:
  python scrape_page_posts.py https://www.facebook.com/<ten-fanpage> --max-posts 20
  python scrape_page_posts.py <url> --headless
  python scrape_page_posts.py <url> --debug        # in chan doan + chup man hinh tung bai

Ket qua:
  output/posts.json          danh sach bai dang
  output/html/<id>.html      HTML da render cua tung bai
  output/images/<id>_<n>.jpg anh trong bai
  output/page.json           ten Page, logo (images/avatar.jpg), so bai, thoi diem cao
"""

import argparse
import hashlib
import json
import random
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from proxy import load_proxy_config, mask_proxy_url, to_playwright_proxy

BLOCKED_RESOURCE_TYPES = frozenset({"media", "font"})


def is_fb_blocked(url: str) -> bool:
    return any(k in (url or "") for k in ("/login", "/checkpoint", "/two_step_verification"))


def handle_resource_route(route) -> None:
    """Chan tai video/audio (media) va font de tiet kiem dung luong mang."""
    if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
        route.abort()
    else:
        route.continue_()


def install_bandwidth_saver(context) -> None:
    context.route("**/*", handle_resource_route)


ROOT = Path(__file__).parent
PROFILE_DIR = ROOT / "fb_profile"
OUT_DIR = ROOT / "output"
IMG_DIR = OUT_DIR / "images"
HTML_DIR = OUT_DIR / "html"

# ---------------------------------------------------------------- JS dung chung
JS_LIB = r"""
// Dau hieu chi co o BAI DANG (binh luan khong co)
const POST_MARK = '[data-ad-rendering-role="profile_name"], [data-ad-rendering-role="story_message"], ' +
                  '[data-ad-preview="message"], [data-ad-comet-preview="message"]';
const COMMENT_LABEL = /^(Bình luận|Phản hồi|Comment|Reply)/i;
const ACTION_WORDS = ['Thích', 'Like', 'Bình luận', 'Comment', 'Viết bình luận', 'Leave a comment'];

const outermost = (arr) => arr.filter(a => !arr.some(b => b !== a && b.contains(a)));

function isActionButton(b) {
  const al = b.getAttribute('aria-label');
  return ACTION_WORDS.includes(al) || (b.getAttribute('role') === 'button' && ACTION_WORDS.includes((b.innerText || '').trim()));
}

// Binh luan: div[role=article] co nhan "Binh luan cua..." hoac nam trong danh sach UL
function isCommentNode(el) {
  for (let p = el; p; p = p.parentElement) {
    if (p.matches && p.matches('div[role="article"]') &&
        (COMMENT_LABEL.test(p.getAttribute('aria-label') || '') || !p.querySelector(POST_MARK) && document.querySelector(POST_MARK)))
      return true;
    if (p.tagName === 'UL') return true;
  }
  return false;
}

// Cach 3: khung bai theo nut Thich (khi trang khong co dau hieu POST_MARK)
const HEAD_SELS = 'h2 a, h3 a, h4 a, strong a, a[href*="/posts/"], a[href*="story_fbid"], a[href*="/permalink/"]';
function containersByActionButton() {
  const btns = [...document.querySelectorAll('[aria-label], div[role="button"]')]
    .filter(b => isActionButton(b) && ['Thích', 'Like'].includes(b.getAttribute('aria-label') || (b.innerText || '').trim()))
    .filter(b => !isCommentNode(b));
  const out = new Set();
  for (const b of btns) {
    let c = b;
    while (c.parentElement && c.parentElement !== document.body) {
      const par = c.parentElement;
      if (btns.some(o => o !== b && par.contains(o))) break;
      c = par;
      if ([...c.querySelectorAll(HEAD_SELS)].some(h => !isCommentNode(h) &&
          (h.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING))) break;
    }
    if (c !== b) out.add(c);
  }
  return [...out];
}

function findContainers() {
  // Cach 1: moi bai tren trang Page nam trong data-pagelet="TimelineFeedUnit_N"
  const units = outermost([...document.querySelectorAll('[data-pagelet^="TimelineFeedUnit"], [data-pagelet*="FeedUnit"]')]);
  if (units.length) return units;
  // Cach 2: di nguoc tu ten nguoi dang / noi dung bai len khung bai
  const fromMarks = new Set();
  document.querySelectorAll(POST_MARK).forEach(m => {
    // data-virtualized: khoi Facebook boc tung bai trong feed (co ca khi dang nhap lan chua dang nhap)
    const c = m.closest('[data-virtualized]') || m.closest('[aria-posinset], div[role="feed"] > div') ||
              m.closest('div[role="article"]');
    if (c) fromMarks.add(c);
  });
  if (fromMarks.size) return outermost([...fromMarks]);
  // Cach 3: theo nut Thich
  const byBtn = containersByActionButton();
  if (byBtn.length) return byBtn;
  // Cach 4: dau hieu cu
  return outermost([...document.querySelectorAll('[aria-posinset], div[role="feed"] > div, div[role="article"]')]);
}

// Goc cua bai = div[role=article] chua ten nguoi dang (bo phan binh luan nam ngoai no)
function postRoot(a) {
  const m = a.querySelector(POST_MARK);
  const art = m && m.closest('div[role="article"]');
  return (art && a.contains(art)) ? art : a;
}

function makeInPost(root) {
  const isCmtArticle = (p) => p.matches('div[role="article"]') &&
    (COMMENT_LABEL.test(p.getAttribute('aria-label') || '') || !p.querySelector(POST_MARK) && root.querySelector(POST_MARK));
  const inner = (el) => {
    for (let p = el; p && p !== root; p = p.parentElement) {
      if (isCmtArticle(p) || p.tagName === 'FORM' || p.tagName === 'UL') return false;
    }
    return true;
  };
  // Hang nut Thich/Binh luan cua bai: noi dung bai nam truoc, binh luan nam sau
  const actionBar = [...root.querySelectorAll('[aria-label], div[role="button"]')].find(b => isActionButton(b) && inner(b)) || null;
  return (el) => inner(el) &&
    !(actionBar && !(el.compareDocumentPosition(actionBar) & Node.DOCUMENT_POSITION_FOLLOWING) && el !== actionBar && !actionBar.contains(el));
}

function pickIn(root, sels, ok) {
  for (const s of sels) for (const el of root.querySelectorAll(s)) if (ok(el)) return el;
  return null;
}

function longestText(root, ok, exclude) {
  let best = '';
  root.querySelectorAll('div[dir="auto"], span[dir="auto"]').forEach(el => {
    if (!ok(el)) return;
    const t = (el.innerText || '').trim();
    if (exclude.includes(t)) return;
    if (t.length > best.length) best = t;
  });
  return best || null;
}

function postOnlyText(root, ok) {
  let t = root.innerText || '';
  root.querySelectorAll('div[role="article"], ul, form').forEach(c => {
    if (c !== root && !ok(c) && c.innerText) t = t.replace(c.innerText, '');
  });
  return t.trim();
}

function extractOne(container) {
  const root = postRoot(container);
  const ok = makeInPost(root);
  const authorEl = pickIn(root, ['[data-ad-rendering-role="profile_name"] a',
    '[data-ad-rendering-role="profile_name"]', 'h2 a', 'h3 a', 'h4 a', 'strong a'], ok);
  const textEl = pickIn(root, ['[data-ad-rendering-role="story_message"]',
    '[data-ad-preview="message"]', '[data-ad-comet-preview="message"]'], ok);
  const linkEl = pickIn(root, ['a[href*="/posts/"]', 'a[href*="story_fbid"]', 'a[href*="/permalink/"]',
    'a[href*="/videos/"]', 'a[href*="/reel/"]', 'a[href*="/photos/"]', 'a[href*="/photo/"]'], ok);
  const images = [...root.querySelectorAll('img')]
    .filter(ok)
    .filter(img => (img.naturalWidth || img.width) >= 200)
    .map(img => ({ src: img.currentSrc || img.src, alt: img.alt || '' }))
    .filter(i => i.src && i.src.startsWith('http'));

  let permalink = linkEl ? linkEl.href.split('?')[0] : null;
  if (linkEl && /story_fbid|fbid=/.test(linkEl.href)) permalink = linkEl.href.split('&__cft__')[0];
  const author = authorEl ? authorEl.innerText.trim().replace(/\s+/g, ' ') : null;
  const timeLabel = linkEl ? (linkEl.getAttribute('aria-label') || linkEl.innerText.trim() || null) : null;

  return {
    author,
    author_url: authorEl && authorEl.href ? authorEl.href.split('?')[0] : null,
    time_label: timeLabel,
    permalink,
    text: (textEl ? textEl.innerText.trim() : (longestText(root, ok, [author, timeLabel]) || ''))
            .replace(/\s*(See less|Ẩn bớt|Thu gọn)\s*$/, '') || null,
    text_source: textEl ? 'selector' : 'fallback',
    raw_text: postOnlyText(root, ok),
    html: root.outerHTML,
    images,
  };
}
"""

# Danh dau cac khung bai moi xuat hien, tra ve id cua nhung khung chua xu ly
MARK_JS = (
    "() => {"
    + JS_LIB
    + r"""
  let n = window.__scrapeCounter || 0;
  const ids = [];
  for (const a of findContainers()) {
    if (!a.dataset.scrapeId) a.dataset.scrapeId = String(++n);
    if (!a.dataset.scrapeDone) ids.push(a.dataset.scrapeId);
  }
  window.__scrapeCounter = n;
  return ids;
}"""
)

SCROLL_TO_JS = """(id) => {
  const a = document.querySelector(`[data-scrape-id="${id}"]`);
  if (!a) return false;
  a.scrollIntoView({block: 'center'});
  return true;
}"""

EXPAND_JS = """(id) => {
  // Bam moi nut "Xem them" / "See more" nam trong bai (khong bam trong binh luan)
  const a = document.querySelector(`[data-scrape-id="${id}"]`);
  if (!a) return 0;
  const WORDS = ['Xem thêm', 'See more'];
  const msg = a.querySelector('[data-ad-rendering-role="story_message"], [data-ad-preview="message"]');
  const scope = msg ? [msg, a] : [a];
  let n = 0;
  for (const root of scope) {
    for (const b of root.querySelectorAll('[role="button"], span, div')) {
      if (b.children.length > 2) continue;
      const t = (b.innerText || '').trim();
      if (!WORDS.includes(t)) continue;
      const art = b.closest('div[role="article"]');
      if (art && a.contains(art) && !art.querySelector('[data-ad-rendering-role]')) continue;  // binh luan
      (b.closest('[role="button"]') || b).click(); n++;
      break;
    }
    if (n) break;
  }
  return n;
}"""


READY_JS = """(id) => {
  const a = document.querySelector(`[data-scrape-id="${id}"]`);
  return a ? (a.innerText || '').trim().length : -1;
}"""

EXTRACT_ONE_JS = (
    "(id) => {"
    + JS_LIB
    + r"""
  const a = document.querySelector(`[data-scrape-id="${id}"]`);
  if (!a) return null;
  a.dataset.scrapeDone = '1';
  return extractOne(a);
}"""
)

PAGE_INFO_JS = r"""() => {
  // Ten + anh dai dien (logo) cua Page: og:title / h1 va og:image / anh trong phan dau trang
  const meta = (p) => (document.querySelector(`meta[property="${p}"]`) || {}).content || null;
  const h1 = document.querySelector('h1');
  let avatar = meta('og:image');
  if (!avatar && h1) {
    let q = h1;
    for (let i = 0; i < 12 && q && !avatar; i++) {
      q = q.parentElement;
      const im = q && q.querySelector('svg image, img');
      if (im) avatar = im.getAttribute('xlink:href') || im.getAttribute('href') || im.src || null;
    }
  }
  const title = meta('og:title');
  return {
    name: (h1 && h1.innerText.trim()) || (title ? title.split('|')[0].trim() : null),
    avatar_src: avatar && avatar.startsWith('http') ? avatar : null,
  };
}"""

DIAG_JS = r"""() => {
  const sels = ['[data-virtualized]', '[data-pagelet^="TimelineFeedUnit"]', '[aria-label="Thích"]', '[aria-label="Like"]', '[aria-posinset]', '[data-pagelet*="FeedUnit"]', 'div[role="feed"]',
    'div[role="feed"] > div', 'div[role="article"]', '[data-ad-rendering-role="story_message"]',
    '[data-ad-rendering-role="profile_name"]', '[data-ad-preview="message"]'];
  const r = {};
  for (const s of sels) r[s] = document.querySelectorAll(s).length;
  r.login_wall = !!document.querySelector('form[action*="login"], input[name="email"]');
  r.url = location.href;
  // Chuoi khoi cha cua ten nguoi dang (de biet bai duoc boc trong khoi nao)
  const desc = e => e.tagName + (e.getAttribute('role') ? '[role=' + e.getAttribute('role') + ']' : '') +
    (e.getAttribute('aria-label') ? '[al=' + e.getAttribute('aria-label').slice(0, 25) + ']' : '') +
    (e.dataset && Object.keys(e.dataset).length ? '[data:' + Object.entries(e.dataset).map(([k, v]) => k + '=' + String(v).slice(0, 25)).join(',') + ']' : '') +
    ' arts=' + e.querySelectorAll('div[role="article"]').length +
    ' marks=' + e.querySelectorAll('[data-ad-rendering-role="profile_name"]').length +
    ' len=' + (e.innerText || '').length;
  const pn = document.querySelector('[data-ad-rendering-role="profile_name"]');
  r.chain = [];
  for (let q = pn, i = 0; q && i < 25; q = q.parentElement, i++) r.chain.push(desc(q));
  r.articles = [...document.querySelectorAll('div[role="article"]')].map(a => ({
    aria_label: a.getAttribute('aria-label'),
    has_profile_name: !!a.querySelector('[data-ad-rendering-role="profile_name"]'),
    inside_other_article: !!a.parentElement.closest('div[role="article"]'),
    text: (a.innerText || '').slice(0, 60),
  }));
  return r;
}"""


# ---------------------------------------------------------------- Python
def post_key(p: dict) -> str:
    base = p.get("permalink") or ((p.get("author") or "") + (p.get("raw_text") or "")[:300])
    return hashlib.md5(base.encode("utf-8")).hexdigest()


def is_post(p: dict | None) -> bool:
    if not p or not (p["raw_text"] or p["images"]):
        return False
    # Khung khong co link bai, khong co ten nguoi dang => khong phai bai (vd phan dau trang Page)
    return bool(p["permalink"] or p["author"] or p["text_source"] == "selector")


def wait_until_loaded(page, sid: str, timeout_ms: int = 6000) -> int:
    """Cho den khi chu trong bai khong con tang (da tai xong)."""
    last, stable, waited = -1, 0, 0
    while waited < timeout_ms:
        n = page.evaluate(READY_JS, sid)
        if n == last and n > 30:
            stable += 1
            if stable >= 2:
                return n
        else:
            stable = 0
        last = n
        page.wait_for_timeout(400)
        waited += 400
    return last


def save_html(p: dict) -> None:
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    doc = (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<base href="https://www.facebook.com/">'
        f"<title>{p['id']}</title></head><body>\n{p.pop('html')}\n</body></html>"
    )
    (HTML_DIR / f"{p['id']}.html").write_text(doc, encoding="utf-8")
    p["html_file"] = f"html/{p['id']}.html"


def download_images(context, posts: list[dict]) -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    for p in posts:
        for i, img in enumerate(p["images"]):
            fname = f"{p['id']}_{i}.jpg"
            try:
                r = context.request.get(img["src"], timeout=20000)
                if r.ok:
                    (IMG_DIR / fname).write_bytes(r.body())
                    img["file"] = f"images/{fname}"
            except Exception as e:
                img["error"] = str(e)
            time.sleep(0.5)


def download_avatar(context, src: str | None) -> str | None:
    """Tai anh dai dien cua Page ve images/avatar.jpg; tra ve duong dan tuong doi hoac None."""
    if not src:
        return None
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        r = context.request.get(src, timeout=20000)
        if r.ok:
            (IMG_DIR / "avatar.jpg").write_bytes(r.body())
            return "images/avatar.jpg"
    except Exception:
        pass
    return None


def main() -> None:
    global OUT_DIR, IMG_DIR, HTML_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--max-posts", type=int, default=20)
    ap.add_argument("--max-scrolls", type=int, default=40)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--out-dir", default=str(OUT_DIR), help="thu muc ket qua (mac dinh: output/)")
    ap.add_argument("--proxy", default=None, help="proxy URL (http://, https://, socks5://)")
    ap.add_argument("--no-proxy", action="store_true", help="chay truc tiep bang IP may")
    args = ap.parse_args()

    OUT_DIR = Path(args.out_dir)
    IMG_DIR = OUT_DIR / "images"
    HTML_DIR = OUT_DIR / "html"

    if not PROFILE_DIR.exists():
        sys.exit("Chua co fb_profile/. Chay browser_login.py de dang nhap truoc.")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    proxy_url = None if args.no_proxy else args.proxy
    if not args.no_proxy and proxy_url is None:
        cfg = load_proxy_config()
        proxy_url = cfg.proxies[0] if cfg.proxies else None

    launch_kwargs: dict = {
        "user_data_dir": str(PROFILE_DIR),
        "headless": args.headless,
        "locale": "vi-VN",
        "viewport": {"width": 1280, "height": 900},
    }
    if proxy_url:
        launch_kwargs["proxy"] = to_playwright_proxy(proxy_url)
        print(f"Dung proxy: {mask_proxy_url(proxy_url)}")

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(**launch_kwargs)
        install_bandwidth_saver(context)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)

        if is_fb_blocked(page.url):
            blocked_at = page.url
            context.close()
            sys.exit(f"Facebook chan / yeu cau xac minh ({blocked_at}). Dung ngay de tranh khoa.")

        if not any(c["name"] == "c_user" for c in context.cookies("https://www.facebook.com")):
            context.close()
            sys.exit("Phien dang nhap da het. Chay lai browser_login.py.")

        page_info = page.evaluate(PAGE_INFO_JS)

        collected: dict[str, dict] = {}
        empty_rounds = 0

        for scroll in range(args.max_scrolls):
            if is_fb_blocked(page.url):
                blocked_at = page.url
                context.close()
                sys.exit(f"Facebook chan / yeu cau xac minh giua chung ({blocked_at}). Dung ngay.")
            if args.debug:
                d = page.evaluate(DIAG_JS)
                if scroll == 0:
                    print(json.dumps(d, ensure_ascii=False, indent=2))
                else:
                    print(
                        "  [debug]", {k: v for k, v in d.items() if k not in ("chain", "articles")}
                    )

            new_ids = page.evaluate(MARK_JS)
            got_new = False

            for sid in new_ids:
                if len(collected) >= args.max_posts:
                    break
                if not page.evaluate(SCROLL_TO_JS, sid):
                    continue
                n_chars = wait_until_loaded(page, sid)
                for _ in range(3):  # bam "Xem them" toi da 3 lan
                    before = page.evaluate(READY_JS, sid)
                    if not page.evaluate(EXPAND_JS, sid):
                        break
                    for _ in range(10):
                        page.wait_for_timeout(300)
                        if page.evaluate(READY_JS, sid) > before:
                            break
                p = page.evaluate(EXTRACT_ONE_JS, sid)
                if not is_post(p):
                    continue

                k = post_key(p)
                if k in collected:
                    continue
                p["id"] = k[:12]
                if args.debug:
                    page.screenshot(path=str(OUT_DIR / f"debug_{p['id']}.png"))
                    print(
                        f"  [debug] bai {p['id']}: {n_chars} ky tu, text_source={p['text_source']}"
                    )
                save_html(p)
                collected[k] = p
                got_new = True
                txt = p["text"] or ""
                p["truncated"] = bool(re.search(r"(…|\.\.\.)\s*(Xem thêm|See more)?\s*$", txt))
                flag = "  <-- CO THE BI CUT" if p["truncated"] else ""
                print(f"[{len(collected)}] {p['author']} | {len(txt)} ky tu | {txt[:60]!r}{flag}")
                page.wait_for_timeout(random.randint(800, 1600))

            if len(collected) >= args.max_posts:
                break
            empty_rounds = 0 if got_new else empty_rounds + 1
            if empty_rounds >= 4:
                print("Khong thay bai moi sau 4 lan cuon, dung.")
                break

            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(random.randint(2000, 4000))

        posts = list(collected.values())
        print("Dang tai anh...")
        download_images(context, posts)
        avatar_file = download_avatar(context, page_info.get("avatar_src"))
        context.close()

    (OUT_DIR / "page.json").write_text(
        json.dumps(
            {
                "name": page_info.get("name") or (posts[0]["author"] if posts else None),
                "url": args.url,
                "avatar_file": avatar_file,
                "posts": len(posts),
                "scraped_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    out = OUT_DIR / "posts.json"
    out.write_text(json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Xong: {len(posts)} bai -> {out}")


if __name__ == "__main__":
    main()
