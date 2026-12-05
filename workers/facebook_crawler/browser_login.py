"""
Cach 2: mo trinh duyet that bang Playwright, BAN tu dang nhap bang tay mot lan,
script luu phien (cookie) vao thu muc fb_profile/ de lan sau khong can dang nhap lai.

- Khong luu mat khau trong code.
- Neu Facebook hien checkpoint / 2FA / CAPTCHA: ban tu xu ly ngay trong cua so do,
  script chi doi cho den khi dang nhap xong.
- Luu y: Facebook co the khoa tam tai khoan khi phat hien trinh duyet tu dong.
  Nen dung tai khoan thu nghiem, khong dung tai khoan chinh.

Chay:
  pip install playwright
  playwright install chromium
  python browser_login.py https://www.facebook.com/<ten-fanpage>
"""

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(__file__).with_name("fb_profile")
LOGIN_TIMEOUT_S = 300  # 5 phut de dang nhap bang tay


def is_logged_in(context) -> bool:
    return any(c["name"] == "c_user" for c in context.cookies("https://www.facebook.com"))


def main() -> None:
    page_url = sys.argv[1] if len(sys.argv) > 1 else "https://www.facebook.com"

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            locale="vi-VN",
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.facebook.com", wait_until="domcontentloaded")

        if not is_logged_in(context):
            print(
                f"Chua dang nhap. Hay dang nhap bang tay trong cua so trinh duyet "
                f"(toi da {LOGIN_TIMEOUT_S // 60} phut)..."
            )
            deadline = time.time() + LOGIN_TIMEOUT_S
            while not is_logged_in(context):
                if time.time() > deadline:
                    context.close()
                    sys.exit("Het thoi gian cho dang nhap.")
                time.sleep(2)
            print("Dang nhap thanh cong, phien da duoc luu vao fb_profile/.")
        else:
            print("Da co phien dang nhap tu lan truoc.")

        page.goto(page_url, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        page.screenshot(path="fanpage.png")
        print(f"Da mo {page_url} -> chup man hinh fanpage.png. Khong thao tac gi them.")

        context.close()


if __name__ == "__main__":
    main()
