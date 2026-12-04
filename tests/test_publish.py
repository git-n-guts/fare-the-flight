"""Test offline cho pipeline publish (không cần Chrome/X11/Skyscanner).
Chạy:  python3 -m unittest discover -s tests -v
"""
import importlib.util, json, os, sys, tempfile, types, unittest, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_publish(web, hist):
    os.environ["WEB_ROOT"], os.environ["FARES_HISTORY"] = web, hist
    spec = importlib.util.spec_from_file_location("fares_publish", os.path.join(ROOT, "scripts", "fares_publish.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def jload(path):
    with open(path) as f:
        return json.load(f)


class FakeSky:
    def __init__(self, mode):
        self.mode = mode

    def one_date(self, win, frm, to, d):
        if self.mode == "all_fail":
            raise RuntimeError("không thấy trang kết quả (about:blank?)")
        if self.mode == "captcha":
            raise RuntimeError("CAPTCHA")
        return {"bands": {"sáng": {"price": 1000000, "airline": "VJ", "dep": "08:00", "arr": "10:00"}}}


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.web = os.path.join(self.d, "web")
        os.makedirs(self.web)
        self.hist = os.path.join(self.d, "h", "hist.json")
        self.m = load_publish(self.web, self.hist)
        self.m.ensure_ready = lambda sky: "win"
        self.fares = os.path.join(self.web, "fares.json")

    def run_main(self, mode):
        self.m.load_scraper = lambda: FakeSky(mode)
        sys.argv = ["fares_publish.py", "--status"]
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = self.m.main()
        return rc, buf.getvalue()

    def test_ok_run_writes_fares_and_history_atomically(self):
        rc, out = self.run_main("ok")
        self.assertEqual(rc, 0)
        d = jload(self.fares)
        self.assertEqual(d["last_run"]["cells_filled"], 12)
        self.assertEqual(len(jload(self.hist)), 1)
        self.assertEqual([f for f in os.listdir(self.web) if f.endswith(".tmp")], [])

    def test_all_cells_fail_keeps_old_prices(self):
        self.run_main("ok")
        before = jload(self.fares)
        rc, out = self.run_main("all_fail")
        after = jload(self.fares)
        self.assertEqual(rc, 0)
        self.assertIn("❌", out)
        self.assertEqual(after["routes"], before["routes"])          # giá cũ còn nguyên
        self.assertEqual(after["generated_at"], before["generated_at"])
        self.assertEqual(after["last_run"]["cells_filled"], 0)       # nhưng báo lỗi
        self.assertEqual(len(jload(self.hist)), 1)         # không thêm điểm history rỗng

    def test_captcha_keeps_old_prices_and_marks_failure(self):
        self.run_main("ok")
        before = jload(self.fares)
        rc, out = self.run_main("captcha")
        after = jload(self.fares)
        self.assertIn("CAPTCHA", out)
        self.assertEqual(after["routes"], before["routes"])
        self.assertFalse(after["last_run"]["ok"])

    def test_corrupt_history_is_preserved_not_silently_reset(self):
        os.makedirs(os.path.dirname(self.hist))
        with open(self.hist, "w") as f:
            f.write("{broken")
        self.run_main("ok")
        names = os.listdir(os.path.dirname(self.hist))
        self.assertTrue(any(".corrupt-" in n for n in names), names)
        self.assertEqual(len(jload(self.hist)), 1)


class ScraperDateTest(unittest.TestCase):
    def test_day_match_is_exact(self):
        import re
        pat = lambda dd: re.search(rf"(?<!\d){dd} (thg|tháng)", "Thứ Sáu, 11 thg 12 · 21 thg 12")
        self.assertIsNone(pat(1))
        self.assertIsNone(pat(2))
        self.assertIsNotNone(pat(11))
        self.assertIsNotNone(pat(21))


if __name__ == "__main__":
    unittest.main()
