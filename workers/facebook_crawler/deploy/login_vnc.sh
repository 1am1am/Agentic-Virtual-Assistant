#!/usr/bin/env bash
# Dang nhap Facebook tren server qua VNC: lan dau, hoac khi last_status.txt bao CAN DANG NHAP LAI.
#
# 1. Tren server:   workers/facebook_crawler/deploy/login_vnc.sh
# 2. Tren may ban:  ssh -L 5901:localhost:5901 <user>@<server>
# 3. Mo VNC viewer toi localhost:5901, dang nhap (va tu giai man hinh xac minh neu co) trong
#    cua so Chromium. Script tu thoat khi thay "Dang nhap thanh cong".
#
# VNC chi nghe o localhost cua server (-localhost), nen chi vao duoc qua SSH tunnel o buoc 2.
# Trong Docker: VNC_LOCALHOST_ONLY=0 de nghe trong container; docker-compose.yml chi mo cong do
# o 127.0.0.1 cua may chu, nen ben ngoai van khong vao duoc.
set -euo pipefail

CRAWLER="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$CRAWLER/../.." && pwd)"
VENV="${VENV:-$REPO/.venv-bot}"
DISPLAY_NUM="${DISPLAY_NUM:-:99}"
VNC_PORT="${VNC_PORT:-5901}"
mkdir -p "$CRAWLER/output"

exec 9>"$CRAWLER/output/.crawler.lock"
if ! flock -n 9; then
  echo "Crawler dang chay. Doi no xong (xem output/_cron_logs/) roi chay lai." >&2
  exit 1
fi

# Trong Docker moi lan chay la mot hostname moi, nen file khoa Chromium sot lai (lan truoc bi tat
# ngang) bi coi la "may khac dang dung profile" va Chromium tu choi mo. Da giu khoa flock o tren,
# nen khong co lan chay nao khac dang dung profile: xoa khoa cu la an toan.
if [ "${CLEAR_STALE_PROFILE_LOCK:-0}" = "1" ]; then
  rm -f "$CRAWLER/fb_profile/SingletonLock" "$CRAWLER/fb_profile/SingletonCookie" "$CRAWLER/fb_profile/SingletonSocket"
fi

XVFB_PID=""
VNC_PID=""
cleanup() {
  [ -n "${VNC_PASSFILE:-}" ] && rm -f "$VNC_PASSFILE"
  [ -n "$VNC_PID" ] && kill "$VNC_PID" 2>/dev/null || true
  [ -n "$XVFB_PID" ] && kill "$XVFB_PID" 2>/dev/null || true
}
trap cleanup EXIT

Xvfb "$DISPLAY_NUM" -screen 0 1366x900x24 -nolisten tcp &
XVFB_PID=$!
sleep 1
VNC_SCOPE=(-localhost)
[ "${VNC_LOCALHOST_ONLY:-1}" = "0" ] && VNC_SCOPE=()

# Mat khau VNC ngau nhien moi lan (8 ky tu: gioi han cua VNC). Screen Sharing tren macOS bat buoc
# co mat khau. Dat VNC_PASSWORD neu muon co dinh. Luu vao file, khong dua len dong lenh.
VNC_PASSWORD="${VNC_PASSWORD:-$("$VENV/bin/python" -c 'import secrets; print(secrets.token_urlsafe(6)[:8])')}"
VNC_PASSFILE="$(mktemp)"
x11vnc -storepasswd "$VNC_PASSWORD" "$VNC_PASSFILE" >/dev/null 2>&1
x11vnc -display "$DISPLAY_NUM" "${VNC_SCOPE[@]}" -rfbport "$VNC_PORT" -forever -rfbauth "$VNC_PASSFILE" -quiet &
VNC_PID=$!

echo "VNC dang mo o localhost:$VNC_PORT tren server. Mat khau VNC: $VNC_PASSWORD"
echo "Tren may ban: ssh -L $VNC_PORT:localhost:$VNC_PORT <user>@<server>, roi mo VNC viewer toi localhost:$VNC_PORT"
cd "$CRAWLER"
DISPLAY="$DISPLAY_NUM" "$VENV/bin/python" "$CRAWLER/browser_login.py" "$@"
