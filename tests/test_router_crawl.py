"""Button crawl of the whole bot: the real BotRouter, fake qBittorrent / Telegram, no outside world.

Every command is sent and every button reachable from the main menu and the command replies is
pressed. No command or button may raise, and no background job may fail. External commands
(subprocess), the network (urllib, socket) and threads are switched off for the whole test.
"""

from __future__ import annotations

import io
import json
import logging
import socket
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any
from unittest import mock

from core.auth import AuthManager
from core.state import StateStore
from tests.helpers import bencode, telegram_html_errors, tmpdir, translator, utf16_len

H1 = "0123456789abcdef0123456789abcdef01234567"
H2 = "89abcdef0123456789abcdef0123456789abcdef"
H3 = "fedcba9876543210fedcba9876543210fedcba98"
ADMIN = 7


def _torrent(h: str, name: str, state: str, progress: float, save: str) -> dict[str, Any]:
    return {"hash": h, "name": name, "state": state, "progress": progress, "size": 3 << 30, "total_size": 3 << 30,
            "downloaded": int((3 << 30) * progress), "uploaded": 1 << 30, "dlspeed": 1500000 if progress < 1 else 0,
            "upspeed": 25000, "ratio": 0.4, "eta": 3600 if progress < 1 else 8640000, "num_seeds": 12, "num_leechs": 3,
            "num_complete": 40, "num_incomplete": 9, "category": "linux", "tags": "iso", "save_path": save,
            "content_path": f"{save}/{name}", "added_on": 1700000000, "completion_on": 1700003600 if progress >= 1 else 0,
            "seeding_time": 7200, "time_active": 9000, "priority": 1, "seq_dl": False, "auto_tmm": False,
            "dl_limit": 0, "up_limit": 0, "magnet_uri": f"magnet:?xt=urn:btih:{h}&dn={name}", "tracker": "udp://t.example:80",
            "last_activity": 1700005000, "availability": 1.0, "force_start": False}


class FakeQbt:
    def __init__(self, save: str) -> None:
        self.save = save
        self.calls: list[str] = []
        self.torrents = [_torrent(H1, "Ubuntu 24.04 ISO", "downloading", 0.42, save),
                         _torrent(H2, "Debian <12> netinst", "uploading", 1.0, save),
                         _torrent(H3, "Fedora 41", "stoppedDL", 0.1, save)]

    def __getattr__(self, name: str):
        def _rec(*a: Any, **k: Any) -> None:
            self.calls.append(name)
        return _rec

    def get_connection_info(self): return {"url": "http://127.0.0.1:8080", "username": "admin", "has_password": True, "verify_ssl": False}
    def get_app_version(self): return "v5.0.2"
    def get_webapi_version(self): return "2.11.2"
    def get_preferences(self): return {"save_path": self.save, "dl_limit": 0, "up_limit": 0, "alt_dl_limit": 1024, "alt_up_limit": 512,
                                       "queueing_enabled": True, "max_active_downloads": 3, "listen_port": 51413, "dht": True}
    def get_transfer_info(self): return {"dl_info_speed": 1500000, "up_info_speed": 25000, "dl_info_data": 5 << 30, "up_info_data": 1 << 30,
                                         "connection_status": "connected", "dht_nodes": 321, "dl_rate_limit": 0, "up_rate_limit": 0}
    def get_speed_limits_mode(self): return False
    def get_torrents(self, **k): return [dict(t) for t in self.torrents]
    def get_torrent(self, h): return next((dict(t) for t in self.torrents if t["hash"] == h), None)
    def get_torrent_files(self, h):
        return [{"index": 0, "name": "ubuntu/ubuntu.iso", "size": 3 << 30, "progress": 0.4, "priority": 1},
                {"index": 1, "name": "ubuntu/sample/sample.mkv", "size": 1 << 20, "progress": 1.0, "priority": 0},
                {"index": 2, "name": "ubuntu/readme.nfo", "size": 2048, "progress": 1.0, "priority": 1}]
    def get_torrent_trackers(self, h): return [{"url": "udp://t.example:80/announce", "status": 2, "num_peers": 4, "num_seeds": 3, "num_leeches": 1, "msg": ""},
                                               {"url": "** [DHT] **", "status": 2, "num_peers": 9, "msg": ""}]
    def get_torrent_peers(self, h, rid=0):
        return {"peers": {"1.2.3.4:6881": {"ip": "1.2.3.4", "port": 6881, "client": "qBittorrent 5.0", "country_code": "de", "country": "Germany",
                                           "progress": 0.5, "dl_speed": 1024, "up_speed": 0, "flags": "D", "connection": "BT", "relevance": 1}}}
    def get_categories(self): return {"linux": {"name": "linux", "savePath": self.save + "/linux"}, "film": {"name": "film", "savePath": ""}}
    def get_tags(self): return ["iso", "4k"]
    def get_main_log(self, *a, **k): return [{"id": 1, "message": "qBittorrent v5.0.2 started", "timestamp": 1700000000, "type": 1}]
    def get_rss_items(self, with_data=False): return {"Linux": {"url": "https://example.org/rss", "articles": [{"title": "Ubuntu 1080p"}]}}
    def get_rss_rules(self): return {"Dizi": {"enabled": True, "mustContain": "1080p", "affectedFeeds": ["https://example.org/rss"]}}
    def get_search_plugins(self): return []
    def export_torrent(self, h): return bencode({"info": {"name": "x", "length": 1, "piece length": 16384, "pieces": b"x" * 20}})
    def test_and_update_credentials(self, **k): return "v5.0.2"


class FakeTG:
    def __init__(self) -> None:
        self.mid = 1000
        self.out: list[dict[str, Any]] = []
        self.answers: list[tuple] = []

    def _msg(self, chat_id, text, markup):
        self.mid += 1
        self.out.append({"chat_id": chat_id, "text": text, "markup": markup, "message_id": self.mid})
        return {"message_id": self.mid}

    def send_message(self, chat_id, text, reply_markup=None, **kw): return self._msg(chat_id, text, reply_markup)
    def edit_message_text(self, chat_id, message_id, text, reply_markup=None, **kw):
        self.out.append({"chat_id": chat_id, "text": text, "markup": reply_markup, "message_id": message_id})
        return {"message_id": message_id}
    def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None, **kw):
        self.out.append({"chat_id": chat_id, "text": "", "markup": reply_markup, "message_id": message_id})
    def answer_callback_query(self, cb_id, text=None, show_alert=False): self.answers.append((text, show_alert)); return True
    def delete_message(self, chat_id, message_id): return True
    def send_document(self, chat_id, filename, content, caption=None, **kw): return self._msg(chat_id, caption or filename, kw.get("reply_markup"))
    def send_document_file(self, chat_id, path, filename, caption=None, **kw): return self._msg(chat_id, caption or filename, None)
    def get_file(self, file_id): return {"file_path": "documents/x.torrent", "file_size": 200}
    def download_file(self, file_path, **kw):
        return bencode({"announce": "udp://t.example:80", "info": {"name": "Arch ISO", "piece length": 16384, "pieces": b"y" * 20,
                                                                    "files": [{"length": 5, "path": ["arch.iso"]}, {"length": 2, "path": ["sample", "s.mkv"]}]}})
    def get_me(self): return {"username": "test_qbot", "id": 1}


class _NoSocket:
    def __init__(self, *a, **k): pass
    def setsockopt(self, *a): pass
    def settimeout(self, *a): pass
    def sendto(self, *a): return 102
    def connect(self, *a): raise OSError("offline")
    def connect_ex(self, *a): return 111
    def fileno(self): return -1
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): pass


def _offline(*a, **k):
    raise urllib.error.URLError("offline (test)")


def _no_proc(cmd, *a, **k):
    return subprocess.CompletedProcess(cmd, 1, "", "not available in tests")


class _NoPopen:
    def __init__(self, *a, **k):
        self.pid = 999999
        self.returncode = 1
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(b"")
    def communicate(self, *a, **k): return b"", b""
    def wait(self, *a, **k): return 1
    def poll(self): return 1
    def kill(self): pass
    def terminate(self): pass


def _commands():
    from handlers import commands as C
    out = []
    for c in C.COMMANDS:
        out.append("/" + c.name)
        out.extend("/" + a for a in c.aliases)
    return out


COMMANDS = _commands() + ["/speed dl 2.5", "/find ubuntu", "/sysinfo disk", "/logs qbt", "/search ubuntu",
                          "/add magnet:?xt=urn:btih:" + H1.upper() + "&dn=New", "/rss list",
                          "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Pasted+Magnet&tr=udp%3A%2F%2Ft.example%3A80",
                          "/unknowncmd", "hello"]


def _fake_search(query, engines=None, qbt=None, max_results=25, **kw):
    items = [{"title": f"{query} <{i}> & co", "info_hash": f"{i + 1:040x}", "magnet": f"magnet:?xt=urn:btih:{i + 1:040x}",
              "size": (i + 1) << 28, "seeders": 50 - i, "leechers": i, "source": "APIBay"} for i in range(12)]
    return {"results": items, "stats": {"apibay": {"ok": True, "count": 12, "error": ""}}, "elapsed_sec": 0.4}


class RouterCrawlTests(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        import handlers.router as R
        media_log = logging.getLogger("qbot.media")     # the offline test rescan logs a warning on purpose
        self.addCleanup(media_log.setLevel, media_log.level)
        media_log.setLevel(logging.ERROR)
        from core import clock
        self.addCleanup(clock.apply, "")                # the time zone panel is crawled: restore the TZ
        self.d = tmpdir()
        save = self.d / "downloads"
        save.mkdir()
        (save / "orphan.!qB").write_text("x")
        cfg = self.d / "config.json"
        cfg.write_text(json.dumps({"telegram": {"bot_token": "1:a", "admin_ids": [ADMIN], "user_ids": [8]},
                                   "qbittorrent": {"url": "http://127.0.0.1:8080", "password": "pw"},
                                   # Confine the File Manager to the test dir so crawling it never touches real files.
                                   "filemanager": {"roots": [str(self.d)]}}))
        self.state = StateStore(self.d / "state.json")
        self.tg = FakeTG()
        self.qbt = FakeQbt(str(save))
        self.bg_errors: list[str] = []
        self.patches = [
            mock.patch.object(subprocess, "run", _no_proc),
            mock.patch.object(subprocess, "Popen", _NoPopen),
            mock.patch.object(subprocess, "check_output", lambda *a, **k: (_ for _ in ()).throw(OSError("no"))),
            mock.patch.object(urllib.request, "urlopen", _offline),
            mock.patch.object(socket, "socket", _NoSocket),
            mock.patch.object(socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))),
            mock.patch.object(threading.Thread, "start", lambda self: None),
            mock.patch("time.sleep", lambda s: None),
            # The search engines use a thread pool (threads do not start in the test): fake results
            mock.patch("handlers.features.search.search_torrents", _fake_search),
            mock.patch("core.automation_parts.watchlist.search_torrents", _fake_search),
        ]
        for p in self.patches:
            p.start()
        self.r = R.BotRouter(tg=self.tg, qbt=self.qbt, auth=AuthManager([ADMIN], [8]), translator=translator("tr"), state=self.state,
                             config_path=cfg, cfg=json.loads(cfg.read_text()), app_version="2.25.0", default_save_path=str(save),
                             disk_paths=[str(save)], smart_devices=[], log_file=self.d / "qbot.log",
                             watchdog_restart_cmd="/opt/etc/init.d/S89qbittorrent restart")
        (self.d / "qbot.log").write_text("2026-01-01 INFO started\n")
        from core.security import AuditLog
        self.r._audit = AuditLog(self.d / "audit.log")  # must not write into the repository folder

        def run_now(fn, *args, **_kw):
            try:
                fn(*args)
            except Exception as exc:  # background errors count as crawl failures too
                self.bg_errors.append(f"{getattr(fn, '__name__', fn)}: {type(exc).__name__}: {exc}")
        self.r._run_bg = run_now
        self.r._pc_thread = run_now
        # loops that wait for a state change: the fake qBittorrent never changes, return without waiting
        self.r._wait_torrent_state = lambda sh, pred, timeout_sec=2.0: self.r._find_by_short_hash(sh)

    def tearDown(self) -> None:
        self.r._executor.shutdown(wait=False)
        for p in reversed(self.patches):
            p.stop()

    def _message(self, text: str, uid: int = ADMIN) -> dict[str, Any]:
        return {"message": {"message_id": 1, "from": {"id": uid, "first_name": "Ali", "language_code": "tr"},
                            "chat": {"id": 100, "type": "private"}, "text": text}}

    def _buttons(self, start: int) -> list[tuple]:
        found = []
        for m in self.tg.out[start:]:
            for row in (m.get("markup") or {}).get("inline_keyboard", []):
                for b in row:
                    if b.get("callback_data"):
                        found.append((b["callback_data"], m["message_id"]))
        return found

    def _validate_outputs(self, failures: list[str]) -> None:
        """Every message: valid Telegram HTML within 4096; every button: data <= 64 bytes, text not empty."""
        for m in self.tg.out:
            text = m.get("text") or ""
            if text:
                for err in telegram_html_errors(text):
                    failures.append(f"HTML {err}: {text[:80]!r}")
                if utf16_len(text) > 4096:
                    failures.append(f"too long ({utf16_len(text)}): {text[:60]!r}")
            for row in (m.get("markup") or {}).get("inline_keyboard", []):
                for b in row:
                    if not str(b.get("text") or "").strip():
                        failures.append(f"empty button text: {b}")
                    data = b.get("callback_data")
                    if data is not None and len(str(data).encode("utf-8")) > 64:
                        failures.append(f"callback_data > 64 bytes: {data}")

    def test_every_command_and_reachable_button(self) -> None:
        failures: list[str] = []
        for text in COMMANDS:
            before = len(self.tg.out)
            try:
                self.r.handle_update(self._message(text))
            except Exception as exc:
                failures.append(f"{text}: {type(exc).__name__}: {exc}")
            self.assertGreaterEqual(len(self.tg.out), before, text)
        doc = {"message": {"message_id": 2, "from": {"id": ADMIN}, "chat": {"id": 100, "type": "private"},
                           "document": {"file_id": "f1", "file_name": "arch.torrent", "file_size": 200}}}
        try:
            self.r.handle_update(doc)
        except Exception as exc:
            failures.append(f"document: {type(exc).__name__}: {exc}")

        queue = self._buttons(0)
        seen: set[str] = set()
        pressed = 0
        while queue and pressed < 2500:
            data, mid = queue.pop(0)
            if data in seen:
                continue
            seen.add(data)
            pressed += 1
            before = len(self.tg.out)
            cb = {"id": f"cb{pressed}", "from": {"id": ADMIN}, "data": data,
                  "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}
            try:
                self.r._handle_callback(cb)
            except Exception as exc:
                failures.append(f"{data}: {type(exc).__name__}: {exc}")
                continue
            queue.extend(self._buttons(before))
        failures += self.bg_errors
        self._validate_outputs(failures)
        self.assertEqual(sorted(set(failures)), [])
        self.assertGreater(pressed, 300, "tarama beklenenden az dugmeye basti")
        kinds = {d.split(":")[0] for d in seen}
        for k in ("mn", "hb", "tr", "pa", "sy", "cf", "up", "pc", "sh", "bk", "lg", "cl", "sv", "dk", "ln"):
            self.assertIn(k, kinds)

    def test_every_command_in_every_language(self) -> None:
        """Every command in every language: no errors, valid HTML, within Telegram's limits."""
        from core.i18n import SUPPORTED_LANGUAGES
        failures: list[str] = []
        for code, _flag, _name in SUPPORTED_LANGUAGES:
            self.r._tr.set_user_language(ADMIN, code)
            for text in COMMANDS:
                try:
                    self.r.handle_update(self._message(text))
                except Exception as exc:
                    failures.append(f"[{code}] {text}: {type(exc).__name__}: {exc}")
        failures += self.bg_errors
        self._validate_outputs(failures)
        self.assertEqual(sorted(set(failures)), [])

    def test_read_only_user_cannot_change_anything(self) -> None:
        for text in ("/menu", "/list", "/settings", "/update", "/pauseall"):
            self.r.handle_update(self._message(text, uid=8))
        self.qbt.calls.clear()
        for data, mid in self._buttons(0):
            cb = {"id": "c", "from": {"id": 8}, "data": data, "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}
            self.r._handle_callback(cb)
        changing = [c for c in self.qbt.calls if not c.startswith("get_")]
        self.assertEqual(changing, [])
        self.assertEqual(self.bg_errors, [])


class FullServicesCrawlTests(RouterCrawlTests):
    """The same crawl with every background service wired in, as main.py does, and every optional
    feature switched on, so the panels of the automations, the monitors and the heartbeat are
    crawled with real data as well. The services' threads never start."""

    def setUp(self) -> None:
        super().setUp()
        import handlers.router as R
        from core.automation import AutomationService
        from core.config import DEFAULT_CONFIG, load_config
        from core.heartbeat import Heartbeat
        from core.notifier import CompletionNotifier
        from core.scheduler import SpeedScheduler
        from monitor.health_watcher import HealthWatcher

        hb_log = logging.getLogger("qbot.heartbeat")    # the offline test ping logs a warning on purpose
        self.addCleanup(hb_log.setLevel, hb_log.level)
        hb_log.setLevel(logging.ERROR)
        # A computer with an IP is configured: its "wait until it is on / off" loop must not run for real
        wait = mock.patch("core.computer.ComputerManager.wait_for", lambda *a, **k: None)
        wait.start()
        self.patches.append(wait)
        save = str(self.d / "downloads")
        cfg_path = self.d / "config.json"
        on = {
            "telegram": {"bot_token": "1:a", "admin_ids": [ADMIN], "user_ids": [8], "operator_ids": [9]},
            "qbittorrent": {"url": "http://127.0.0.1:8080", "password": "pw", "default_save_path": save},
            "filemanager": {"roots": [str(self.d)]},   # keep the crawled File Manager inside the test dir
            "disk_guard": {"enabled": True, "path": save},
            "disk_forecast": {"enabled": True},
            "traffic": {"enabled": True},
            "wan_monitor": {"enabled": True},
            "heartbeat": {"enabled": True, "url": "https://hc-ping.com/abc"},
            "auto_backup": {"enabled": False},
            "category_rules": {"enabled": True, "rules": [{"category": "linux", "move_to": save + "/done", "delete_after_seed": True}]},
            "auto_recover": {"enabled": True},
            "oom_guardian": {"enabled": True},
            "digest": {"enabled": True},
            "quiet_hours": {"enabled": True},
            "watchlist": {"enabled": True, "interval_h": 3, "items": [{"q": "ubuntu", "min_seeders": 5}]},
            "media_server": {"enabled": True, "kind": "plex", "url": "http://192.168.1.20:32400", "token": "plex-secret"},
            "computers": {"extra": [{"name": "Office", "mac": "aa:bb:cc:dd:ee:ff", "ip": "192.168.1.20"}],
                          "schedules": [{"pc": 0, "action": "wake", "days": "weekdays", "time": "07:30"}]},
        }
        cfg_path.write_text(json.dumps(on))
        cfg, _warnings = load_config(cfg_path)
        self.assertIn("heartbeat", DEFAULT_CONFIG)
        stop = threading.Event()
        tr = self.r._tr
        auto = AutomationService(qbt=self.qbt, tg=self.tg, translator=tr, notify_chat_ids=[ADMIN], stop_event=stop,
                                 state=self.state, oom_cfg=cfg["oom_guardian"], digest_cfg=cfg["digest"],
                                 quiet_cfg=cfg["quiet_hours"], auto_tasks_cfg=cfg["auto_tasks"],
                                 disk_guard_cfg=cfg["disk_guard"], traffic_cfg=cfg["traffic"],
                                 wan_monitor_cfg=cfg["wan_monitor"], disk_paths=[save], smart_devices=[],
                                 default_save_path=save, app_version="2.25.0", github_repo="TheDarkRoot/qBot",
                                 auto_backup_cfg=cfg["auto_backup"], disk_forecast_cfg=cfg["disk_forecast"],
                                 config_path=cfg_path, watchlist_cfg=cfg["watchlist"], search_cfg=cfg["search"])
        notifier = CompletionNotifier(qbt=self.qbt, tg=self.tg, translator=tr, notify_chat_ids=[ADMIN], stop_event=stop,
                                      state=self.state, watchdog_cfg=dict(cfg["watchdog"]), smart_rules_cfg=cfg["smart_rules"],
                                      quiet_check=auto.is_quiet_now, auto_recover_cfg=cfg["auto_recover"],
                                      category_rules_cfg=cfg["category_rules"], media_server_cfg=cfg["media_server"])
        scheduler = SpeedScheduler(qbt=self.qbt, tg=self.tg, translator=tr, notify_chat_ids=[ADMIN], stop_event=stop,
                                   cfg=cfg["scheduler"])
        watcher = HealthWatcher(tg=self.tg, translator=tr, notify_chat_ids=[ADMIN], stop_event=stop, cfg=cfg["monitor"])
        heartbeat = Heartbeat(cfg["heartbeat"], stop, lambda: True, user_agent="qBot/test")
        self.r._executor.shutdown(wait=False)
        self.r = R.BotRouter(tg=self.tg, qbt=self.qbt, auth=AuthManager([ADMIN], [8], operator_ids=[9]), translator=tr,
                             state=self.state, config_path=cfg_path, cfg=cfg, app_version="2.25.0", default_save_path=save,
                             disk_paths=[save], smart_devices=[], log_file=self.d / "qbot.log", scheduler=scheduler,
                             watcher=watcher, notifier=notifier, automation=auto, heartbeat=heartbeat,
                             watchdog_restart_cmd="/opt/etc/init.d/S89qbittorrent restart")
        from core.security import AuditLog
        self.r._audit = AuditLog(self.d / "audit.log")

        def run_now(fn, *args, **_kw):
            try:
                fn(*args)
            except Exception as exc:
                self.bg_errors.append(f"{getattr(fn, '__name__', fn)}: {type(exc).__name__}: {exc}")
        self.r._run_bg = run_now
        self.r._pc_thread = run_now
        self.r._wait_torrent_state = lambda sh, pred, timeout_sec=2.0: self.r._find_by_short_hash(sh)
        self.auto = auto

    def test_service_panels_were_crawled(self) -> None:
        self.r.handle_update(self._message("/settings"))
        queue = self._buttons(0)
        seen: set[str] = set()
        while queue and len(seen) < 2500:
            data, mid = queue.pop(0)
            if data in seen:
                continue
            seen.add(data)
            before = len(self.tg.out)
            self.r._handle_callback({"id": "c", "from": {"id": ADMIN}, "data": data,
                                     "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}})
            queue.extend(self._buttons(before))
        kinds = {d.split(":")[0] for d in seen}
        for k in ("rc", "wn", "tf", "dk", "hk", "cg", "ab", "om", "dg", "qh", "ss", "ms", "at", "tz", "wl", "md", "qp"):
            self.assertIn(k, kinds)
        self.assertEqual(self.bg_errors, [])
        texts = "\n".join(m["text"] for m in self.tg.out)
        self.assertIn("hc-ping.com", texts)            # the heartbeat panel shows the monitor's host only
        self.assertNotIn("/abc", texts)
        self.assertNotIn("plex-secret", texts)          # the media server token is never shown

    def test_operator_controls_torrents_but_nothing_else(self) -> None:
        cfg_before = (self.d / "config.json").read_bytes()
        for text in ("/start", "/menu", "/list", "/settings", "/update", "/pc", "/wake", "/pauseall", "/search ubuntu",
                     "/speed dl 2", "/backup", "/sysinfo"):
            self.r.handle_update(self._message(text, uid=9))
        queue = self._buttons(0)
        seen: set[str] = set()
        failures: list[str] = []
        while queue and len(seen) < 1500:
            data, mid = queue.pop(0)
            if data in seen:
                continue
            seen.add(data)
            before = len(self.tg.out)
            cb = {"id": "c", "from": {"id": 9}, "data": data, "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}
            try:
                self.r._handle_callback(cb)
            except Exception as exc:
                failures.append(f"{data}: {type(exc).__name__}: {exc}")
                continue
            queue.extend(self._buttons(before))
        self.assertEqual(failures + self.bg_errors, [])
        self.assertEqual((self.d / "config.json").read_bytes(), cfg_before)
        changing = {c for c in self.qbt.calls if not c.startswith("get_")}
        self.assertTrue(changing & {"pause_torrents", "resume_torrents", "set_global_download_limit"}, changing)
        kinds = {d.split(":")[0] for d in seen}
        self.assertFalse(kinds & {"cf", "sh", "up", "us", "bk", "sv", "op"}, kinds)


if __name__ == "__main__":
    unittest.main()
