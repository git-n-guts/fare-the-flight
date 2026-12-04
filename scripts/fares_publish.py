#!/usr/bin/env python3
"""Thu thập giá vé Skyscanner cho 3 chặng HAN→SGN/DLI/CXR, xuất JSON theo mẫu
fares.sample.json và ghi vào web root của dashboard fare-the-flight.

Dùng lại toàn bộ logic scraper của skyscanner_check.py (Chrome thật + clipboard).
Chạy: python3 fares_publish.py [--quiet]
Kết quả: /home/ai-representation/fare-the-flight/fares.json
Exit code 0 = OK, khác 0 = lỗi (stdout 1 dòng lỗi ngắn để cron báo).
"""
import argparse, importlib.util, json, os, re, subprocess, sys, datetime, tempfile, time

# Đường dẫn có thể override bằng biến môi trường (mặc định = layout chuẩn của máy chạy).
SPEC = os.environ.get("SCRAPER_PATH", os.path.expanduser("~/.hermes/scripts/skyscanner_check.py"))
WEB = os.environ.get("WEB_ROOT", os.path.expanduser("~/fare-the-flight"))
HIST = os.environ.get("FARES_HISTORY", os.path.expanduser("~/.hermes/skyscanner/fares_history.json"))

ORIGIN = {"code": "HAN", "name": "Hà Nội"}
# Mỗi chặng có thể override điểm đi ("from") và danh sách ngày riêng ("dates");
# không khai báo thì dùng ORIGIN / DATES mặc định.
ROUTES = [
    {"code": "HAN", "name": "Hà Nội", "from": "CXR", "note": "Cam Ranh → Hà Nội."},
    {"code": "HPH", "name": "Hải Phòng", "from": "CXR", "note": "Cam Ranh → Hải Phòng."},
    {"code": "HAN", "name": "Hà Nội", "from": "DLI", "note": "Đà Lạt → Hà Nội."},
    {"code": "HPH", "name": "Hải Phòng", "from": "DLI", "note": "Đà Lạt → Hải Phòng."},
    {"code": "HAN", "name": "Hà Nội", "from": "SGN", "note": "Sài Gòn → Hà Nội."},
    {"code": "HPH", "name": "Hải Phòng", "from": "SGN", "note": "Sài Gòn → Hải Phòng."},
]
DATES = ["261213", "261214"]  # CN 13/12 và T2 14/12/2026
AIRPORTS = {"HAN": "Hà Nội", "SGN": "TP.HCM", "DLI": "Đà Lạt", "CXR": "Cam Ranh",
            "HPH": "Hải Phòng", "DAD": "Đà Nẵng", "PQC": "Phú Quốc", "HUI": "Huế"}
SLOTS = [{"key": "sang", "label": "Sáng"}, {"key": "trua", "label": "Trưa"}, {"key": "toi", "label": "Tối"}]
BAND2KEY = {"sáng": "sang", "trưa": "trua", "tối": "toi"}

DISPLAY = os.environ.get("DISPLAY", ":0")
XAUTH = os.environ.get("XAUTHORITY", f"/run/user/{os.getuid()}/gdm/Xauthority")
ENV = dict(os.environ, DISPLAY=DISPLAY, XAUTHORITY=XAUTH)


def load_scraper():
    spec = importlib.util.spec_from_file_location("sky", SPEC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def xdoz(*args):
    return subprocess.run(["xdotool", *args], capture_output=True, text=True, env=ENV).stdout.strip()


def keyring_dialog_open():
    """GNOME keyring bị khoá sau reboot → dialog modal chặn Chrome."""
    out = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True, env=ENV).stdout
    return "Authentication required" in out


def _dbus_env():
    return dict(ENV, DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/%d/bus" % os.getuid(),
                XDG_RUNTIME_DIR="/run/user/%d" % os.getuid())


def keyring_locked():
    """Trạng thái secret của Chrome cho việc giải mã cookie.

    False = có item Chrome trong collection ĐANG MỞ → Chrome start lại vẫn đọc được cookie, không cần unlock.
    True  = mọi item Chrome đều nằm trong collection đang KHOÁ → Chrome sẽ treo ở dialog.
    None  = không đọc được trạng thái (thiếu gdbus / bus chết) → caller fallback hành vi cũ.

    Dò theo item (`SearchItems({'app_id': 'com.google.Chrome'})`) chứ KHÔNG theo alias 'default':
    trên máy này alias default trỏ tới collection rỗng đang khoá, trong khi secret Chrome thật nằm
    trong collection `login` đã mở → xét alias sẽ báo khoá sai và pkill keyring vô ích.

    Chỉ đọc qua D-Bus — KHÔNG mở prompt, KHÔNG phá daemon đang chạy."""
    e = _dbus_env()
    try:
        r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.secrets",
                            "--object-path", "/org/freedesktop/secrets", "--method",
                            "org.freedesktop.Secret.Service.SearchItems",
                            "{'app_id': 'com.google.Chrome'}"],
                           env=e, capture_output=True, text=True, timeout=10)
        out = (r.stdout or "").strip()
        if "], [" in out:
            unlocked_part, locked_part = out.split("], [", 1)
            if "objectpath" in unlocked_part:
                return False
            if "objectpath" in locked_part:
                return True
            return None
        # không parse được → thử alias 'default' (hành vi cũ)
        r1 = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.secrets",
                             "--object-path", "/org/freedesktop/secrets", "--method",
                             "org.freedesktop.Secret.Service.ReadAlias", "default"],
                            env=e, capture_output=True, text=True, timeout=10)
        m = re.search(r"'([^']+)'", r1.stdout or "")
        if not m:
            return None
        r2 = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.secrets",
                             "--object-path", m.group(1), "--method",
                             "org.freedesktop.DBus.Properties.Get",
                             "org.freedesktop.Secret.Collection", "Locked"],
                            env=e, capture_output=True, text=True, timeout=10)
        out2 = r2.stdout or ""
        if "(<true>,)" in out2:
            return True
        if "(<false>,)" in out2:
            return False
        return None
    except Exception:
        return None


def unlock_keyring():
    """Mở khoá GNOME keyring. Mật khẩu lấy từ biến môi trường KEYRING_PASSWORD, hoặc dòng
    KEYRING_PASSWORD= trong ~/.hermes/.env. SUDO_PASSWORD= vẫn được chấp nhận (deprecated,
    sẽ bị bỏ) để không làm gãy máy đang chạy — nên chuyển sang KEYRING_PASSWORD.

    Chỉ pkill + --replace khi keyring THẬT SỰ đang khoá: pkill mỗi lần quét sẽ phá phiên
    keyring của các app khác đang dùng (Chrome/Evolution/...) và có thể tạo keyring mới rỗng."""
    locked = keyring_locked()
    if locked is False and not keyring_dialog_open():
        return True  # đã mở sẵn — không đụng vào daemon
    pw = os.environ.get("KEYRING_PASSWORD", "")
    envf = os.path.expanduser("~/.hermes/.env")
    if not pw and os.path.exists(envf):
        if os.stat(envf).st_mode & 0o077:
            print("⚠️ ~/.hermes/.env đang cho group/other đọc — chạy: chmod 600 ~/.hermes/.env",
                  file=sys.stderr)
        with open(envf) as f:
            vals = {}
            for line in f:
                for k in ("KEYRING_PASSWORD", "SUDO_PASSWORD"):
                    if line.startswith(k + "="):
                        vals[k] = line.split("=", 1)[1].strip().strip('"').strip("'")
        pw = vals.get("KEYRING_PASSWORD") or vals.get("SUDO_PASSWORD", "")
    if not pw:
        # GDM autologin mở khoá keyring 'login' bằng mật khẩu RỖNG → thử luôn chuỗi rỗng
        print("⚠️ không có KEYRING_PASSWORD — thử unlock keyring bằng mật khẩu rỗng", file=sys.stderr)
    e = _dbus_env()
    # Thử lần lượt: mật khẩu cấu hình, rồi chuỗi rỗng (GDM autologin). Dừng khi hết khoá.
    for cand in ([pw, ""] if pw else [""]):  # pw cấu hình trước, rồi rỗng (GDM autologin)
        subprocess.run(["pkill", "-f", "gnome-keyring-daemon"], env=e, capture_output=True)
        time.sleep(2)
        subprocess.run(["gnome-keyring-daemon", "--replace", "--unlock", "--daemonize",
                        "--components=secrets,pkcs11"], input=cand, text=True, env=e,
                       capture_output=True)
        time.sleep(2)
        if keyring_locked() is not True:
            return True
    print("⚠️ đã thử unlock keyring nhưng vẫn khoá (KEYRING_PASSWORD sai?)", file=sys.stderr)
    return False


def ensure_ready(sky):
    """Đảm bảo Chrome khoẻ: keyring mở, màn hình bật, trang kết quả load được."""
    os.environ.update(DISPLAY=DISPLAY, XAUTHORITY=XAUTH)
    # Keyring LUÔN được unlock (sau reboot GDM autologin không mở khoá keyring;
    # dialog "Authentication required" không hiện trong wmctrl nên detect không đáng tin)
    unlock_keyring()
    sky.wake_display()
    win = sky.ensure_chrome()
    # tắt bubble "Restore pages?" (Chrome crash / mất điện) để không cướp focus
    try:
        subprocess.run(["xdotool", "windowactivate", "--sync", win], env=ENV,
                       capture_output=True, timeout=10)
        subprocess.run(["xdotool", "key", "--clearmodifiers", "Escape"], env=ENV,
                       capture_output=True, timeout=10)
    except Exception:
        pass
    time.sleep(1)
    if sky.winname(win).lower().startswith("untitled"):
        # tab trắng kẹt → mở URL mồi rồi đóng
        try:
            sky.open_url("https://www.skyscanner.com.vn/")
        except Exception:
            pass
        ok = False
        for _ in range(25):
            time.sleep(2)
            if not sky.winname(win).lower().startswith("untitled"):
                ok = True
                break
        if not ok:
            # Chrome treo hẳn → kill rồi launch trực tiếp bằng URL
            subprocess.run(["pkill", "-9", "-f", getattr(sky, "CHROME_PROC", "/opt/google/chrome/chrome")], env=ENV)
            time.sleep(4)
            for f in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                try:
                    os.remove(os.path.join(os.path.expanduser("~/.config/google-chrome"), f))
                except OSError:
                    pass
            subprocess.Popen([getattr(sky, "CHROME", "/usr/bin/google-chrome"), "--profile-directory=Default",
                              "--no-first-run", "--no-default-browser-check",
                              "https://www.skyscanner.com.vn/"],
                             env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            for _ in range(45):
                time.sleep(2)
                w = sky.find_win()
                if w and "skyscanner" in sky.winname(w).lower():
                    win = w
                    break
    return win


def write_json_atomic(path, obj):
    """Ghi tmp rồi os.replace: crash/đầy đĩa giữa chừng không làm hỏng file đích."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # tmp bắt đầu bằng "." → nginx (rule chặn file ẩn) không bao giờ serve file dở dang
    tmp = os.path.join(os.path.dirname(path) or ".", "." + os.path.basename(path) + ".tmp")
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_history():
    """Đọc lịch sử; nếu file hỏng thì GIỮ LẠI bản hỏng (.corrupt-<ts>) thay vì âm thầm xoá."""
    if not os.path.exists(HIST):
        return []
    try:
        with open(HIST) as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
        raise ValueError("history không phải list")
    except Exception as e:
        bak = f"{HIST}.corrupt-{int(time.time())}"
        try:
            os.replace(HIST, bak)
        except OSError:
            pass
        print(f"⚠️ history hỏng ({e}); đã chuyển sang {bak}", file=sys.stderr)
        return []


def record_failed_run(now, t0, errors, cells_total=0):
    """Quét hỏng toàn bộ: KHÔNG ghi đè giá cũ bằng ô rỗng. Giữ fares/history cũ, chỉ cập nhật
    last_run để dashboard báo lỗi (generated_at giữ nguyên → pill 'Dữ liệu cũ' tự bật)."""
    old_path = os.path.join(WEB, "fares.json")
    try:
        with open(old_path) as f:
            cur = json.load(f)
    except Exception:
        return False
    cur["last_run"] = {"ts": now.isoformat(timespec="seconds"), "ok": False, "cells_filled": 0,
                       "cells_total": cells_total or (cur.get("last_run") or {}).get("cells_total", 0),
                       "duration_s": round(time.time() - t0, 1), "errors": errors[:20]}
    write_json_atomic(old_path, cur)
    return True


def iso_date(yymmdd):
    return f"20{yymmdd[0:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}"


def vnd(n):
    return f"{int(n):,}".replace(",", ".") + "₫"


def status_line(out, prev_filled=None):
    """Một dòng trạng thái duy nhất cho cron (Slack) — chi tiết đã nằm trên dashboard."""
    lr = out.get("last_run") or {}
    ts = datetime.datetime.fromisoformat(lr.get("ts") or out["generated_at"]).strftime("%H:%M %d/%m")
    filled, total = lr.get("cells_filled", 0), lr.get("cells_total", 0)
    errors = lr.get("errors") or []
    head = "✅" if (not errors and filled) else ("⚠️" if filled else "❌")
    parts = [f"{head} Vé máy bay {len(out['routes'])} chặng · quét {ts} · {filled}/{total} ô có giá"]
    # tụt mạnh so lần trước (captcha/scraper lỗi một phần) → cảnh báo ngay trên dòng status
    if prev_filled and filled < prev_filled * 0.7:
        parts.append(f"⚠️ tụt {prev_filled}→{filled} ô")

    best = None
    down = up = 0
    deepest = None
    for rt in out["routes"]:
        for f in rt["fares"]:
            for k in ("sang", "trua", "toi"):
                c = f.get(k)
                if not c or not c.get("price"):
                    continue
                if best is None or c["price"] < best[0]:
                    best = (c["price"], rt["id"])
                pv = c.get("prev")
                if pv:
                    d = c["price"] - pv
                    if d < 0:
                        down += 1
                        if deepest is None or d < deepest:
                            deepest = d
                    elif d > 0:
                        up += 1
    if best:
        parts.append(f"rẻ nhất {best[1].replace('-', '→')} {vnd(best[0])}")
    if down or up:
        bits = []
        if down:
            bits.append(f"{down}↓")
        if up:
            bits.append(f"{up}↑")
        parts.append(" ".join(bits))
    if errors:
        more = f" (+{len(errors) - 1} nữa)" if len(errors) > 1 else ""
        parts.append(f"lỗi: {errors[0]}{more}")
    parts.append("dashboard đã cập nhật")
    return " · ".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--status", action="store_true",
                    help="in 1 dòng trạng thái cho cron (chi tiết nằm trên dashboard)")
    args = ap.parse_args()
    t0 = time.time()
    now = datetime.datetime.now().astimezone()
    # giá lần chạy trước → prev cho từng ô (▲▼ trên dashboard)
    prev_map = {}
    prev_filled = None
    old_path = os.path.join(WEB, "fares.json")
    if os.path.exists(old_path):
        try:
            with open(old_path) as f:
                old = json.load(f)
            prev_filled = (old.get("last_run") or {}).get("cells_filled")
            for rt in old.get("routes", []):
                for f in rt.get("fares", []):
                    for k in ("sang", "trua", "toi"):
                        c = f.get(k)
                        if c and c.get("price"):
                            prev_map[(rt.get("id") or rt.get("code"), f.get("date"), k)] = c["price"]
        except Exception:
            prev_map = {}
    try:
        sky = load_scraper()
        win = ensure_ready(sky)
        routes_out = []
        errors = []
        for r in ROUTES:
            frm = r.get("from", ORIGIN["code"])
            dates = r.get("dates") or DATES
            fares = []
            for d in dates:
                try:
                    res = sky.one_date(win, frm, r["code"], d)
                except Exception as e:
                    if "CAPTCHA" in str(e):
                        raise
                    dd = iso_date(d)
                    errors.append(f"{frm}→{r['code']} {dd[8:10]}/{dd[5:7]}: {str(e)[:60]}")
                    res = {"bands": {}}
                bands = res.get("bands", {})
                row = {"date": iso_date(d)}
                for bkey, bdata in bands.items():
                    k = BAND2KEY.get(bkey)
                    if not k:
                        continue
                    row[k] = {"price": bdata["price"], "airline": bdata.get("airline", ""),
                              "dep": bdata.get("dep", "")}
                for k in ("sang", "trua", "toi"):
                    row.setdefault(k, None)
                fares.append(row)
            routes_out.append({"id": f"{frm}-{r['code']}", "code": r["code"], "name": r["name"],
                               "note": r["note"],
                               "origin": {"code": frm, "name": AIRPORTS.get(frm, frm)},
                               "fares": fares})

        for rt in routes_out:
            for f in rt["fares"]:
                for k in ("sang", "trua", "toi"):
                    row_cell = f.get(k)
                    if row_cell:
                        pv = prev_map.get((rt["id"], f["date"], k))
                        if pv:
                            row_cell["prev"] = pv

        # history: min mỗi chặng trong lần chạy này
        mins = {}
        for rt in routes_out:
            vals = [f[k]["price"] for f in rt["fares"] for k in ("sang", "trua", "toi")
                    if f.get(k)]
            if vals:
                mins[rt["id"]] = min(vals)
        cells_total = sum(len(rt["fares"]) * len(SLOTS) for rt in routes_out)
        cells_filled = sum(1 for rt in routes_out for f in rt["fares"] for sl in SLOTS
                           if (f.get(sl["key"]) or {}).get("price"))
        if cells_filled == 0:
            # không có giá nào → không ghi đè dữ liệu tốt bằng dữ liệu rỗng, không thêm điểm history rỗng
            msg = "; ".join(errors[:3]) or "không ô nào có giá"
            record_failed_run(now, t0, errors or [msg], cells_total)
            if args.status:
                print(f"❌ Vé máy bay: quét xong nhưng 0/{cells_total} ô có giá lúc "
                      f"{now.strftime('%H:%M %d/%m')} — {msg[:140]} · giữ dữ liệu cũ")
            else:
                print(f"⚠️ 0/{cells_total} ô có giá, giữ dữ liệu cũ: {msg}")
            return 0
        history = load_history()
        history.append({"t": now.replace(minute=0, second=0, microsecond=0).isoformat(), "min": mins})
        history = history[-400:]
        write_json_atomic(HIST, history)

        last_run = {
            "ts": now.isoformat(timespec="seconds"),
            "ok": not errors,
            "cells_filled": cells_filled,
            "cells_total": cells_total,
            "duration_s": round(time.time() - t0, 1),
            "errors": errors,
        }

        out = {
            "generated_at": now.isoformat(timespec="seconds"),
            "interval_minutes": 720,
            "demo_history": False,
            "origin": ORIGIN,
            "slots": SLOTS,
            "routes": routes_out,
            "history": history[-169:],
            "last_run": last_run,
        }
        write_json_atomic(os.path.join(WEB, "fares.json"), out)
        if args.status:
            print(status_line(out, prev_filled))
        elif not args.quiet:
            print("OK", now.strftime("%F %T"), mins)
        return 0
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        try:
            record_failed_run(now, t0, [msg[:160]])
        except Exception:
            pass
        if args.status:
            print(f"❌ Vé máy bay: quét thất bại lúc {now.strftime('%H:%M %d/%m')} — {msg[:160]}")
            return 0
        print(f"⚠️ fares update failed: {msg}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
