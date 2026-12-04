# Fare the Flight ✈️

Theo dõi giá vé máy bay **một chiều** trên Skyscanner Việt Nam cho 6 chặng về Hà Nội / Hải Phòng,
xuất ra một **dashboard tĩnh** (1 file HTML) tự cập nhật theo lịch.

- **Live:** <https://fare-the-flight.incredible.vn>
- **Dữ liệu:** `fares.json` (giá từng khung giờ sáng/trưa/tối + lịch sử giá rẻ nhất theo từng lần quét)
- **Không backend, không database:** nginx serve file tĩnh, cron ghi đè `fares.json`.

---

## 1. Kiến trúc

```
            cron (0 8,13,20 * * *)
                     │
             scripts/fares_cron.sh
                     │  flock · wake display · gọi fares_publish.py --status
                     ▼
            scripts/fares_publish.py
                     │  load scraper module, vòng lặp route × ngày
                     ▼
            scripts/skyscanner_check.py
                     │  điều khiển Chrome THẬT trên DISPLAY=:0
                     │  (xdotool + clipboard: Ctrl+A / Ctrl+C / xclip)
                     ▼
             text trang kết quả ──regex──▶ {price, airline, dep}
                     │
        ┌────────────┴─────────────┐
        ▼                          ▼
  ~/.hermes/skyscanner/       fare-the-flight/
  fares_history.json          fares.json   ← ghi đè mỗi lần quét
  (lịch sử, giữ 400 điểm)          │
                                   ▼
                        index.html (fetch fares.json?t=… mỗi 5')
                                   │
                        nginx:alpine (127.0.0.1:8096)
                                   │
                        Cloudflare Tunnel → fare-the-flight.incredible.vn
```

**Vì sao phải dùng Chrome thật:** Skyscanner chặn bằng PerimeterX captcha "nhấn và giữ".
Mọi browser tự động (headless, Playwright/CDP, kể cả copy profile) đều bị chặn — chỉ session
Chrome thật đã đăng nhập & warm cookie mới qua được. Vì vậy scraper **không** dùng CDP mà
điều khiển cửa sổ Chrome đang chạy bằng `xdotool`, rồi đọc nội dung bằng clipboard
(deterministic, không cần OCR).

---

## 2. Thành phần

| Đường dẫn | Vai trò |
|---|---|
| `index.html` | Dashboard: KPI hero + KPI từng chặng, heatmap theo ngày × khung giờ, 2 line chart (theo ngày bay & theo lần quét), bảng full, dark mode, tooltip. Tự re-fetch `fares.json` theo `interval_minutes` (5–60 phút, không reload cả trang), cảnh báo "dữ liệu cũ" khi `generated_at` quá hạn. |
| `fares.json` | Dữ liệu mới nhất (đang được track để clone về là xem được ngay). Bị cron ghi đè trên máy chạy. |
| `scripts/skyscanner_check.py` | Scraper lõi: mở URL Skyscanner, bóc text trang kết quả, parse giá theo 3 khung giờ, lưu lịch sử. Có CLI dùng độc lập. |
| `scripts/fares_publish.py` | Batch cho 6 chặng: gọi scraper, dựng `fares.json` theo schema, append lịch sử, gắn `prev` (giá lần trước) cho từng ô, in 1 dòng status. |
| `scripts/fares_cron.sh` | Wrapper cron (`no_agent`): `flock` chống chồng lấn, giữ màn hình :0 tỉnh (DPMS), gọi `fares_publish.py --status`, luôn `exit 0` để cron chỉ gửi đúng 1 dòng. |
| `tests/test_publish.py` | Test offline (stdlib, không cần Chrome): `python3 -m unittest discover -s tests -v`. |
| `nginx.conf` | **Allowlist**: chỉ serve `/`, `index.html`, `fares.json`, `legacy/index.simple.html`; mọi path khác 404 (scripts/, README, .git... không lộ). Có gzip + security headers. |
| `docker-compose.yml` | Chạy dashboard bằng `nginx:alpine`, bind-mount repo read-only, `127.0.0.1:8096`. |
| `legacy/index.simple.html` | Bản dashboard đơn giản đầu tiên (fallback). |

---

## 3. Yêu cầu môi trường

- Linux desktop có **X11 session thật** + Chrome đã đăng nhập Skyscanner (profile thật).
- `xdotool`, `xclip`, `wmctrl`, ImageMagick (`import`), `python3` ≥ 3.9.
- Mật khẩu mở keyring: biến môi trường `KEYRING_PASSWORD` hoặc dòng `KEYRING_PASSWORD=` trong `~/.hermes/.env` (`chmod 600`). `SUDO_PASSWORD=` còn được chấp nhận nhưng **deprecated**.
- Gnome keyring đã unlock (nếu không Chrome treo ở dialog "Authentication required").
- Python: chỉ stdlib (không cần `pip install`).

---

## 4. Chạy tay

```bash
# Scraper 1 ngày
python3 scripts/skyscanner_check.py --from HAN --to SGN --date 261213

# Nhiều ngày cụ thể (YYMMDD, cách phẩy)
python3 scripts/skyscanner_check.py --from DLI --to HAN --dates 261213,261214

# 7 ngày tuần sau, chỉ T3–T5 (0=T2 … 6=CN)
python3 scripts/skyscanner_check.py --from HAN --to SGN --nextweek --weekdays 1,2,3

# Batch 6 chặng → fares.json (đường dẫn lấy từ config trong file)
python3 scripts/fares_publish.py            # in log chi tiết
python3 -m unittest discover -s tests -v    # test offline
python3 scripts/fares_publish.py --status   # in đúng 1 dòng cho cron
```

Biến môi trường override đường dẫn (mặc định = layout chuẩn `~/.hermes/...` + `~/fare-the-flight/`):

```bash
SCRAPER_PATH=... FARES_HISTORY=... WEB_ROOT=/var/www/fare-the-flight python3 scripts/fares_publish.py
```

Mã sân bay hỗ trợ: `HAN` Hà Nội · `SGN` TP.HCM · `DAD` Đà Nẵng · `CXR` Cam Ranh ·
`PQC` Phú Quốc · `DLI` Đà Lạt · `HPH` Hải Phòng · `HUI` Huế.

---

## 5. Cấu hình chặng / ngày

Sửa trực tiếp trong `scripts/fares_publish.py` — **không tạo job cron mới** khi đổi lịch:

```python
ROUTES = [
    {"code": "HAN", "name": "Hà Nội",    "from": "CXR", "note": "Cam Ranh → Hà Nội."},
    {"code": "HPH", "name": "Hải Phòng", "from": "DLI", "dates": ["270129"]},   # override riêng
    ...
]
DATES = ["261213", "261214"]  # YYMMDD — dùng cho route không khai báo "dates" riêng
```

Mỗi route có `id = <from>-<code>` (vd `CXR-HAN`). Lịch sử, ô `prev` và series chart đều key
theo `id`, **không** key theo `code` — vì mã đích bị lặp (HAN/HPH xuất hiện nhiều lần), key
theo `code` sẽ khiến các chặng cùng đích ghi đè nhau.

---

## 6. Tự động hoá

Cron `no_agent` (Hermes/`cron`), `0 8,13,20 * * *`:

```
$HOME/.hermes/scripts/fares_cron.sh
```

- 1 lần quét = 12 ô (6 chặng × 2 ngày), ~3–4 phút.
- `flock /tmp/fares_cron.lock` → tick sau không chồng lấn với tick trước.
- Script **luôn** `exit 0`; stdout là một dòng duy nhất, ví dụ:

```
✅ Vé máy bay 6 chặng · quét 08:00 04/12 · 35/36 ô có giá · rẻ nhất CXR→HAN 889.773₫ · 12↓ 17↑ · dashboard đã cập nhật
```

Chi tiết (giá từng khung, hãng, giờ bay, ▼▲ so lần trước, ô không có chuyến, lỗi từng chặng)
nằm trên dashboard, **không** dump vào chat.

> Chỉ nên có **một** actor quét: hai job cùng cào 6 chặng = trùng việc + tranh Chrome.

---

## 7. Triển khai dashboard

```bash
docker compose up -d          # nginx:alpine, 127.0.0.1:8096, bind-mount repo :ro
curl -s http://127.0.0.1:8096/ | head -3
```

`index.html` fetch `fares.json` **tương đối** → phải cùng thư mục. Nếu đổi hostname, thêm
ingress vào Cloudflare Tunnel (remote-managed trên dashboard Zero Trust) trỏ về `:8096`:

```
<host>.<domain>  →  http://127.0.0.1:8096
```

Lưu ý: tunnel remote-managed — path chưa khai báo sẽ trả 404 dù `localhost:8096` vẫn 200.

---

## 8. Schema `fares.json`

```jsonc
{
  "generated_at": "2026-12-04T08:00:44+07:00",
  "interval_minutes": 720,          // chu kỳ quét → ngưỡng cảnh báo "dữ liệu cũ"
  "demo_history": false,
  "origin": {"code": "HAN", "name": "Hà Nội"},
  "slots": [{"key": "sang", "label": "Sáng"}, {"key": "trua", "label": "Trưa"}, {"key": "toi", "label": "Tối"}],
  "routes": [{
    "id": "CXR-HAN", "code": "HAN", "name": "Hà Nội",
    "origin": {"code": "CXR", "name": "Cam Ranh"},
    "fares": [
      {"date": "2026-12-13",
       "sang": {"price": 902181, "airline": "VietJet Air", "dep": "08:45", "prev": 902181},
       "trua": {"price": 2212683, "airline": "Sun PhuQuoc Airways", "dep": "..."},
       "toi":  null}                 // null = không có chuyến trong khung đó
    ]
  }],
  "history": [{"t": "...", "min": {"CXR-HAN": 1539978, "...": 0}}],
  "last_run": {"ts": "...", "ok": true, "cells_filled": 35, "cells_total": 36, "duration_s": 214, "errors": []}
}
```

Giá là **all-in** (đã gồm thuế phí), lấy từ "Tổng chi phí" trên card kết quả — không dùng giá
sidebar "từ … ₫".

---

## 9. Pitfalls (đã gặp thật)

- **Session :0 tự khoá sau idle** → `xdotool`/clipboard fail, scraper báo `about:blank?`.
  Tắt khoá màn hình: `gsettings set org.gnome.desktop.screensaver lock-enabled false`
  (vẫn cho blank DPMS). Script có `wake_display()` mỗi lần chạy.
- **Gnome keyring locked sau reboot** → Chrome treo ở dialog "Authentication required" (dialog này
  không xuất hiện trong `wmctrl -l`, không detect được bằng `xdotool search`). Pipeline **probe** vị trí
  secret Chrome qua D-Bus (`SearchItems({'app_id': 'com.google.Chrome'})`, chỉ đọc, không prompt): có item
  trong collection đang mở ⇒ không đụng daemon. Chỉ khi mọi item Chrome đều khoá mới `pkill` +
  `--replace --unlock` (thử `KEYRING_PASSWORD` rồi mật khẩu rỗng của GDM autologin), probe lại và cảnh
  báo nếu vẫn khoá. Đừng probe theo alias `default`: alias có thể trỏ tới collection rỗng đang khoá trong
  khi secret thật nằm ở collection `login`.
- **SingletonSocket stale** → handoff `google-chrome <url>` treo tới timeout. Luôn set
  `TMPDIR=/tmp` khi launch Chrome, và xoá `Singleton*` chỉ khi Chrome **không** chạy.
- **Launch Chrome bằng URL** (`google-chrome "<url>"`), không gõ URL bằng `xdotool` — gõ vào cửa sổ
  vừa mở hay kẹt `about:blank`.
- **Validate ngày sau khi copy**: phải thấy `"<ngày> thg"` trong text, nếu không là đọc nhầm tab cũ
  (race khi chuyển ngày) → retry.
- **Quét hỏng toàn bộ (0 ô có giá / CAPTCHA)**: `fares.json` giữ nguyên giá cũ, chỉ `last_run` được cập nhật (dashboard hiện ❌ + pill "Dữ liệu cũ"); history không thêm điểm rỗng.
- **Khung giờ trống là bình thường** (chuyến nội địa hay chỉ có sáng/tối).
- Chrome thật bị script chiếm focus mỗi lần quét → cadence thấp (2–3 lần/ngày).

---

## License

MIT.
