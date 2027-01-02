"""Speed test: measuring, sources, ratings, records and automatic tests."""

from __future__ import annotations

import io
import json
import os
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import monitor.speedtest as st
from tests.helpers import _cbs, full_router


class _FakeResp(io.BytesIO):
    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *exc: object) -> None:
        pass


class SpeedTestTests(unittest.TestCase):
    def test_mbps_math(self) -> None:
        self.assertEqual(st._mbps(1_000_000, 0.8), 10.0)   # 8 Mbit / 0.8 s
        self.assertEqual(st._mbps(100, 0), 0.0)

    def test_run_with_fake_opener(self) -> None:
        def opener(req, timeout):
            if req.data is not None:
                return _FakeResp(b"ok")              # upload ack
            if "bytes=0" in req.full_url:
                return _FakeResp(b"")                # ping
            return _FakeResp(b"x" * (3 * 1024 * 1024))
        r = st.run_speedtest(down_bytes=3 * 1024 * 1024, up_bytes=1024 * 1024, opener=opener)
        self.assertTrue(r["ok"])
        self.assertEqual(r["bytes_down"], 3 * 1024 * 1024)
        self.assertEqual(r["bytes_up"], 1024 * 1024)
        self.assertEqual(r["error"], "")

    def test_download_failure_recorded_but_upload_still_runs(self) -> None:
        def opener(req, timeout):
            if req.data is not None:
                return _FakeResp(b"ok")
            if "bytes=0" in req.full_url:
                return _FakeResp(b"")
            raise OSError("down blocked")
        r = st.run_speedtest(down_bytes=1024, up_bytes=1024, opener=opener)
        self.assertEqual(r["download_mbps"], 0.0)
        self.assertEqual(r["bytes_up"], 1024)
        self.assertIn("down blocked", r["error"])


class SpeedScoreTests(unittest.TestCase):
    def test_quality_tiers(self) -> None:
        fast = st.quality_scores(300, 50, 8)
        self.assertEqual(fast, {"browsing": 3, "streaming": 3, "gaming": 3, "videocall": 3})
        slow = st.quality_scores(3, 0.4, 250)
        self.assertEqual(slow["streaming"], 0)
        self.assertEqual(slow["gaming"], 0)
        mid = st.quality_scores(20, 6, 60)
        self.assertEqual(mid["streaming"], 2)      # 1080p, not 4K
        self.assertTrue(0 <= mid["gaming"] <= 3)

    def test_os_info_nonempty(self) -> None:
        self.assertTrue(st.os_info())

    def test_multi_provider_fallback(self) -> None:
        provs = [
            {"name": "A", "down": "http://a/d", "up": "", "ping": "http://a/p", "variable": False},
            {"name": "B", "down": "http://b/d", "up": "http://b/u", "ping": "http://b/p", "variable": False},
        ]

        def opener(req, timeout):
            class R:
                def __init__(self, data): self._d = data
                def read(self, n=-1):
                    d, self._d = self._d, b""
                    return d
                def __enter__(self): return self
                def __exit__(self, *a): return None
            if req.data is not None:
                return R(b"ok")
            if "://a/" in req.full_url:
                raise OSError("A down")          # provider A fails
            return R(b"x" * (2 * 1024 * 1024))   # provider B serves
        r = st.run_speedtest(down_bytes=2 * 1024 * 1024, up_bytes=1024, opener=opener, providers=provs)
        self.assertTrue(r["ok"])
        self.assertEqual(r["server"], "B")
        self.assertGreater(r["bytes_down"], 0)
        self.assertEqual(r["scores"].keys(), {"browsing", "streaming", "gaming", "videocall"})

    def test_offline_no_scores(self) -> None:
        def opener(req, timeout):
            raise OSError("no net")
        r = st.run_speedtest(opener=opener)
        self.assertFalse(r["ok"])
        self.assertEqual(r["scores"], {})
        self.assertTrue(r["error"])


class SpeedTestUITests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()

    def test_panel_buttons(self) -> None:
        _t, mk = self.r._render_speedtest_panel()
        cbs = _cbs(mk)
        self.assertIn("sz:go", cbs)
        self.assertIn("sz:hl", cbs)
        self.assertIn("sz:au", cbs)
        self.assertEqual(cbs[-1], "mn:home")   # home rightmost

    def test_report_has_quality_and_os(self) -> None:
        res = {"ok": True, "download_mbps": 120.0, "upload_mbps": 20.0, "ping_ms": 12.0,
               "server": "Cloudflare", "os": "TestOS 1.0 (x86_64)",
               "scores": {"browsing": 3, "streaming": 2, "gaming": 1, "videocall": 0}}
        msg = self.r._format_speedtest_report(res)
        self.assertIn("Cloudflare", msg)
        self.assertIn("TestOS", msg)
        # four use-cases are listed
        for token in ("🌐", "📺", "🎮", "📹"):
            self.assertIn(token, msg)

    def test_history_add_trim_and_view(self) -> None:
        self.r._settings.save({("speedtest", "history_keep"): 3})
        for i in range(5):
            self.r._speedtest_history_add({"when": f"d{i}", "down": i, "up": 1, "ping": 10, "report": f"r{i}"})
        hist = self.r._speedtest_history()
        self.assertEqual(len(hist), 3)
        self.assertEqual(hist[0]["when"], "d4")   # newest first
        _t, mk = self.r._render_speedtest_history()
        self.assertIn("sz:hg:0", _cbs(mk))
        self.assertIn("sz:hk", _cbs(mk))

    def test_auto_toggle_and_tick(self) -> None:
        # toggle on via callback
        ctx = type("C", (), {"cb_id": "1", "chat_id": 7, "msg_id": 2, "user_id": 7, "parts": ["sz", "at"]})()
        self.r._handle_speedtest_callback(ctx)
        self.assertTrue(self.r._cfg_section("speedtest").get("auto_enabled"))
        self.r._settings.save({("speedtest", "auto_frequency"): "daily", ("speedtest", "auto_hour"): 4})
        fired: list[int] = []
        self.r._run_bg = lambda fn, *a, **k: fired.append(1)
        self.r._speedtest_auto_tick(datetime(2026, 1, 5, 3, 0))   # wrong hour
        self.assertFalse(fired)
        self.r._speedtest_auto_tick(datetime(2026, 1, 5, 4, 0))   # due
        self.assertTrue(fired)
        fired.clear()
        self.r._speedtest_auto_tick(datetime(2026, 1, 5, 4, 30))  # same day, already ran
        self.assertFalse(fired)

    def test_run_job_records_history(self) -> None:
        import monitor.speedtest as mst
        good = {"ok": True, "download_mbps": 50.0, "upload_mbps": 10.0, "ping_ms": 20.0,
                "server": "Cloudflare", "os": "X", "scores": {"browsing": 3, "streaming": 3, "gaming": 2, "videocall": 2}}
        orig = mst.run_speedtest
        mst.run_speedtest = lambda *a, **k: good
        try:
            self.r._run_speedtest_jobs(7, None)
        finally:
            mst.run_speedtest = orig
        self.assertEqual(len(self.r._speedtest_history()), 1)
        self.assertTrue(self.r._tg.sent)   # standalone notification sent


class SpeedSourceChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()
        self.r._update_msg = lambda *a, **k: None

    def test_quality_bar_is_segmented_and_colored(self) -> None:
        self.assertEqual(self.r._quality_bar(3), "🟢 ▰▰▰▰▰")
        self.assertEqual(self.r._quality_bar(0), "🔴 ▰▱▱▱▱")
        self.assertIn("🟡", self.r._quality_bar(1))

    def test_source_picker_and_run(self) -> None:
        txt, mk = self.r._render_speedtest_sources()
        cbs = _cbs(mk)
        self.assertIn("sz:run:all", cbs)
        self.assertIn("sz:run:cloudflare", cbs)
        fired = []
        self.r._run_bg = lambda fn, *a, **k: fired.append(a)
        ctx = type("C", (), {"cb_id": "1", "chat_id": 7, "msg_id": 2, "user_id": 7, "parts": ["sz", "run", "cloudflare"]})()
        self.r._handle_speedtest_callback(ctx)
        self.assertTrue(fired)
        self.assertEqual(fired[0][1], ["cloudflare"])   # run only the chosen source

    def test_single_source_tests_only_that_source(self) -> None:
        import monitor.speedtest as mst
        seen = []
        orig = mst.run_speedtest
        mst.run_speedtest = lambda providers=None, **k: (seen.append(providers) or
            {"ok": True, "download_mbps": 10.0, "upload_mbps": 2.0, "ping_ms": 50, "server": "Cloudflare",
             "os": "X", "scores": {"browsing": 2, "streaming": 2, "gaming": 1, "videocall": 1}})
        try:
            self.r._run_speedtest_jobs(7, ["cloudflare"])
        finally:
            mst.run_speedtest = orig
        self.assertEqual(len(seen), 1)
        self.assertIsNotNone(seen[0])   # a specific provider list, not the full-fallback None

    def test_auto_source_toggle(self) -> None:
        self.r._toggle_speedtest_source("cachefly")
        self.assertIn("cachefly", self.r._cfg_section("speedtest").get("auto_sources"))
        self.r._toggle_speedtest_source("all")
        self.assertEqual(self.r._cfg_section("speedtest").get("auto_sources"), [])

    def test_history_shows_count_and_path(self) -> None:
        self.r._speedtest_history_add({"when": "d1", "down": 1, "up": 1, "ping": 10, "server": "Cloudflare", "report": "r"})
        txt, mk = self.r._render_speedtest_history()
        self.assertIn("1", txt)   # S1: current record count shown
        self.assertIn("state.json", txt)   # S1: storage path shown
        labels = [b["text"] for row in mk["inline_keyboard"] for b in row]
        self.assertTrue(any("Cloudflare" in lab for lab in labels))   # S6: source in the record row
        # record view carries a download button
        ctx = type("C", (), {"cb_id": "1", "chat_id": 7, "msg_id": 2, "user_id": 7, "parts": ["sz", "hg", "0"]})()
        captured = {}
        self.r._update_msg = lambda c, m, text, reply_markup=None, **k: captured.update(markup=reply_markup)
        self.r._handle_speedtest_callback(ctx)
        self.assertIn("sz:hd:0", _cbs(captured["markup"]))


class SpeedQualityFormatTests(unittest.TestCase):
    def test_label_and_bar_on_separate_lines(self) -> None:
        r = full_router()
        res = {"ok": True, "download_mbps": 46.6, "upload_mbps": 6.9, "ping_ms": 416, "server": "Cloudflare",
               "os": "Linux", "scores": {"browsing": 1, "streaming": 3, "gaming": 0, "videocall": 0}}
        msg = r._format_speedtest_report(res)
        self.assertIn("🌐 Gezinme:\n", msg)   # label, then bar on the next line
        self.assertIn("▰", msg)


class _Local(unittest.TestCase):
    """A real HTTP server on loopback; proxies are switched off so requests reach it directly."""

    def serve(self, handler: type[BaseHTTPRequestHandler]) -> int:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        srv.daemon_threads = True
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})
        env.start()
        self.addCleanup(env.stop)


class SpeedSourceTests(_Local):
    def test_speedtest_net_flow_over_real_sockets(self) -> None:
        test = self

        class Ookla(BaseHTTPRequestHandler):
            def log_message(self, *a): ...

            def _send(self, body: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/list"):
                    dead = {"host": "127.0.0.1:1", "sponsor": "Dead", "name": "X"}
                    self._send(json.dumps([dead, {"host": f"127.0.0.1:{test.port}", "sponsor": "ISP", "name": "Istanbul"}]).encode())
                else:
                    self._send(b"x" * 500_000 if self.path == "/speedtest/random2000x2000.jpg" else b"")

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self._send(b"size=1" if self.path == "/speedtest/upload.php" else b"")
        self.port = self.serve(Ookla)
        with mock.patch.object(st, "OOKLA_LIST_URL", f"http://127.0.0.1:{self.port}/list"):
            seen: list[tuple[str, float, float]] = []
            res = st.run_speedtest(up_bytes=100_000, timeout=5, providers=st.resolve_providers(["speedtest.net"]), watch=lambda *a: seen.append(a))
        self.assertEqual(list(dict.fromkeys(a[0] for a in seen)), ["find", "down", "ping", "up"])
        self.assertTrue(res["ok"], res["error"])
        self.assertEqual((res["server"], res["bytes_down"], res["bytes_up"]), ("Speedtest.net (ISP, Istanbul)", 500_000, 100_000))
        self.assertGreaterEqual(res["ping_ms"], 0)
        self.assertLess(res["ping_ms"], 100)

    def test_the_needle_shows_the_last_moments(self) -> None:
        seen: list[tuple[str, float, float]] = []
        with mock.patch.object(st.time, "monotonic", side_effect=[0.0, 0.1, 1.0, 2.0, 3.0]):
            meter = st._Meter(lambda *a: seen.append(a), "down", 4_000_000)
            for done in (10, 1_000_000, 2_000_000, 4_000_000):
                meter.at(done)
        self.assertEqual(seen, [("down", 8.0, 0.25), ("down", 8.0, 0.5), ("down", 16.0, 1.0)])   # too soon to tell: nothing

    def test_failure_names_the_source(self) -> None:
        prov = {"name": "Dead", "down": "http://127.0.0.1:1/x", "up": "", "ping": "http://127.0.0.1:1/", "variable": False}
        res = st.run_speedtest(timeout=2, providers=[prov])
        self.assertFalse(res["ok"])
        self.assertTrue(res["error"].startswith("Dead: "))

    def test_tele2_is_gone_and_a_saved_choice_still_works(self) -> None:
        self.assertNotIn("tele2", st.provider_keys())
        self.assertEqual([p["name"] for p in st.resolve_providers(["tele2"])], ["CacheFly"])

    def test_no_upload_means_no_upload_verdict(self) -> None:
        prov = {"name": "S", "down": "http://x/d", "up": "", "ping": "http://x/", "variable": False}
        res = st.run_speedtest(opener=lambda req, t: io.BytesIO(b"x" * 1000), providers=[prov], pinger=lambda u: 10.0)
        self.assertNotIn("videocall", res["scores"])
        text = full_router()._format_speedtest_report(res)
        self.assertNotIn("📹", text)


if __name__ == "__main__":
    unittest.main()
