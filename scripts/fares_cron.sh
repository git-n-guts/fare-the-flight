#!/bin/bash
# Cron (no_agent): quét giá 6 chặng → cập nhật dashboard fare-the-flight.incredible.vn,
# rồi in ĐÚNG MỘT dòng trạng thái (cron no_agent gửi stdout nguyên văn về Slack).
# Toàn bộ chi tiết giá/không có chuyến/lỗi từng chặng nằm trên dashboard — KHÔNG dump
# báo cáo dài vào chat nữa.
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/$(id -u)/gdm/Xauthority}"
SCRIPT="$HOME/.hermes/scripts/fares_publish.py"
ERRLOG=/tmp/fares_cron.err
LOCK=/tmp/fares_cron.lock

exec 9>"$LOCK"
if ! flock -n 9; then
  echo "⏳ Vé máy bay: lần quét trước chưa xong, bỏ qua tick $(date '+%H:%M %d/%m')"
  exit 0
fi

# giữ màn hình :0 tỉnh (DPMS tắt / session khoá làm xdotool + clipboard fail)
xset s off >/dev/null 2>&1; xset -dpms >/dev/null 2>&1

OUT=$(python3 "$SCRIPT" --status 2>"$ERRLOG")
rc=$?

if [ -n "$OUT" ]; then
  printf '%s\n' "$OUT"
elif [ $rc -ne 0 ]; then
  printf '⚠️ Vé máy bay: quét lỗi (rc=%s) lúc %s — %s\n' \
    "$rc" "$(date '+%H:%M %d/%m')" "$(tail -n 1 "$ERRLOG" 2>/dev/null)"
else
  printf '⚠️ Vé máy bay: không có output lúc %s — xem %s\n' "$(date '+%H:%M %d/%m')" "$ERRLOG"
fi

# script luôn exit 0: dòng trạng thái ở trên đã là thông báo duy nhất,
# tránh Hermes gửi thêm alert lỗi thứ hai.
exit 0
