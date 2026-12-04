"""Test offline cho pipeline publish (không cần Chrome/X11/Skyscanner).
Chạy:  python3 -m unittest discover -s tests -v
"""
import importlib.util, json, os, sys, tempfile, types, unittest, datetime
from unittest import mock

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


class StatusLineTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.m = load_publish(self.d, os.path.join(self.d, "h.json"))

    def _out(self, filled, errors=()):
        routes = [{"id": "CXR-HAN", "code": "HAN", "name": "Hà Nội", "fares": [
            {"date": "2026-12-13", "sang": {"price": 900000, "airline": "VJ", "dep": "08:00", "prev": 950000},
             "trua": None, "toi": None}]}]
        return {"routes": routes, "generated_at": "2026-12-04T08:00:00+07:00",
                "last_run": {"ts": "2026-12-04T08:00:00+07:00", "ok": not errors,
                             "cells_filled": filled, "cells_total": 12, "errors": list(errors)}}

    def test_warns_when_filled_drops_sharply(self):
        line = self.m.status_line(self._out(3), prev_filled=12)
        self.assertIn("tụt 12→3", line)

    def test_no_warning_when_stable(self):
        line = self.m.status_line(self._out(11), prev_filled=12)
        self.assertNotIn("tụt", line)


class KeyringGateTest(unittest.TestCase):
    """Chỉ được pkill keyring khi collection 'default' THẬT SỰ đang khoá."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.m = load_publish(self.d, os.path.join(self.d, "h.json"))
        self.m.ENV = {}
        self.calls = []

    def _run(self, *a, **kw):
        self.calls.append(a[0] if a else kw)
        return types.SimpleNamespace(stdout="", returncode=0)

    def test_unlocked_and_no_dialog_skips_daemon_restart(self):
        self.m.keyring_locked = lambda: False
        self.m.keyring_dialog_open = lambda: False
        with mock.patch.object(self.m.subprocess, "run", side_effect=self._run):
            self.assertTrue(self.m.unlock_keyring())
        self.assertFalse(any("pkill" in c for c in self.calls if isinstance(c, list)), self.calls)

    def test_unknown_state_falls_through_to_unlock(self):
        self.m.keyring_locked = lambda: None
        self.m.keyring_dialog_open = lambda: False
        self.m.os.environ["KEYRING_PASSWORD"] = "x"
        with mock.patch.object(self.m.subprocess, "run", side_effect=self._run):
            try:
                self.m.unlock_keyring()
            finally:
                del self.m.os.environ["KEYRING_PASSWORD"]
        self.assertTrue(any("pkill" in c for c in self.calls if isinstance(c, list)), self.calls)

    def test_gdbus_failure_returns_none(self):
        def boom(*a, **kw):
            raise FileNotFoundError("gdbus")
        with mock.patch.object(self.m.subprocess, "run", side_effect=boom):
            self.assertIsNone(self.m.keyring_locked())

    def _fake(self, stdout):
        return lambda *a, **kw: types.SimpleNamespace(stdout=stdout, returncode=0)

    def test_item_in_unlocked_collection_means_no_unlock_needed(self):
        out = ("([objectpath '/org/freedesktop/secrets/collection/login/1'], "
               "[objectpath '/org/freedesktop/secrets/collection/Default_5fkeyring/6'])\n")
        with mock.patch.object(self.m.subprocess, "run", side_effect=self._fake(out)):
            self.assertFalse(self.m.keyring_locked())

    def test_item_only_in_locked_collection_means_locked(self):
        out = ("([], [objectpath '/org/freedesktop/secrets/collection/Default_5fkeyring/6'])\n")
        with mock.patch.object(self.m.subprocess, "run", side_effect=self._fake(out)):
            self.assertTrue(self.m.keyring_locked())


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
