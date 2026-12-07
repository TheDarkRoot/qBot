"""Yonetim (ops) ve arac (tools) panelleri icin dugme taramasi.

Her panelin acilis ekranindan baslar, ekrandaki her dugmeye (callback_data) basar ve yeni acilan
ekranlardaki dugmelere de basmaya devam eder. Hicbir dugme istisna firlatmamalidir. Dis komutlar,
ag ve qBittorrent sahte nesnelerle degistirilir; cihazda hicbir sey calistirilmaz.
"""

from __future__ import annotations

import json
import unittest
from typing import Any, Dict, List, Set, Tuple
from unittest import mock

import handlers.router_parts.ops_panels as OPS
import handlers.router_parts.tools_panels as TOOLS
from core.auth import AuthManager
from tests.helpers import bare_router, tmpdir

H = "0123456789abcdef0123456789abcdef01234567"
OPS_KINDS = ("tm", "rs", "sv", "op", "sm", "om", "dg", "ss", "ms", "us")
TOOLS_KINDS = ("sr", "ct", "pr", "bk", "qh", "rl", "at", "pf", "mp")
TORRENT = {"hash": H, "name": "Ubuntu ISO", "category": "linux", "tags": "iso, lts", "save_path": "/mnt/d",
           "state": "uploading", "progress": 1.0, "size": 4 << 30, "priority": 0, "num_seeds": 3, "num_leechs": 1,
           "dlspeed": 0, "upspeed": 2048, "ratio": 1.5, "auto_tmm": False, "seq_dl": False}


class FakeQbt:
    """Panellerin kullandigi qBittorrent cagrilarina makul yanitlar verir ve cagrilari kaydeder."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.feeds = {"Linux": {"url": "https://example.org/rss", "articles": [{"title": "Ubuntu 1080p"}, {"title": "Debian 720p"}]}}
        self.rules: Dict[str, Any] = {"Dizi": {"enabled": True, "mustContain": "1080p", "affectedFeeds": ["https://example.org/rss"]}}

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
    r._cfg = json.loads(cfg_path.read_text())
    r._auth = AuthManager([7], [8])
    r._qbt = FakeQbt()
    r._run_bg = lambda fn, *a: fn(*a)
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


def _buttons(markup: Any) -> List[str]:
    out: List[str] = []
    for row in (markup or {}).get("inline_keyboard", []) if isinstance(markup, dict) else []:
        for b in row:
            data = b.get("callback_data")
            if data:
                out.append(data)
    return out


_PKG = {"name": "python3", "old": "3.11.1", "new": "3.11.2"}
FAKES = {
    (OPS, "list_entware_services"): lambda *a, **k: [
        {"name": n, "path": "/opt/etc/init.d/" + n, "status": "running", "detail": "", "is_self": str(n == "S99qbot").lower()}
        for n in ("S89qbittorrent", "S99qbot")],
    (OPS, "control_entware_service"): lambda *a, **k: (True, "OK"),
    (OPS, "check_opkg_updates"): lambda *a, **k: {"supported": True, "ok": True, "error": "", "packages": [dict(_PKG)],
                                                  "checked_at": "01.01.2026 10:00"},
    (OPS, "run_opkg_upgrade"): lambda *a, **k: {"ok": True, "returncode": 0, "error": "", "upgraded": [dict(_PKG)],
                                                "remaining": [], "duration_sec": 3},
    (OPS, "standby_disk"): lambda *a, **k: (True, "standby", ""),
    (OPS, "start_smart_short_test"): lambda *a, **k: {"ok": False, "error": "smartctl not found"},
    (OPS, "get_smart_test_snapshot"): lambda *a, **k: {},
    (OPS, "fetch_public_trackers"): lambda *a, **k: (["udp://t2.example:1337/announce"], True),
    (OPS, "read_live_memory_stats"): lambda *a, **k: {"ram_total_mb": 512.0, "ram_used_mb": 380.0, "ram_pct": 74.2,
                                                      "swap_total_mb": 0.0, "swap_used_mb": 0.0, "swap_pct": 0.0, "qbt_rss_mb": 120.5},
    (TOOLS, "search_torrents"): lambda *a, **k: [],
    (TOOLS, "get_public_ip"): lambda *a, **k: ("203.0.113.5", "ipify"),
}


class PanelCrawlTests(unittest.TestCase):
    def setUp(self) -> None:
        self._patches = [mock.patch.object(mod, name, fn, create=False) for (mod, name), fn in FAKES.items() if hasattr(mod, name)]
        self._patches.append(mock.patch("time.sleep", lambda s: None))
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()

    def _seeds(self, r) -> List[Tuple[str, Any]]:
        sh = H[:12]
        seeds: List[Tuple[str, Any]] = [
            ("tm", r.render_torrent_manage(dict(TORRENT), sh, "all", 0)),
            ("rs", r.render_rss_panel(100, tab="feeds")),
            ("rs", r.render_rss_panel(100, tab="rules")),
            ("om", r.render_oom_panel()), ("dg", r.render_digest_panel()), ("ss", r.render_scheduler_settings()),
            ("ms", r.render_monitor_settings()), ("us", r.render_users_settings()),
            ("sr", r.render_search_home()), ("ct", r.render_categories_panel(100)), ("bk", r.render_backup_panel()),
            ("qh", r.render_quiet_panel()), ("rl", r.render_smart_rules_panel()), ("at", r.render_auto_tasks_panel()),
            ("pf", r.render_profiles_panel()), ("mp", r.render_menu_pins_panel()),
        ]
        r.send_services_bg(100, 5)
        r.send_opkg_check_bg(100, 5)
        return seeds

    def test_every_reachable_button_works(self) -> None:
        r = _router()
        seeds = self._seeds(r)
        for _, (text, markup) in seeds:
            self.assertTrue(text.strip())
        queue: List[str] = [d for _, (_, mk) in seeds for d in _buttons(mk)]
        queue += [d for _, _, mk in r.updates for d in _buttons(mk)]
        seen: Set[str] = set()
        failures: List[str] = []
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
                if parts[0] in OPS_KINDS:
                    handled = r._ops_handle_callback(parts[0], "cb", 100, 5, 7, parts, True)
                else:
                    handled = r._tools_handle_callback(parts[0], "cb", 100, 5, 7, parts, True)
                self.assertTrue(handled, data)
            except Exception as exc:  # tarama tum hatalari toplar
                failures.append(f"{data}: {type(exc).__name__}: {exc}")
                continue
            for _, _, mk in r.updates[before_u:]:
                queue.extend(_buttons(mk))
            for _, mk in r.sent_msgs[before_s:]:
                queue.extend(_buttons(mk))
        self.assertEqual(failures, [])
        self.assertGreater(pressed, 80, "tarama beklenenden az ekran gezdi")
        self.assertTrue(set(OPS_KINDS) - {"sm"} <= {d.split(":")[0] for d in seen})

    def test_non_admin_is_refused(self) -> None:
        r = _router()
        for kind in OPS_KINDS:
            self.assertTrue(r._ops_handle_callback(kind, "cb", 100, 5, 8, [kind, "m"], False))
        for kind in TOOLS_KINDS:
            r._tools_handle_callback(kind, "cb", 100, 5, 8, [kind, "m"], False)
        self.assertTrue(r._tg.calls)
        self.assertFalse(r.updates)
        self.assertFalse(r._ops_handle_callback("zz", "cb", 100, 5, 7, ["zz"], True))
        self.assertFalse(r._tools_handle_callback("zz", "cb", 100, 5, 7, ["zz"], True))

    def test_cancelled_inputs_return_to_panels(self) -> None:
        r = _router()
        for field in ("v25:tm_move", "v25:rss_feed", "v25:rss_rule", "v25:oom_thr", "v26:sr_query", "v26:ct_new", "v26:qh_from"):
            meta = {"sh": H[:12], "flt": "all", "page": 0, "uid": 7}
            consume = r._ops_consume_input if field.startswith("v25:") else r._tools_consume_input
            self.assertTrue(consume(100, field, 5, "/cancel", meta), field)
        self.assertFalse(r._ops_consume_input(100, "zz:x", 5, "a", {}))
        self.assertFalse(r._tools_consume_input(100, "zz:x", 5, "a", {}))

    def test_speed_and_time_helpers(self) -> None:
        self.assertEqual(OPS._parse_speed_to_kb("0"), 0)
        self.assertEqual(OPS._parse_speed_to_kb("2"), 2048)
        self.assertEqual(OPS._parse_speed_to_kb("500"), 500)
        with self.assertRaises(ValueError):
            OPS._parse_speed_to_kb("-1")
        self.assertTrue(OPS._fmt_elapsed(3725))
        self.assertTrue(OPS._fmt_limit_kb(0, "∞"))


if __name__ == "__main__":
    unittest.main()
