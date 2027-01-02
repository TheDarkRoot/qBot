import json
import socket
import threading
import time
import unittest
from datetime import date, datetime
from unittest import mock

import core.automation as A
import core.automation_parts.disk as ADK
import core.notifier as N
import core.traffic as T
import core.wan_monitor as W
from core.rss_match import collect_article_titles, preview_rule, rule_matches
from core.state import StateStore
from tests.helpers import FakeTG, tmpdir, translator

GB = 1024 ** 3


class RssMatchTests(unittest.TestCase):
    TITLE = "The.Show.S02E05.1080p.WEB-DL.x265-GRP"

    def r(self, must, mnot="", rx=False):
        return {"mustContain": must, "mustNotContain": mnot, "useRegex": rx}

    def test_semantics(self):
        t = self.TITLE
        self.assertTrue(rule_matches(t, self.r("show 1080p")))
        self.assertFalse(rule_matches(t, self.r("show 720p")))
        self.assertTrue(rule_matches(t, self.r("720p|1080p")))
        self.assertTrue(rule_matches(t, self.r("S02E*")))
        self.assertTrue(rule_matches(t, self.r("S0?E05")))
        self.assertFalse(rule_matches(t, self.r("1080p", "x265")))
        self.assertTrue(rule_matches(t, self.r("")))
        self.assertTrue(rule_matches(t, self.r(r"S\d{2}E\d{2}", rx=True)))
        self.assertFalse(rule_matches(t, self.r("(", rx=True)))

    def test_collect_and_preview(self):
        items = {"F": {"A": {"url": "u", "articles": [{"title": "A 1080p"}, {"title": "B 720p"}]}},
                 "B": {"url": "v", "articles": [{"title": "C 1080p"}, {"title": "A 1080p"}]}}
        matched, total = preview_rule(collect_article_titles(items), self.r("1080p"))
        self.assertEqual(total, 3)
        self.assertEqual(sorted(matched), ["A 1080p", "C 1080p"])


class TrafficTests(unittest.TestCase):
    def setUp(self):
        self.cnt = {"iface": "ppp0", "rx": 1000, "tx": 500}
        self.p1 = mock.patch.object(T, "detect_default_route_interface", lambda: self.cnt["iface"])
        self.p2 = mock.patch.object(T, "_read_proc_net_dev", lambda: {self.cnt["iface"]: (self.cnt["rx"], self.cnt["tx"])})
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()

    def test_counter_delta(self):
        w = 2 ** 32
        self.assertEqual(T.counter_delta(100, 150, True), 50)
        self.assertEqual(T.counter_delta(w - 1000, 500, True), 1500)
        self.assertEqual(T.counter_delta(w - 1000, 500, False), 500)
        self.assertEqual(T.counter_delta(1_000_000, 200, True), 200)

    def test_buckets_rollover_and_persistence(self):
        class Q:
            dl = ul = 0
            def get_transfer_info(s): return {"dl_info_data": s.dl, "up_info_data": s.ul}
        q = Q()
        d = tmpdir()
        m = T.TrafficMeter(StateStore(d / "s.json"), q, enabled=True)
        m.sample(datetime(2026, 12, 6, 10, 0))
        self.cnt["rx"] += 2 * GB; self.cnt["tx"] += GB; q.dl += GB
        m.sample(datetime(2026, 12, 6, 10, 1))
        self.assertEqual(m.summary(date(2026, 12, 6))["today"][:3], [2 * GB, GB, GB])
        self.cnt["rx"] += GB
        m.sample(datetime(2027, 1, 1, 0, 1))
        s = m.summary(date(2027, 1, 1))
        self.assertEqual(s["month"][0], GB)
        self.assertEqual(s["prev_month"][0], 2 * GB)
        self.cnt["rx"] = 100  # PPPoE reconnect
        m.sample(datetime(2027, 1, 1, 0, 2))
        self.assertEqual(m.summary(date(2027, 1, 1))["today"][0], GB + 100)
        self.cnt["iface"] = "eth3"; self.cnt["rx"] = 50 * GB  # the interface changed: no fake increase
        m.sample(datetime(2027, 1, 1, 0, 3))
        self.assertEqual(m.summary(date(2027, 1, 1))["today"][0], GB + 100)
        m.flush(force=True)
        m2 = T.TrafficMeter(StateStore(d / "s.json"), q, enabled=True)
        self.assertEqual(m2.summary(date(2027, 1, 1))["prev_month"][0], 2 * GB)

    def test_disabled_does_nothing(self):
        m = T.TrafficMeter(None, None, enabled=False)
        m.sample()
        self.assertEqual(m.summary()["today"], [0, 0, 0, 0])


class WanMonitorTests(unittest.TestCase):
    def setUp(self):
        import core.formatters as F  # formats are English without a translator; other tests may have set one
        saved = F._CTX["tr"]
        F.set_translator(None)
        self.addCleanup(F.set_translator, saved)

    def test_tcp_probe(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        self.assertTrue(W.tcp_probe([("127.0.0.1", srv.getsockname()[1])], timeout=1))
        srv.close()
        dead = socket.socket(); dead.bind(("127.0.0.1", 0)); port = dead.getsockname()[1]; dead.close()
        self.assertFalse(W.tcp_probe([("127.0.0.1", port)], timeout=1))

    def test_outage_lifecycle(self):
        net = {"up": True}
        d = tmpdir()
        w = W.WanMonitor(StateStore(d / "s.json"), {"enabled": True, "fail_threshold": 3, "min_outage_sec": 60}, probe=lambda: net["up"])
        t0 = 1_800_000_000
        net["up"] = False; w.check(t0 + 20); w.check(t0 + 40)
        net["up"] = True
        self.assertIsNone(w.check(t0 + 60))  # short hiccup
        net["up"] = False
        for i in range(3):
            w.check(t0 + 100 + i * 20)
        self.assertEqual(w.outage_since(), t0 + 100)
        w2 = W.WanMonitor(StateStore(d / "s.json"), {"enabled": True}, probe=lambda: net["up"])
        self.assertEqual(w2.outage_since(), t0 + 100)  # kept across a restart
        net["up"] = True
        self.assertEqual(w2.check(t0 + 1140), {"start": t0 + 100, "end": t0 + 1140})
        self.assertEqual(w2.stats(30, now=t0 + 2000)[0], 1)

    def test_format(self):
        self.assertEqual(W.fmt_duration(1040), "17m 20s")
        self.assertEqual(W.fmt_duration(3900), "1h 05m")


class DiskGuardTests(unittest.TestCase):
    def test_pause_resume_cycle(self):
        d = tmpdir()
        dl = d / "dl"; dl.mkdir()
        free = {"v": 10 * GB}

        class Usage:
            def __init__(s): s.free = free["v"]

        class Q:
            def __init__(s):
                s.t = {"a": "downloading", "b": "stalledDL", "c": "uploading", "d": "pausedDL"}
                s.paused, s.resumed = [], []
            def get_torrents(s, hashes=None):
                return [{"hash": h, "state": s.t[h], "save_path": str(dl)} for h in (hashes or list(s.t)) if h in s.t]
            def pause_torrents(s, hs):
                s.paused.append(sorted(hs)); [s.t.__setitem__(h, "pausedDL") for h in hs]
            def resume_torrents(s, hs):
                s.resumed.append(sorted(hs)); [s.t.__setitem__(h, "downloading") for h in hs]

        tg = FakeTG(); q = Q()
        with mock.patch.object(ADK.shutil, "disk_usage", lambda p: Usage()):
            a = A.AutomationService(q, tg, translator(), [1], threading.Event(), state=StateStore(d / "s.json"),
                                    disk_guard_cfg={"enabled": True}, default_save_path=str(dl))
            tick = lambda: (setattr(a, "_last_disk_check", float("-inf")), a._check_disk_guard_once())
            free["v"] = 3 * GB; tick()
            self.assertEqual(q.paused, [["a", "b"]])
            self.assertIn("nw:dk:m", json.dumps(tg.sent[-1]["markup"]))
            free["v"] = 6 * GB; tick(); self.assertFalse(q.resumed)
            free["v"] = 8 * GB; tick()
            self.assertEqual(q.resumed, [["a", "b"]])
            self.assertEqual(q.t["d"], "pausedDL")


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.tg = FakeTG()

        class Q:
            def __init__(s): s.t = {}; s.resumed = []; s.rechecked = []; s.url = "http://127.0.0.1:8080"
            def get_torrents(s, **k): return [dict(v, hash=h) for h, v in s.t.items()]
            def resume_torrents(s, h): s.resumed.append(list(h))
            def recheck_torrents(s, h): s.rechecked.append(list(h))
            def pause_torrents(s, h): pass
            def get_connection_info(s): return {"url": s.url}
        self.q = Q()
        self.n = N.CompletionNotifier(self.q, self.tg, translator(), [1], threading.Event(),
                                      notify_on_seed_target=False, state=StateStore(self.d / "s.json"))

    def T(self, state, progress, added=0, path=None):
        return {"state": state, "progress": progress, "size": 100, "amount_left": int(100 * (1 - progress)),
                "name": "N", "added_on": added, "content_path": path or str(self.d), "save_path": str(self.d), "seeding_time": 0}

    def completions(self):
        return [m for m in self.tg.sent if "nf:dt" in json.dumps(m["markup"] or {})]

    def test_no_notification_after_recheck(self):
        q, n = self.q, self.n
        n.DONE_GAP_SEC = 0
        q.t = {"a": self.T("uploading", 1), "b": self.T("downloading", 0.5), "c": self.T("missingFiles", 0), "d": self.T("missingFiles", 0)}
        n._poll_once(); self.assertEqual(len(self.completions()), 0)
        q.t["b"] = self.T("uploading", 1); n._poll_once(); self.assertEqual(len(self.completions()), 1)
        q.t["c"] = self.T("checkingUP", 0.6); n._poll_once()
        q.t["c"] = self.T("stalledUP", 1); n._poll_once()
        self.assertEqual(len(self.completions()), 1, "recheck bildirim uretmemeli")
        q.t["d"] = self.T("checkingDL", 0.4); n._poll_once()
        q.t["d"] = self.T("downloading", 0.7); n._poll_once()
        q.t["d"] = self.T("uploading", 1); n._poll_once()
        self.assertEqual(len(self.completions()), 2, "gercek indirme bildirilmeli")
        q.t["e"] = self.T("uploading", 1, added=int(time.time())); n._poll_once()
        self.assertEqual(len(self.completions()), 3, "hizli biten yeni torrent bildirilmeli")

    def test_auto_recover(self):
        q, n = self.q, self.n
        clock = {"t": 1000.0}
        present = self.d / "present"; present.mkdir()
        with mock.patch.object(N.time, "monotonic", lambda: clock["t"]):
            n.set_recover_enabled(True)
            q.t = {"x": self.T("missingFiles", 0, path=str(present)), "y": self.T("missingFiles", 0, path=str(self.d / "absent"))}
            n._poll_once()
            self.assertEqual(q.resumed, [["x"]])
            clock["t"] += 100; n._poll_once()
            self.assertEqual(q.rechecked, [["x"]])
            clock["t"] += 600; n._poll_once()
            self.assertTrue(any("10 dakikadır" in m["text"] for m in self.tg.sent))
            self.assertTrue(all("y" not in r for r in q.rechecked), "dosya yokken dogrulama yapilmamali")
            q.t["x"] = self.T("checkingUP", 0.3, path=str(present)); n._poll_once()
            self.assertTrue(any("kurtarıldı" in m["text"] for m in self.tg.sent))
            q.url = "http://192.168.1.50:8080"; q.resumed.clear(); n._recover.clear()
            q.t = {"r": self.T("missingFiles", 0, path=str(present))}; n._poll_once()
            self.assertFalse(q.resumed, "uzak qBittorrent'te calismamali")


if __name__ == "__main__":
    unittest.main()
