#!/usr/bin/env bash
# Diem vao cua container crawler.
#   crawl [tham so run.py]   cao + gui mot lan (mac dinh), log trong output/_cron_logs/
#   login                    mo Xvfb + VNC (cong 5901) + Chromium de dang nhap Facebook bang tay
#   status                   in dong tom tat cua lan chay gan nhat
#   shell                    mo bash de xem xet
set -euo pipefail

# Volume va thu muc gan tu may chu co the thuoc root: sua quyen roi bo quyen root.
if [ "$(id -u)" = "0" ]; then
  chown crawler:crawler /app/output /app/fb_profile 2>/dev/null || true
  exec setpriv --reuid=crawler --regid=crawler --init-groups env HOME=/home/crawler "$0" "$@"
fi

# "docker compose run --rm crawler --dry-run": tham so bat dau bang "-" la tham so cua crawl
if [ $# -eq 0 ] || [ "${1#-}" != "$1" ]; then
  set -- crawl "$@"
fi
mode="$1"
shift
case "$mode" in
  crawl) exec /app/deploy/run_daily.sh "$@" ;;
  login) exec /app/deploy/login_vnc.sh "$@" ;;
  status) exec cat /app/output/_cron_logs/last_status.txt ;;
  shell) exec bash ;;
  *) echo "Lenh khong ho tro: $mode (dung crawl | login | status | shell)" >&2; exit 2 ;;
esac
