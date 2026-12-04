#!/usr/bin/env python3
"""Skyscanner VN flight-price checker via the logged-in real Chrome (xdotool + clipboard).

Drives the user's real Chrome window on DISPLAY :0 (warm PerimeterX session), navigates
to a one-way results URL, copies page text (Ctrl+A Ctrl+C) and parses the flight cards
deterministically. Cheapest fare per time band (sang/trua/toi) is computed and stored.

Usage:
  check.py --from HAN --to SGN --date 261109            # single day
  check.py --from HAN --to SGN --week 261109            # 7 days from that Monday
  options: --store PATH  --quiet  --dry-run
"""
import argparse, json, os, re, subprocess, sys, time, datetime

DISPLAY = os.environ.get("DISPLAY", ":0")
XAUTH = os.environ.get("XAUTHORITY", f"/run/user/{os.getuid()}/gdm/Xauthority")
ENV = dict(os.environ, DISPLAY=DISPLAY, XAUTHORITY=XAUTH)
STORE = os.path.expanduser("~/.hermes/skyscanner/history.json")
UA_URL = ("https://www.skyscanner.com.vn/transport/flights/{frm}/{to}/{date}/"
          "?adultsv2=1&cabinclass=economy&rtn=0&preferdirects=false"
          "&outboundaltsenabled=false&inboundaltsenabled=false")
BANDS = [("sáng", 0, 11), ("trưa", 12, 17), ("tối", 18, 23)]
CAPTCHA_MARK = "người hay người máy"


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, env=ENV, **kw)


def wake_display():
    """Bật lại màn hình :0 nếu đang blank/DPMS off (nguyên nhân chính làm cron fail khi idle)."""
    run(["xset", "s", "off"])
    run(["xset", "-dpms"])
    run(["xset", "dpms", "force", "on"])
    run(["xdotool", "mousemove", "400", "300"])
    run(["xdotool", "mousemove", "500", "350"])
    time.sleep(1.5)


def find_win():
    for cls in ("google-chrome", "Google-chrome", "chrome"):
        out = run(["xdotool", "search", "--onlyvisible", "--class", cls]).stdout.split()
        if out:
            return out[0]
    out = run(["xdotool", "search", "--onlyvisible", "--name", "Chrome"]).stdout.split()
    return out[0] if out else None


def winname(win):
    return run(["xdotool", "getwindowname", win]).stdout.strip()


def key(win, k):
    run(["xdotool", "key", "--window", win, "--clearmodifiers", k])


def _find_chrome():
    """Binary Chrome: CHROME_BIN > các vị trí phổ biến. Máy này dùng /usr/bin/google-chrome."""
    for c in (os.environ.get("CHROME_BIN"), "/usr/bin/google-chrome",
              "/usr/bin/google-chrome-stable", "/opt/google/chrome/google-chrome",
              "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if c and os.path.exists(c):
            return c
    return "google-chrome"


CHROME = _find_chrome()
# Chuỗi để pgrep/pkill nhận diện tiến trình Chrome thật (override nếu Chrome nằm chỗ khác).
CHROME_PROC = os.environ.get("CHROME_PROC", "/opt/google/chrome/chrome")
PROFILE_DIR = os.path.expanduser("~/.config/google-chrome")
# Chrome đặt SingletonSocket trong $TMPDIR; hermes scratch bị prune 24h → socket biến mất
# → lần launch sau treo 90s khi handoff URL. Ép chrome dùng /tmp cho ổn định.
CHROME_ENV = dict(ENV, TMPDIR="/tmp")


def _clear_singletons():
    for f in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.remove(os.path.join(PROFILE_DIR, f))
        except OSError:
            pass


def chrome_running():
    return bool(subprocess.run(["pgrep", "-f", CHROME_PROC],
                               capture_output=True, text=True).stdout.strip())


def ensure_chrome(timeout=40):
    """Return a Chrome window id, launching the real profile if none is running."""
    win = find_win()
    if win:
        return win
    # launch real profile (warm cookies) headed on :0
    if not chrome_running():
        _clear_singletons()
    subprocess.Popen([CHROME, "--profile-directory=Default",
                      "--no-first-run", "--no-default-browser-check", "about:blank"],
                     env=CHROME_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    t0 = time.time()
    while time.time() - t0 < timeout:
        win = find_win()
        if win:
            time.sleep(3)
            return win
        time.sleep(2)
    raise RuntimeError("Không mở được Chrome")


def list_wins():
    return run(["xdotool", "search", "--onlyvisible", "--class", "google-chrome"]).stdout.split()


def open_url(url):
    """Ask the running Chrome (real profile) to open url in a new tab — Chrome navigates itself,
    no fragile xdotool typing. Returns immediately."""
    try:
        subprocess.run([CHROME, "--profile-directory=Default",
                        "--no-first-run", "--no-default-browser-check", url],
                       env=CHROME_ENV, capture_output=True, timeout=90)
        return
    except subprocess.TimeoutExpired:
        # Handoff sang instance đang chạy bị treo (socket stale) → relaunch sạch với URL.
        subprocess.run(["pkill", "-9", "-f", CHROME_PROC], env=ENV)
        time.sleep(3)
        _clear_singletons()
        subprocess.Popen([CHROME, "--profile-directory=Default",
                          "--no-first-run", "--no-default-browser-check", url],
                         env=CHROME_ENV, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(5)


def fetch_text(win, url, wait=50):
    """Open url via Chrome, wait for the results page window, copy its text."""
    open_url(url)
    t0 = time.time()
    target = None
    while time.time() - t0 < wait:
        for w in list_wins():
            nm = winname(w).lower()
            if CAPTCHA_MARK in nm:
                raise RuntimeError("CAPTCHA")
            bare = nm.replace("- google chrome", "").strip()
            if ("chuyến bay" in nm or "vé máy bay" in nm or "giá rẻ" in nm) and bare != "skyscanner":
                target = w
                break
        if target:
            break
        time.sleep(2)
    if not target:
        raise RuntimeError("không thấy trang kết quả (about:blank?)")
    run(["xdotool", "windowactivate", "--sync", target])
    time.sleep(10)  # let all airlines' cards render before copying
    key(target, "Escape")
    time.sleep(0.3)
    key(target, "ctrl+a")
    time.sleep(0.9)
    key(target, "ctrl+c")
    time.sleep(1.3)
    txt = run(["xclip", "-selection", "clipboard", "-o"]).stdout
    title = winname(target)
    key(target, "ctrl+w")  # close the results tab
    time.sleep(0.4)
    return txt, title


CARD_RE = re.compile(r"Tùy chọn chuyến bay \d+:\s*Tổng chi phí\s*([\d\.]+)\s*₫")
DEP_RE = re.compile(r"Khởi hành từ .*? lúc (\d{2}:\d{2}), đến .*? lúc (\d{2}:\d{2})")


def parse_cards(text):
    if CAPTCHA_MARK in text:
        raise RuntimeError("CAPTCHA")
    lines = text.splitlines()
    cards = []
    for i, ln in enumerate(lines):
        m = CARD_RE.search(ln)
        if not m:
            continue
        price = int(m.group(1).replace(".", ""))
        airline = ""
        for j in range(i - 1, max(i - 6, -1), -1):
            s = lines[j].strip()
            if s and "Tùy chọn" not in s and "Tổng chi phí" not in s:
                airline = s
                break
        dep = arr = None
        for k in range(i, min(i + 8, len(lines))):
            md = DEP_RE.search(lines[k])
            if md:
                dep, arr = md.group(1), md.group(2)
                break
        if dep:
            cards.append(dict(airline=airline, dep=dep, arr=arr, price=price))
    return cards


def band_of(hhmm):
    h = int(hhmm.split(":")[0])
    for name, a, b in BANDS:
        if a <= h <= b:
            return name
    return "khác"


def summarize(cards):
    best = {}
    for c in cards:
        b = band_of(c["dep"])
        if b not in best or c["price"] < best[b]["price"]:
            best[b] = c
    return best


def store_append(rec, path=STORE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = []
    if os.path.exists(path):
        try:
            data = json.load(open(path))
        except Exception:
            data = []
    data.append(rec)
    data = data[-2000:]
    json.dump(data, open(path, "w"), ensure_ascii=False, indent=1)


def one_date(win, frm, to, date):
    url = UA_URL.format(frm=frm.lower(), to=to.lower(), date=date)
    last = None
    dd = int(date[4:6])
    for attempt in range(3):
        try:
            txt, title = fetch_text(win, url, wait=45 if attempt == 0 else 55)
            # (?<!\d): "1 thg" không được khớp nhầm "11 thg"/"21 thg"
            if not re.search(rf"(?<!\d){dd} (thg|tháng)", txt):
                last = f"đọc nhầm trang (không thấy ngày {dd})"
                time.sleep(5)
                continue
            cards = parse_cards(txt)
            if cards:
                best = summarize(cards)
                return dict(url=url, title=title, n_cards=len(cards),
                            bands={k: {"price": v["price"], "airline": v["airline"],
                                       "dep": v["dep"], "arr": v["arr"]} for k, v in best.items()},
                            cheapest=min(cards, key=lambda c: c["price"]))
            last = f"Không parse được card (title={title[:50]!r})"
        except RuntimeError as e:
            if str(e) == "CAPTCHA":
                raise
            last = str(e)
        time.sleep(4)
    raise RuntimeError(last or "unknown")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", required=True)
    ap.add_argument("--to", dest="to", required=True)
    ap.add_argument("--date", help="YYMMDD single day")
    ap.add_argument("--dates", help="danh sách YYMMDD cách phẩy, vd '261115,261116'")
    ap.add_argument("--week", help="YYMMDD Monday start, checks 7 days")
    ap.add_argument("--nextweek", action="store_true", help="7 ngày của tuần sau (Mon-Sun)")
    ap.add_argument("--weekdays", help="lọc thứ trong tuần: 1=T3,2=T4,3=T5,4=T6,5=T7,6=CN,0=T2 (vd '1,2,3')")
    ap.add_argument("--store", default=STORE)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--report", action="store_true",
                    help="in tin nhắn WhatsApp ngắn; chỉ in khi có thay đổi/mức rẻ mới (trừ khi --always)")
    ap.add_argument("--always", action="store_true", help="với --report: luôn in")
    args = ap.parse_args()

    dates = []
    if args.nextweek:
        today = datetime.date.today()
        nxt_mon = today + datetime.timedelta(days=(7 - today.weekday()) % 7 or 7)
        dates = [(nxt_mon + datetime.timedelta(days=i)).strftime("%y%m%d") for i in range(7)]
    elif args.week:
        base = datetime.datetime.strptime(args.week, "%y%m%d")
        dates = [(base + datetime.timedelta(days=i)).strftime("%y%m%d") for i in range(7)]
    elif args.date:
        dates = [args.date]
    elif args.dates:
        dates = [x.strip() for x in args.dates.split(",") if x.strip()]
    else:
        sys.exit("cần --date / --dates / --week hoặc --nextweek")

    if args.weekdays:
        want = {int(x) for x in args.weekdays.split(",") if x.strip() != ""}
        dates = [d for d in dates if datetime.datetime.strptime(d, "%y%m%d").weekday() in want]
        if not dates:
            sys.exit("--weekdays lọc rỗng")

    win = ensure_chrome()
    results = []
    for d in dates:
        wake_display()
        try:
            r = one_date(win, args.frm, args.to, d)
            r["date"] = d
            r["ts"] = datetime.datetime.now().isoformat(timespec="seconds")
            r["route"] = f"{args.frm}-{args.to}"
            store_append(r, args.store)
            results.append(r)
            if not args.quiet and not args.report:
                print(f"OK {d}: {r['n_cards']} cards, bands=" +
                      json.dumps({k: v['price'] for k, v in r['bands'].items()}, ensure_ascii=False))
        except Exception as e:
            err = dict(date=d, ts=datetime.datetime.now().isoformat(timespec="seconds"),
                       route=f"{args.frm}-{args.to}", error=str(e)[:200])
            store_append(err, args.store)
            results.append(err)
            print(f"ERR {d}: {str(e)[:120]}", file=sys.stderr)

    if args.report:
        msg = build_report(results, args.store, args.always)
        if msg:
            print(msg)
    else:
        print(json.dumps(results, ensure_ascii=False))


def build_report(results, store_path, always=False):
    ok = [r for r in results if r.get("bands")]
    if not ok:
        errs = " | ".join(r.get("error", "") for r in results)[:160]
        route_disp = (results[0].get("route", "") if results else "").replace("-", "→")
        return (f"⚠️ Skyscanner: không lấy được giá {route_disp}.\n{errs}\n"
                "(Có thể cần giải CAPTCHA 'nhấn và giữ' trên Chrome.)")

    def d(ymd):
        return datetime.datetime.strptime(ymd, "%y%m%d")

    by_date = {r["date"]: r["bands"] for r in ok}
    dates_sorted = sorted(by_date)
    route_key = ok[0].get("route", "x").replace("-", "_")

    # --- change detection per (date, band) ---
    last_path = os.path.join(os.path.dirname(store_path), f"last_report_{route_key}.json")
    prev = {}
    if os.path.exists(last_path):
        try:
            prev = json.load(open(last_path))
        except Exception:
            prev = {}
    changed = always or not prev
    drops = []
    for dt in dates_sorted:
        for band, v in by_date[dt].items():
            p = v["price"]
            old = prev.get(dt, {}).get(band)
            if old is None or p < old:
                changed = True
            if old is not None and p < old:
                drops.append(f"{d(dt).strftime('%d/%m')} {band} −{(old - p) // 1000}k")
    json.dump({dt: {b: by_date[dt][b]["price"] for b in by_date[dt]} for dt in dates_sorted},
              open(last_path, "w"), ensure_ascii=False)
    if not changed:
        return ""

    # --- per-day message ---
    weekdays = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]
    icon = {"sáng": "🌅", "trưa": "☀️", "tối": "🌙"}
    span = (f"{d(dates_sorted[0]).strftime('%d/%m')}–{d(dates_sorted[-1]).strftime('%d/%m')}"
            if len(dates_sorted) > 1 else d(dates_sorted[0]).strftime("%d/%m"))
    route_disp = ok[0].get("route", "").replace("-", "→")
    wd_first = weekdays[d(dates_sorted[0]).weekday()]
    wd_last = weekdays[d(dates_sorted[-1]).weekday()]
    wd_span = wd_first if wd_first == wd_last else f"{wd_first}–{wd_last}"
    header = f"✈️ *Vé {route_disp} {wd_span}* ({span})"
    lines = [header]
    for dt in dates_sorted:
        dd = d(dt)
        lines.append("")
        lines.append(f"*{weekdays[dd.weekday()]} {dd.strftime('%d/%m')}*")
        bands = by_date[dt]
        for b in ("sáng", "trưa", "tối"):
            v = bands.get(b)
            if v:
                price = f"{v['price']:,}".replace(",", ".")
                lines.append(f"{icon[b]} {b.capitalize()}: *{price}₫* — {v['airline']} {v['dep']}")
            else:
                lines.append(f"{icon[b]} {b.capitalize()}: — không có chuyến")
    if drops:
        lines.append("")
        lines.append(f"📉 Giảm: {', '.join(drops[:6])}")
    lines.append(f"🕐 {datetime.datetime.now().strftime('%d/%m %H:%M')} · {len(ok)} ngày OK")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
