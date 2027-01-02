"""Finished torrents in one message, the month's speeds, backups on the device, names, and a torrent's own files."""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import tarfile
import time
import urllib.error
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

import core.automation_parts.backup as weekly
from core import convert, library, notices, unpack
from core.speed_history import SpeedHistory
from core.state import StateStore
from core.twostep import verify_es256
from handlers.features.flows import FlowHands
from tests import test_automation_details, test_features, test_miniapp, test_webui
from tests.test_flows_ui import quiet
from tests.test_miniapp import ADMIN, H1
from tests.test_router_crawl import H2


class DoneTests(quiet(test_features.NotifierTests)):  # type: ignore[misc]
    def test_torrents_that_finish_together_make_one_message(self) -> None:
        q, n = self.q, self.n
        q.t = {k: self.T("downloading", 0.5) for k in "abcde"}
        n._poll_once()
        q.t["a"] = self.T("uploading", 1)
        n._poll_once()
        self.assertEqual(len(self.tg.sent), 1, "the first is told at once")
        for k in "bc":
            q.t[k] = self.T("uploading", 1)
            n._poll_once()
        self.assertEqual(len(self.tg.sent), 1, "those right behind it wait for each other")
        n._done_told -= n.DONE_GAP_SEC
        n._poll_once()
        self.assertEqual(len(self.tg.sent), 2)
        self.assertEqual(self.tg.sent[1]["text"].count("•"), 2)
        n._poll_once()
        self.assertEqual(len(self.tg.sent), 2, "each is told once")
        n._done_told -= n.DONE_GAP_SEC
        q.t["d"] = self.T("uploading", 1)
        n._poll_once()
        self.assertEqual(len(self.completions()), 2, "one alone has its own buttons again")


class SpeedDaysTests(test_automation_details.unittest.TestCase):
    def test_a_month_of_days_survives_a_restart(self) -> None:
        store = StateStore(test_miniapp.tmpdir() / "state.json")
        h, start = SpeedHistory(store), time.mktime(datetime(2026, 11, 1, 12, 0).timetuple())
        self.assertEqual(h.days(start), ([], []), "nothing measured, nothing drawn")
        for day in range(40):
            if day != 35:   # the bot was off for a day
                for hour in range(3):
                    h.add(1000.0 * day, 10.0, start + day * 86400 + hour * 3600)
        dl, ul = SpeedHistory(store).days(start + 39 * 86400)
        self.assertEqual((len(dl), dl[0], dl[25], dl[-1], ul[-1]), (30, 10_000.0, 0.0, 39_000.0, 10.0))
        self.assertEqual(len(store.get("speed_days")), 29, "older days are dropped")


class KeptBackupTests(quiet(test_automation_details.AutomationTests)):  # type: ignore[misc]
    def test_a_weekly_backup_is_kept_even_without_telegram(self) -> None:
        base = test_miniapp.tmpdir()
        (base / "config.json").write_text("{}")
        auto = self.service(auto_backup_cfg={"enabled": True, "key": "k", "weekday": 0, "time": "04:00"})
        auto._config_path, auto._send_backup_file = base / "config.json", lambda *a: False
        names = iter(f"{weekly.PREFIX}_{n}.json" for n in range(9))
        with mock.patch.object(weekly, "build_encrypted_backup", side_effect=lambda *a, **k: (next(names), b"{}")):
            for n in range(6):
                self.assertTrue(auto.send_auto_backup_now(), "it is safe on the device")
                os.utime(base / "backups" / f"{weekly.PREFIX}_{n}.json", (n + 1, n + 1))
            kept = weekly.kept_backups(base / "config.json")
            self.assertEqual([p.name[-6:-5] for p in kept], ["5", "4", "3", "2"])
            self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)
            before = auto._state.get("auto_backup_last_sent")
            auto._state.set("auto_backup_last_sent", "")
            with mock.patch.object(auto, "_keep_backup", return_value=False):
                self.assertFalse(auto.send_auto_backup_now(), "neither place has it")
            self.assertEqual((bool(before), auto._state.get("auto_backup_last_sent")), (True, ""), "a failed one is not called sent")


class FilePageTests(quiet(test_miniapp.MiniAppTests)):  # type: ignore[misc]
    def setUp(self) -> None:
        super().setUp()
        self.token = self.login()

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def test_a_name_is_known_after_a_restart(self) -> None:
        self.router._remember_profile({"id": ADMIN, "first_name": "Ada", "username": "ada"})
        self.router.__dict__["_profiles"] = {}
        self.router._load_profiles()
        self.assertEqual(self.ok("me")["n"], "Ada")
        with mock.patch.object(self.router._tg, "get_chat", create=True, return_value={"id": 8, "first_name": "Can"}):
            self.router._auth.add_user(8)
            self.ok("people")
            for _ in range(50):
                if self.router.__dict__["_profiles"].get(8):
                    break
                time.sleep(0.02)
        self.assertIn("Can", [p["n"] for p in self.ok("people")["list"]])

    def test_a_torrents_file_has_both_addresses(self) -> None:
        self.cfg["web"]["lan_url"] = "http://192.168.1.1:7268"
        folder = Path(self.qbt.save) / "ubuntu" / "sample"
        folder.mkdir(parents=True)
        (folder / "sample.mkv").write_bytes(b"video")
        links = self.ok("tdl", {"h": H1, "i": 1})
        self.assertTrue(links["url"].startswith("https://qbot.example.net/d/"))
        self.assertTrue(links["lan"].startswith("http://192.168.1.1:7268/d/"))
        self.assertEqual(self.req(links["rel"])[2], b"video")
        code, head, page = self.req(links["rel"] + "?vlc")
        self.assertEqual((code, head["content-type"]), (200, "text/html; charset=utf-8"))
        self.assertIn(b"sample.mkv", page)
        self.assertIn(b"?m3u", page, "a computer gets the playlist")
        self.assertIn(links["url"].encode(), self.req(links["rel"] + "?m3u")[2])
        self.assertEqual(self.req("/d/x.y?vlc")[0], 403, "a made-up link shows nothing")

    def test_what_a_torrent_can_be_told(self) -> None:
        def told(method: str, body: dict[str, Any]) -> Any:
            with mock.patch.object(self.qbt, method, create=True) as call:
                self.ok("torrent", {"h": H1, **body})
            return call.call_args and call.call_args[0]
        self.assertEqual(told("set_share_limits", {"a": "share", "ratio": 1.5, "min": 600}), (H1, 1.5, 600))
        self.assertEqual(told("set_share_limits", {"a": "share", "ratio": -2, "min": -2}), (H1, -2.0, -2))
        self.assertEqual(told("toggle_sequential", {"a": "seq", "on": True}), (H1,))
        self.assertIsNone(told("toggle_sequential", {"a": "seq", "on": False}), "it is off already")
        self.assertEqual(told("rename_file", {"a": "frename", "i": 0, "name": "yeni.iso"}), (H1, "ubuntu/ubuntu.iso", "ubuntu/yeni.iso"))
        row = self.ok(f"trackers?h={H1}")["list"][0]
        self.assertEqual(told("remove_trackers", {"a": "untracker", "i": row["i"], "n": row["n"]}), (H1, ["udp://t.example:80/announce"]))
        for body in ({"a": "share", "ratio": -5, "min": 1}, {"a": "share", "ratio": 1, "min": "x"}, {"a": "frename", "i": 0, "name": "../x"},
                     {"a": "frename", "i": 0, "name": "readme.nfo"}):
            self.assertEqual(self.api("torrent", {"h": H1, **body}, self.token)[0], 400, body)
        for body in ({"a": "untracker", "i": 1, "n": "[DHT]"}, {"a": "untracker", "i": 0, "n": "other"}, {"a": "frename", "i": 99, "name": "x"}):
            self.assertEqual(self.api("torrent", {"h": H2, **body}, self.token)[0], 404, body)

    def test_the_home_page_keeps_order_and_widths(self) -> None:
        self.ok("look", {"order": ["tm", "sp"], "off": ["st"], "w": {"tm": 6}})
        self.assertEqual(self.ok("session")["look"], {"order": ["tm", "sp"], "off": ["st"], "w": {"tm": 6}})
        for widths in ({"tm": 5}, {"x": 6}, {"tm": "6"}, [6]):
            self.assertEqual(self.api("look", {"order": [], "off": [], "w": widths}, self.token)[0], 400, widths)
        self.ok("look", {"order": ["sp", "tm"], "off": []})
        self.assertNotIn("w", self.ok("session")["look"])
        self.ok("look", {"order": [], "off": [], "w": {}})
        self.assertEqual(self.ok("session")["look"], {})

    def test_subtitles_beside_a_video(self) -> None:
        (self.base / "film.tr.srt").write_text("1")
        (self.base / "other.srt").write_text("1")
        (self.base / "Subs").mkdir()
        (self.base / "Subs" / "English.srt").write_text("1")
        out = self.ok(f"fileview?path={self.base / 'film.mkv'}")
        self.assertEqual([s["n"] for s in out["subs"]], ["tr", "English"])
        self.assertEqual(self.req(out["subs"][0]["src"])[2], b"1")
        self.assertEqual(self.ok(f"fileview?path={self.base / 'other.srt'}")["subs"], [])

    def test_backups_on_the_device(self) -> None:
        self.router._config_path = self.base / "config.json"
        name = f"{weekly.PREFIX}_1.json"
        (self.base / "backups").mkdir()
        (self.base / "backups" / name).write_text(json.dumps({"kind": "nothing"}))
        self.assertEqual([k["n"] for k in self.ok("backup")["kept"]], [name])
        self.assertIn("/app/s/", self.ok("backup", {"kind": "kept", "name": name})["url"])
        self.assertEqual(self.api("backup", {"kind": "use", "name": name}, self.token)[1]["error"], "backup_bad")
        self.assertEqual(self.api("backup", {"kind": "kept", "name": "../config.json"}, self.token)[0], 404)
        self.ok("backup", {"kind": "drop", "name": name})
        self.assertEqual(self.ok("backup")["kept"], [])

    def test_yes_to_all_leaves_deleting_out(self) -> None:
        flows, base = self.router._flows, {"src": "rule:x", "n": "K", "acts": [], "v": {}, "w": ["fl_w_announce", {"name": "A"}], "y": ["fl_y_none", {}]}
        with mock.patch.object(flows, "view", return_value={"asks": [{**base, "id": "a", "pin": False}, {**base, "id": "b", "pin": True}]}), \
             mock.patch.object(self.router, "_flow_settle", return_value={"s": "done"}) as settle:
            self.assertEqual(self.ok("flowask", {"id": "all"}), {"n": 1, "bad": 0})
        settle.assert_called_once_with("a", True)


class PushTests(test_webui.WebUiBase):
    URL = "https://fcm.googleapis.com/fcm/send/abc"

    def ok(self, name: str, body: Any, who: dict[str, str]) -> dict[str, Any]:
        code, out = self.api(name, body, who)
        self.assertEqual(code, 200, (name, out))
        return out

    def test_a_closed_browser_is_woken_and_told_what_is_new(self) -> None:
        me, push, sent = self.enter(remember=True), self.ui.push, []

        class Answer:
            def __enter__(self) -> None: ...
            def __exit__(self, *_a: Any) -> None: ...

        def urlopen(req: Any, **_k: Any) -> Answer:
            sent.append(req)
            if gone:
                raise urllib.error.HTTPError(req.full_url, 410, "", {}, None)  # type: ignore[arg-type]
            return Answer()
        gone: list[int] = []
        for bad in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://fcm.googleapis.com.evil.example/x", "https://u@fcm.googleapis.com/x"):
            self.assertEqual(self.api("push", {"a": "on", "url": bad}, me)[0], 400, bad)
        self.assertEqual(self.ok("push", {"a": "on", "url": self.URL}, me), {"on": True})
        push._waiting = True   # the test sends itself
        with mock.patch("core.webpush.urllib.request.urlopen", urlopen):
            push.deliver()
            self.assertEqual(sent, [], "nothing new yet")
            notices.LOG.add("<b>Bitti</b>\nUbuntu", False, "list-done")
            with mock.patch.object(self.ui, "_push_quiet", return_value=True):
                push._quiet = self.ui._push_quiet
                push.deliver()
                self.assertEqual(sent, [], "quiet hours")
            push._quiet = lambda: False
            push.deliver()
            head = {k.lower(): v for k, v in sent[0].header_items()}
            self.assertEqual((sent[0].full_url, sent[0].data, head["ttl"]), (self.URL, b"", "86400"), "nothing about the alert goes outside")
            token, key = re.fullmatch(r"vapid t=(\S+), k=(\S+)", head["authorization"]).groups()  # type: ignore[union-attr]
            raw = [base64.urlsafe_b64decode(p + "==") for p in (*token.split("."), key)]
            self.assertEqual(json.loads(raw[1])["aud"], "https://fcm.googleapis.com")
            der = b"".join(b"\x02" + bytes([len(n)]) + n for n in (b"\0" + raw[2][:32], b"\0" + raw[2][32:]))
            self.assertTrue(verify_es256((int.from_bytes(raw[3][1:33], "big"), int.from_bytes(raw[3][33:], "big")),
                                         token.rsplit(".", 1)[0].encode(), b"\x30" + bytes([len(der)]) + der))
            self.assertEqual([r["x"] for r in self.ok("pushnews", {"url": self.URL}, me)["list"]], ["Bitti\nUbuntu"])
            self.assertEqual(self.ok("pushnews", {"url": self.URL}, me)["list"], [], "told once")
            self.assertEqual(self.ok("push", {"a": "test", "url": self.URL, "text": "Deneme"}, me)["r"], "ok")
            self.assertEqual(self.ok("pushnews", {"url": self.URL}, me)["list"][0]["x"], "Deneme")
            gone.append(1)
            self.assertEqual(self.ok("push", {"a": "test", "url": self.URL}, me)["r"], "gone")
            self.assertEqual(self.ok("push", {"a": "ask", "url": self.URL}, me), {"on": False})
            self.ok("push", {"a": "on", "url": self.URL}, me)
            self.ok("logout", {}, me)
            sent.clear()
            notices.LOG.add("Yeni", True, "du")
            push.deliver()
        self.assertEqual((sent, push._subs()), ([], []), "a browser that signed out gets nothing")

    def test_the_owners_lists_are_the_owners(self) -> None:
        self.store.add("Can", "baska-parola", sections=["files"])
        self.ui.sync()
        self.cfg["extras"] = dict.fromkeys(("shows", "unpack", "convert", "movies"), True)
        can = self.enter("Can", "baska-parola")
        for name, body in (("shows", None), ("movies", None), ("extras", None), ("extras", {"movies": False}), ("extrakit", {"kind": "rar"}), ("showpick", {"id": "x", "tv": 1})):
            self.assertEqual(self.api(name, body, can)[0], 403, name)
        self.assertEqual(self.ok("session", None, can)["ex"], {"unpack": True, "convert": True})
        self.assertEqual(self.api("unpack", {"path": str(self.host.base / "config.json")}, can)[0], 403, "only its own folders")

    def test_what_makes_it_an_app(self) -> None:
        def get(path: str) -> tuple[int, str, bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request("GET", path)
            resp = conn.getresponse()
            out = resp.status, resp.getheader("Content-Type") or "", resp.read()
            conn.close()
            return out
        code, kind, body = get("/manifest.webmanifest")
        self.assertEqual((code, kind), (200, "application/manifest+json"))
        for icon in json.loads(body)["icons"]:
            self.assertEqual(get(icon["src"])[2][:4], b"\x89PNG")
        self.assertIn("javascript", get("/sw.js")[1])
        self.assertIn("text/html", get("/ui/icons/../index.html")[1], "only the icons are there")


class UnpackTests(test_automation_details.unittest.TestCase):
    def setUp(self) -> None:
        self.dir = str(test_miniapp.tmpdir())

    def open(self, name: str) -> str:
        return unpack.unpack(os.path.join(self.dir, name), self.dir, lambda _n: None)

    def test_a_hostile_archive_stays_in_its_folder(self) -> None:
        with zipfile.ZipFile(f"{self.dir}/a.zip", "w") as z:
            for name in ("../out.txt", "in/ok.txt", "in/more.txt"):
                z.writestr(name, "x")
            link = zipfile.ZipInfo("in/link")
            link.external_attr = 0o120777 << 16
            z.writestr(link, "/etc/passwd")
        with tarfile.open(f"{self.dir}/b.tar.gz", "w:gz") as t:
            for name in ("../../out.txt", "one/a.txt", "two/b.txt"):
                info = tarfile.TarInfo(name)
                info.size = 1
                t.addfile(info, io.BytesIO(b"x"))
            link2 = tarfile.TarInfo("one/link")
            link2.type, link2.linkname = tarfile.SYMTYPE, "/etc"
            t.addfile(link2)
        self.assertEqual(sorted(os.listdir(self.open("a.zip"))), ["more.txt", "ok.txt"])
        made = self.open("b.tar.gz")
        self.assertEqual((os.path.basename(made), sorted(os.listdir(made)), os.listdir(f"{made}/one")), ("b", ["one", "two"], ["a.txt"]))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.dir), "out.txt")))
        self.assertTrue(self.open("a.zip").endswith("in (2)"), "nothing is overwritten")

    def test_what_cannot_be_opened_leaves_nothing_behind(self) -> None:
        Path(self.dir, "c.zip").write_bytes(b"PK\x03\x04no")
        with zipfile.ZipFile(f"{self.dir}/d.zip", "w") as z:
            z.writestr("a", b"0" * 5000)

        def stop(_n: int) -> None:
            raise ValueError("stop")
        for name, code in (("c.zip", "broken"), ("e.txt", "kind")):
            with self.assertRaises(unpack.UnpackError) as seen:
                self.open(name)
            self.assertEqual(str(seen.exception), code)
        with self.assertRaises(ValueError):
            unpack.unpack(f"{self.dir}/d.zip", self.dir, stop)
        with mock.patch.object(unpack, "_room", return_value=10), self.assertRaises(unpack.UnpackError) as full:
            self.open("d.zip")
        self.assertEqual(str(full.exception), "no_space")
        self.assertEqual(sorted(os.listdir(self.dir)), ["c.zip", "d.zip"])
        self.assertEqual([unpack.kind_of(n) for n in ("x.part1.rar", "x.part02.rar", "x.r00", "x.7z", "x.tar.xz")], ["rar", "", "", "7z", "tar"])


class LibraryTests(test_automation_details.unittest.TestCase):
    def test_names_say_what_a_file_is(self) -> None:
        for path, want in (("/d/The.Film.1999.1080p.x264.mkv", {"k": "m", "n": "The Film", "y": 1999}), ("/d/2012.2009.720p.mkv", {"k": "m", "n": "2012", "y": 2009}),
                           ("/d/Blade.Runner.2049.2017.2160p.mkv", {"k": "m", "n": "Blade Runner 2049", "y": 2017}), ("/d/Klasor (2001)/film.mkv", {"k": "m", "n": "Klasor", "y": 2001}),
                           ("/d/Dizi.Adi.S02E05.720p.mkv", {"k": "s", "n": "Dizi Adi", "y": 0, "s": 2, "e": 5}), ("/d/Uzun Dizi/Sezon 1/S01E02.mkv", {"k": "s", "n": "Uzun Dizi", "y": 0, "s": 1, "e": 2})):
            self.assertEqual(library.describe(path), want, path)

    def test_a_scan_asks_once_and_keeps_what_it_learned(self) -> None:
        base, asked, on = test_miniapp.tmpdir(), [], [True]
        for name in ("Big.Film.2001.mkv", "Dizi.S01E01.mkv", "Dizi.S01E02.mkv", "sample.mkv", "small.mkv"):
            with open(base / name, "wb") as f:
                f.truncate((1 if name == "small.mkv" else 40) << 20)

        def ask(url: str, timeout: int = 15) -> Any:
            asked.append(url)
            if "tvmaze" in url:
                return {"name": "Dizi", "image": {"medium": "https://static.tvmaze.com/a.jpg"}, "summary": "<p>A &amp; B</p>", "url": "u"}
            return {"query": {"pages": {"1": {"index": 1, "title": "Other"}, "2": {"index": 2, "title": "Big Film (film)", "description": "2001 film", "thumbnail": {"source": "https://upload.wikimedia.org/b.jpg"}}}}}
        lib = library.Library(base, lambda: on[0], lambda: False)
        with mock.patch.object(library, "ask_json", ask), mock.patch.object(library, "PAUSE_SEC", 0):
            lib.run([str(base)], "tr")
            data = lib.load()
            self.assertEqual(sorted(i["n"] for i in data["items"]), ["Big Film", "Dizi", "Dizi"])
            self.assertEqual({v["th"][-5:] for v in data["info"].values()}, {"a.jpg", "b.jpg"})
            self.assertEqual(len(asked), 2, "each film and each series once")
            lib.run([str(base)], "tr")
            self.assertEqual(len(asked), 2, "what is known is not asked again")
            on[0] = False
            (base / "Big.Film.2001.mkv").unlink()
            lib.run([str(base)], "tr")
            self.assertEqual(len(lib.load()["items"]), 3, "switched off: nothing runs")


class ExtraPageTests(quiet(FilePageTests)):  # type: ignore[misc]
    def off(self, name: str, body: Any = None) -> None:
        code, out = self.api(name, body, self.token)
        self.assertEqual((code, out["error"]), (409, "extra_off"), name)

    def test_everything_is_off_until_somebody_switches_it_on(self) -> None:
        self.assertEqual(self.api("session", None, self.token)[1]["ex"], dict.fromkeys(("shows", "unpack", "convert", "movies", "gate", "frame"), False))
        for name, body in (("shows", None), ("movies", None), ("showfind?q=abc", None), ("unpack", {"path": "/x"}), ("convert", {"path": "/x", "mode": "mp4"}), ("movies", {"a": "scan"})):
            self.off(name, body)
        self.assertNotIn("unpack", [t[0] for t in self.ok("flowparts")["then"]])
        self.assertTrue(self.ok("extras", {"unpack": True})["on"]["unpack"])
        self.assertIn("unpack", [t[0] for t in self.ok("flowparts")["then"]])
        self.assertEqual(self.api("extras", {"unpack": "x"}, self.token)[0], 400)
        self.assertGreater(self.ok("extras")["ram"], 0)

    def wait(self) -> dict[str, Any]:
        for _ in range(200):
            job = self.ok("filejob")
            if not job["running"]:
                return job
            time.sleep(0.02)
        raise AssertionError("the job does not end")

    def test_an_archive_is_opened_as_a_job(self) -> None:
        self.ok("extras", {"unpack": True})
        self.router._config_path = None
        with zipfile.ZipFile(self.base / "p.zip", "w") as z:
            z.writestr("ic/a.txt", "a")
        with mock.patch.object(self.web.mini, "_guard"):
            self.ok("unpack", {"path": str(self.base / "p.zip")})
            job = self.wait()
        self.assertEqual((job["ok"], job["made"], (self.base / "ic" / "a.txt").read_text()), (1, "ic", "a"))
        self.assertEqual(self.api("unpack", {"path": str(self.base / "film.mkv")}, self.token)[0], 423 if self.PIN else 400)

    def test_a_rule_opens_what_a_torrent_brought(self) -> None:
        self.ok("extras", {"unpack": True})
        hands = FlowHands(self.router)
        with zipfile.ZipFile(self.base / "t.zip", "w") as z:
            z.writestr("yeni/a.txt", "a")
        torrent = {"hash": H1, "content_path": str(self.base / "t.zip")}
        with mock.patch.object(self.qbt, "get_torrents", create=True, return_value=[torrent]):
            hands.do({"k": "unpack", "h": [H1]})
            self.assertTrue((self.base / "yeni" / "a.txt").is_file())
            self.ok("extras", {"unpack": False})
            with self.assertRaises(RuntimeError):
                hands.do({"k": "unpack", "h": [H1]})

    def test_my_series_have_dates(self) -> None:
        self.ok("extras", {"shows": True})
        self.ok("flowgoal", {"name": "series", "v": {"shows": [{"name": "Dizi", "last": [1, 2]}]}})
        answer = {"id": 5, "name": "Dizi", "url": "u", "image": None, "status": "Running", "_embedded": {
            "nextepisode": {"season": 1, "number": 4, "name": "Yeni", "airdate": "2027-01-03", "airstamp": "2027-01-03T20:00:00+00:00"}}}
        with mock.patch("core.shows.ask_json", return_value=answer), mock.patch("core.shows.time.sleep"):
            for _ in range(100):
                out = self.ok("shows")
                if not out["busy"]:
                    break
                time.sleep(0.02)
        show = out["list"][0]
        self.assertEqual((show["i"]["next"]["e"], show["i"]["prev"], show["last"]), (4, None, [1, 2]))
        self.ok("showpick", {"id": show["id"], "tv": 9})
        self.assertEqual(self.api("showpick", {"id": "x", "tv": 9}, self.token)[0], 400)

    def test_a_video_needs_the_program_and_memory(self) -> None:
        self.ok("extras", {"convert": True})
        with mock.patch.object(self.web.mini, "_guard"), mock.patch.object(convert, "program", return_value=""):
            self.assertEqual(self.api(f"convert?path={self.base / 'film.mkv'}", None, self.token)[1]["error"], "cv_tool")
        with mock.patch.object(self.web.mini, "_guard"), mock.patch.object(convert, "program", return_value="/bin/true"), mock.patch.object(convert, "free_kb", return_value=1000), \
             mock.patch.object(convert, "look", return_value={"secs": 5, "video": "h264", "audio": "aac"}):
            self.assertEqual(self.api("convert", {"path": str(self.base / "film.mkv"), "mode": "mp4"}, self.token)[1]["error"], "cv_memory")
        self.assertIn("copy", convert.command("f", "a", "b", "mp4", {"video": "h264", "audio": "ac3"}))
