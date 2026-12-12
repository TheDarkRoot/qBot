"""Button crawl for the management (ops) and tool panels.

Starts at every panel's first screen, presses every button on it (callback_data) and keeps pressing
the buttons of every screen that opens. No button may raise. External commands, the network and
qBittorrent are replaced by fakes; nothing runs on the device.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import unittest
from typing import Any
from unittest import mock

import handlers.features as FEATURES
import handlers.features._shared as SHARED
from core.auth import AuthManager
from tests.helpers import bare_router, consume, press, tmpdir

FEATURE_MODULES = [importlib.import_module(f"handlers.features.{m.name}") for m in pkgutil.iter_modules(FEATURES.__path__)]

H = "0123456789abcdef0123456789abcdef01234567"
OPS_KINDS = ("tm", "rs", "sv", "op", "sm", "om", "dg", "ss", "ms", "us")
TOOLS_KINDS = ("sr", "ct", "pr", "bk", "qh", "rl", "at", "pf", "mp", "hk", "ab", "cg")
TORRENT = {"hash": H, "name": "Ubuntu ISO", "category": "linux", "tags": "iso, lts", "save_path": "/mnt/d",
           "state": "uploading", "progress": 1.0, "size": 4 << 30, "priority": 0, "num_seeds": 3, "num_leechs": 1,
           "dlspeed": 0, "upspeed": 2048, "ratio": 1.5, "auto_tmm": False, "seq_dl": False}


class FakeQbt:
    """Gives plausible answers to the qBittorrent calls the panels make and records the calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.feeds = {"Linux": {"url": "https://example.org/rss", "articles": [{"title": "Ubuntu 1080p"}, {"title": "Debian 720p"}]}}
        self.rules: dict[str, Any] = {"Dizi": {"enabled": True, "mustContain": "1080p", "affectedFeeds": ["https://example.org/rss"]}}

    def __getattr__(self, name: str):
        def _rec(*a: Any, **k: Any) -> None:
            self.calls.append(name)
        return _rec

    def get_rss_items(self, with_data: bool = False): return self.feeds
    def get_rss_rules(self): return dict(self.rules)
    def set_rss_rule(self, name, dfn): self.rules[name] = dfn
    def remove_rss_rule(self, name): self.rules.pop(name, None)
    def get_categories(self): return {"linux": {"name": "linux", "savePath": "/mnt/d/linux"}, "film": {"name": "film", "savePath": ""}}
    def get_tags(self): return ["iso", "lts", "4k"]
    def get_torrent_trackers(self, h): return [{"url": "udp://t.example:80/announce", "status": 2, "num_peers": 4, "msg": ""}]
    def get_torrent_peers(self, h, rid=0):
        return {"peers": {"1.2.3.4:6881": {"ip": "1.2.3.4", "port": 6881, "client": "qB 5", "country_code": "de", "progress": 0.5,
                                         "dl_speed": 1024, "up_speed": 0, "flags": "D", "connection": "BT"}}}
    def get_connection_info(self): return {"url": "http://127.0.0.1:8080", "username": "admin", "has_password": True, "verify_ssl": False}
    def test_and_update_credentials(self, **k): return "5.0.0"
    def get_torrents(self, **k): return [dict(TORRENT)]
    def get_app_preferences(self): return {"queueing_enabled": True, "max_active_downloads": 3}


def _router():
    d = tmpdir()
    cfg_path = d / "config.json"
    cfg = {"telegram": {"bot_token": "1:a", "admin_ids": [7], "user_ids": [8]}, "qbittorrent": {"url": "http://127.0.0.1:8080"},
           "servers": {"active": "ev", "profiles": [{"name": "ev", "url": "http://127.0.0.1:8080", "username": "a", "password": "b"},
                                                    {"name": "nas", "url": "https://nas:8080", "username": "u", "password": "p"}]}}
    cfg_path.write_text(json.dumps(cfg))
    r = bare_router(cfg_path)
    r._cfg.update(json.loads(cfg_path.read_text()))
    r._auth = AuthManager([7], [8])
    r._qbt = FakeQbt()
    r._run_bg = lambda fn, *a, **k: fn(*a)
    r._find_by_short_hash = lambda sh: dict(TORRENT)
    r._default_save_path = "/mnt/d"
    r._secrets = []
    r._app_version = "9.9.9"
    r._scheduler = None
    r._watcher = None
    r._smart_devices = ["/dev/sda"]
    r._disk_paths = ["/mnt/d"]
    r._install_dir = d
    return r


def _buttons(markup: Any) -> list[str]:
    out: list[str] = []
    for row in (markup or {}).get("inline_keyboard", []) if isinstance(markup, dict) else []:
        for b in row:
            data = b.get("callback_data")
            if data:
                out.append(data)
    return out


_PKG = {"name": "python3", "old": "3.11.1", "new": "3.11.2"}
FAKES = {
    "list_entware_services": lambda *a, **k: [
        {"name": n, "path": "/opt/etc/init.d/" + n, "status": "running", "detail": "", "is_self": str(n == "S99qbot").lower()}
        for n in ("S89qbittorrent", "S99qbot")],
    "control_entware_service": lambda *a, **k: (True, "OK"),
    "check_opkg_updates": lambda *a, **k: {"supported": True, "ok": True, "error": "", "packages": [dict(_PKG)],
                                                  "checked_at": "01.01.2026 10:00"},
    "run_opkg_upgrade": lambda *a, **k: {"ok": True, "returncode": 0, "error": "", "upgraded": [dict(_PKG)],
                                                "remaining": [], "duration_sec": 3},
    "standby_disk": lambda *a, **k: (True, "standby", ""),
    "start_smart_short_test": lambda *a, **k: {"ok": False, "error": "smartctl not found"},
    "get_smart_test_snapshot": lambda *a, **k: {},
    "fetch_public_trackers": lambda *a, **k: (["udp://t2.example:1337/announce"], True),
    "read_live_memory_stats": lambda *a, **k: {"ram_total_mb": 512.0, "ram_used_mb": 380.0, "ram_pct": 74.2,
                                                      "swap_total_mb": 0.0, "swap_used_mb": 0.0, "swap_pct": 0.0, "qbt_rss_mb": 120.5},
    "search_torrents": lambda *a, **k: {"results": [], "stats": {}, "elapsed_sec": 0.0},
    "get_public_ip": lambda *a, **k: ("203.0.113.5", "ipify"),
}


class PanelCrawlTests(unittest.TestCase):
    def setUp(self) -> None:
        self._patches = []
        for name, fn in FAKES.items():
            mods = [m for m in FEATURE_MODULES if hasattr(m, name)]
            self.assertTrue(mods, f"{name} hicbir ozellik modulunde yok: sahte yerlestirilemedi")
            self._patches += [mock.patch.object(m, name, fn) for m in mods]
        self._patches.append(mock.patch("time.sleep", lambda s: None))
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()

    def _seeds(self, r) -> list[tuple[str, Any]]:
        sh = H[:12]
        seeds: list[tuple[str, Any]] = [
            ("tm", r.render_torrent_manage(dict(TORRENT), sh, "all", 0)),
            ("rs", r.render_rss_panel(100, tab="feeds")),
            ("rs", r.render_rss_panel(100, tab="rules")),
            ("om", r.render_oom_panel()), ("dg", r.render_digest_panel()), ("ss", r.render_scheduler_settings()),
            ("ms", r.render_monitor_settings()), ("us", r.render_users_settings()),
            ("sr", r.render_search_home()), ("ct", r.render_categories_panel(100)), ("bk", r.render_backup_panel()),
            ("qh", r.render_quiet_panel()), ("rl", r.render_smart_rules_panel()), ("at", r.render_auto_tasks_panel()),
            ("pf", r.render_profiles_panel()), ("mp", r.render_menu_pins_panel()),
            ("hk", r.render_heartbeat_panel()), ("ab", r.render_auto_backup_panel()), ("cg", r.render_category_rules_panel()),
        ]
        r.send_services_bg(100, 5)
        r.send_opkg_check_bg(100, 5)
        return seeds

    def _crawl(self, r) -> tuple[set[str], list[str], dict[str, dict[str, Any]], int]:
        """Press every reachable button; return (pressed data, failures, armed input fields, count)."""
        seeds = self._seeds(r)
        for _, (text, markup) in seeds:
            self.assertTrue(text.strip())
        queue: list[str] = [d for _, (_, mk) in seeds for d in _buttons(mk)]
        queue += [d for _, _, mk in r.updates for d in _buttons(mk)]
        seen: set[str] = set()
        failures: list[str] = []
        armed: dict[str, dict[str, Any]] = {}
        pressed = 0
        while queue and pressed < 600:
            data = queue.pop(0)
            parts = data.split(":")
            if data in seen or parts[0] not in OPS_KINDS + TOOLS_KINDS:
                continue
            seen.add(data)
            pressed += 1
            before_u, before_s = len(r.updates), len(r.sent_msgs)
            r._pending_inputs.clear()
            try:
                handled = press(r, data)
                self.assertTrue(handled, data)
            except Exception as exc:  # the crawl collects every failure
                failures.append(f"{data}: {type(exc).__name__}: {exc}")
                continue
            for pending in r._pending_inputs.values():
                armed.setdefault(pending["field"], dict(pending.get("meta") or {}))
            for _, _, mk in r.updates[before_u:]:
                queue.extend(_buttons(mk))
            for _, mk in r.sent_msgs[before_s:]:
                queue.extend(_buttons(mk))
        return seen, failures, armed, pressed

    def test_every_reachable_button_works(self) -> None:
        r = _router()
        seen, failures, _armed, pressed = self._crawl(r)
        self.assertEqual(failures, [])
        self.assertGreater(pressed, 80, "the crawl visited fewer screens than expected")
        self.assertTrue(set(OPS_KINDS) - {"sm"} <= {d.split(":")[0] for d in seen})

    def test_every_text_input_saves_only_known_settings(self) -> None:
        """Answer every input prompt the crawl can arm with typical values; every save must be a
        known setting with the right type (SettingsStore raises ConfigError otherwise)."""
        import core.settings_store as STORE

        r = _router()
        _seen, failures, armed, _pressed = self._crawl(r)
        self.assertEqual(failures, [])
        self.assertGreater(len(armed), 15, sorted(armed))
        bad: list[str] = []
        saved: set[tuple[str, str]] = set()
        real_check = STORE.check_setting

        def _check(section: str, field: str, value: Any) -> None:
            try:
                real_check(section, field, value)
            except Exception as exc:
                bad.append(f"{section}.{field}={value!r}: {exc}")
                raise
            saved.add((section, field))

        samples = ("15", "60", "02:30", "1.5", "5M", "https://example.org/rss", "Dizi", "abc", "0", "/cancel")
        with mock.patch.object(STORE, "check_setting", _check):
            for field, meta in sorted(armed.items()):
                for val in samples:
                    meta2 = dict(meta, sh=meta.get("sh", H[:12]), uid=7)
                    try:
                        consume(r, field, val, meta2)
                    except Exception as exc:  # consume must never raise: errors are shown to the user
                        failures.append(f"{field}={val!r}: {type(exc).__name__}: {exc}")
        self.assertEqual(failures, [])
        self.assertEqual(bad, [])
        self.assertGreater(len(saved), 10, sorted(saved))

    def test_non_admin_is_refused(self) -> None:
        r = _router()
        for kind in OPS_KINDS + TOOLS_KINDS:
            self.assertTrue(press(r, f"{kind}:m:0:all:0", uid=8, admin=False))
        self.assertTrue(r._tg.calls)
        self.assertFalse(r.updates)
        self.assertFalse(press(r, "zz:x"))

    def test_cancelled_inputs_return_to_panels(self) -> None:
        r = _router()
        for field in ("tm:move", "rs:feed", "rs:rule", "om:cooldown_min", "sr:query", "ct:add", "qh:start"):
            meta = {"sh": H[:12], "flt": "all", "page": 0, "uid": 7}
            self.assertTrue(consume(r, field, "/cancel", meta), field)
            self.assertEqual(r.sent_msgs, [], field)  # cancelled: no error message
        self.assertFalse(consume(r, "zz:x", "a"))

    def test_speed_and_time_helpers(self) -> None:
        self.assertEqual(SHARED._parse_speed_to_kb("0"), 0)
        self.assertEqual(SHARED._parse_speed_to_kb("2"), 2048)
        self.assertEqual(SHARED._parse_speed_to_kb("500"), 500)
        with self.assertRaises(ValueError):
            SHARED._parse_speed_to_kb("-1")
        self.assertTrue(SHARED._fmt_elapsed(3725))
        self.assertTrue(SHARED._fmt_limit_kb(0, "∞"))


if __name__ == "__main__":
    unittest.main()
