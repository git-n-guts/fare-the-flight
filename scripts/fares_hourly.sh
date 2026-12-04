#!/bin/bash
# Hourly: cào giá vé HAN->SGN/DLI/CXR (4 ngày 12/2026) → fares.json cho dashboard
# fare-the-flight.incredible.vn. Im lặng khi OK; chỉ in khi lỗi (cron chỉ gửi stdout).
export DISPLAY=:0
export XAUTHORITY=/run/user/1000/gdm/Xauthority
LOCK=/tmp/fares_cron.lock
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "⚠️ fares: lần chạy trước chưa xong, bỏ qua tick này"
  exit 0
fi
# giữ Chrome tỉnh (không để DPMS tắt) trước khi cào
xset s off >/dev/null 2>&1; xset -dpms >/dev/null 2>&1
python3 "$HOME/.hermes/scripts/fares_publish.py" --quiet
rc=$?
if [ $rc -ne 0 ]; then
  echo "⚠️ fares update failed (rc=$rc) lúc $(date '+%F %T') — xem ~/.hermes/logs nếu lặp lại"
fi
exit 0
