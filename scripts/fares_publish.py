#!/usr/bin/env python3
"""Thu thập giá vé Skyscanner cho 3 chặng HAN→SGN/DLI/CXR, xuất JSON theo mẫu
fares.sample.json và ghi vào web root của dashboard fare-the-flight.

Dùng lại toàn bộ logic scraper của skyscanner_check.py (Chrome thật + clipboard).
Chạy: python3 fares_publish.py [--quiet]
Kết quả: /home/ai-representation/fare-the-flight/fares.json
Exit code 0 = OK, khác 0 = lỗi (stdout 1 dòng lỗi ngắn để cron báo).
"""
import argparse, importlib.util, json, os, subprocess, sys, datetime, tempfile, time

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


def unlock_keyring():
    pw = ""
    envf = os.path.expanduser("~/.hermes/.env")
    with open(envf) as f:
        for line in f:
            if line.startswith("SUDO_PASSWORD="):
                pw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not pw:
        return False
    e = dict(ENV, DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/%d/bus" % os.getuid(),
             XDG_RUNTIME_DIR="/run/user/%d" % os.getuid())
    subprocess.run(["pkill", "-f", "gnome-keyring-daemon"], env=e, capture_output=True)
    import time; time.sleep(2)
    subprocess.run(["gnome-keyring-daemon", "--replace", "--unlock", "--daemonize",
                    "--components=secrets,pkcs11"], input=pw, text=True, env=e, capture_output=True)
    time.sleep(2)
    return True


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
            subprocess.run(["pkill", "-9", "-f", "/opt/google/chrome/[c]hrome"], env=ENV)
            time.sleep(4)
            for f in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                try:
                    os.remove(os.path.join(os.path.expanduser("~/.config/google-chrome"), f))
                except OSError:
                    pass
            subprocess.Popen(["/usr/bin/google-chrome", "--profile-directory=Default",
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


def iso_date(yymmdd):
    return f"20{yymmdd[0:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}"


def vnd(n):
    return f"{int(n):,}".replace(",", ".") + "₫"


def status_line(out):
    """Một dòng trạng thái duy nhất cho cron (Slack) — chi tiết đã nằm trên dashboard."""
    lr = out.get("last_run") or {}
    ts = datetime.datetime.fromisoformat(lr.get("ts") or out["generated_at"]).strftime("%H:%M %d/%m")
    filled, total = lr.get("cells_filled", 0), lr.get("cells_total", 0)
    errors = lr.get("errors") or []
    head = "✅" if (not errors and filled) else ("⚠️" if filled else "❌")
    parts = [f"{head} Vé máy bay {len(out['routes'])} chặng · quét {ts} · {filled}/{total} ô có giá"]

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
    old_path = os.path.join(WEB, "fares.json")
    if os.path.exists(old_path):
        try:
            old = json.load(open(old_path))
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
        history = []
        if os.path.exists(HIST):
            try:
                history = json.load(open(HIST))
            except Exception:
                history = []
        history.append({"t": now.replace(minute=0, second=0, microsecond=0).isoformat(), "min": mins})
        history = history[-400:]
        os.makedirs(os.path.dirname(HIST), exist_ok=True)
        json.dump(history, open(HIST, "w"), ensure_ascii=False, indent=1)

        cells_total = sum(len(rt["fares"]) * len(SLOTS) for rt in routes_out)
        cells_filled = sum(1 for rt in routes_out for f in rt["fares"] for sl in SLOTS
                           if (f.get(sl["key"]) or {}).get("price"))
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
        os.makedirs(WEB, exist_ok=True)
        tmp = os.path.join(WEB, ".fares.json.tmp")
        with open(tmp, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(WEB, "fares.json"))
        if args.status:
            print(status_line(out))
        elif not args.quiet:
            print("OK", now.strftime("%F %T"), mins)
        return 0
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        if args.status:
            print(f"❌ Vé máy bay: quét thất bại lúc {now.strftime('%H:%M %d/%m')} — {msg[:160]}")
            return 0
        print(f"⚠️ fares update failed: {msg}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
