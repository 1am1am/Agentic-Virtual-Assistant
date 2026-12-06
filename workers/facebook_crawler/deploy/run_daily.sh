#!/usr/bin/env bash
# Chay crawler mot lan tren server Linux khong man hinh. Cron goi file nay (xem crontab.example).
# Chromium chay CO CUA SO tren man hinh ao (xvfb-run): headless bi Facebook dang xuat phien.
# Tham so them duoc chuyen thang cho run.py, vi du: run_daily.sh --max-posts 10
# Trong Docker, docker_entrypoint.sh goi file nay voi VENV=/usr/local.
set -euo pipefail

CRAWLER="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$CRAWLER/../.." && pwd)"
VENV="${VENV:-$REPO/.venv-bot}"
LOG_DIR="$CRAWLER/output/_cron_logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/$(date +%Y-%m-%d_%H%M%S)_$$.log"

# Khong cho hai lan chay chong nhau, va khong chay khi dang dang nhap qua VNC (dung chung fb_profile/).
exec 9>"$CRAWLER/output/.crawler.lock"
if ! flock -n 9; then
  echo "$(date -Is) dang co lan chay hoac phien dang nhap khac, bo qua" >>"$LOG_DIR/skipped.log"
  exit 0
fi

find "$LOG_DIR" -name '*.log' -mtime +30 -delete  # giu log 30 ngay

# Trong Docker moi lan chay la mot hostname moi, nen file khoa Chromium sot lai (lan truoc bi tat
# ngang) bi coi la "may khac dang dung profile" va Chromium tu choi mo. Da giu khoa flock o tren,
# nen khong co lan chay nao khac dang dung profile: xoa khoa cu la an toan.
if [ "${CLEAR_STALE_PROFILE_LOCK:-0}" = "1" ]; then
  rm -f "$CRAWLER/fb_profile/SingletonLock" "$CRAWLER/fb_profile/SingletonCookie" "$CRAWLER/fb_profile/SingletonSocket"
fi

cd "$CRAWLER"
status=0
xvfb-run -a --server-args="-screen 0 1366x900x24" \
  "$VENV/bin/python" "$CRAWLER/run.py" "$@" >>"$LOG" 2>&1 || status=$?

# Mot dong tom tat de xem nhanh: cat output/_cron_logs/last_status.txt
if grep -q "Phien dang nhap da het" "$LOG"; then
  summary="CAN DANG NHAP LAI (chay deploy/login_vnc.sh)"
else
  summary="$(grep -A1 'TONG KET' "$LOG" | tail -n1 || true)"
fi
echo "$(date -Is) exit=$status $summary log=$LOG" >"$LOG_DIR/last_status.txt"
cat "$LOG_DIR/last_status.txt"
exit "$status"
