"""v2.33 (step 1): navigation icons and menu-structure fixes.

- M/G: navigation buttons are icon-only; the torrent list's nav row is ↩️ (Torrents) · ⬅️ prev · 🔄 · ➡️ next
  · 🏠, with no ⬅️ on the first page and no ➡️ on the last; Back never pages.
- Bug A: service status is detected by reading the whole init script (S99qbot's status case is near the end).
- Bug B: the "qBittorrent back online" notification offers All, not Errored.
- Bug E: the Short test / Standby buttons and a Back button show on both System & Disk tabs.
- Bug I: Security & Access no longer repeats PIN and Terminal.
- Bug K: Download & Speed no longer repeats the Scheduler settings button.
- Bug J: menu shortcuts are listed alphabetically with a Rescan button.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import bare_router, tmpdir, translator


class NavIconTests(unittest.TestCase):
    def test_nav_buttons_are_icon_only(self) -> None:
        r = bare_router()
        self.assertEqual(r._btn_back("x:y"), {"text": "↩️", "callback_data": "x:y"})
        self.assertEqual(r._btn_home(), {"text": "🏠", "callback_data": "mn:home"})
        self.assertEqual(r._btn_refresh("x")["text"], "🔄")
        self.assertEqual(r._btn_cancel("x")["text"], "❌")
        self.assertEqual(r._btn_prev("x")["text"], "⬅️")
        self.assertEqual(r._btn_next("x")["text"], "➡️")

    def test_nav_row_order_and_optional_pages(self) -> None:
        r = bare_router()
        full = r._nav_row(back="b", prev="p", refresh="r", next="n")
        self.assertEqual([x["text"] for x in full], ["↩️", "⬅️", "🔄", "➡️", "🏠"])
        self.assertEqual([x["callback_data"] for x in full], ["b", "p", "r", "n", "mn:home"])
        first = r._nav_row(back="b", refresh="r", next="n")   # first page: no prev
        self.assertEqual([x["text"] for x in first], ["↩️", "🔄", "➡️", "🏠"])
        last = r._nav_row(back="b", prev="p", refresh="r")    # last page: no next
        self.assertEqual([x["text"] for x in last], ["↩️", "⬅️", "🔄", "🏠"])
        self.assertEqual([x["text"] for x in r._nav_row(back="b", home=False)], ["↩️"])

    def test_no_inline_nav_button_keeps_a_text_label(self) -> None:
        # Every inline back/prev/next/refresh label was reduced to its icon across the handlers.
        root = Path(__file__).resolve().parent.parent / "handlers"
        banned = ("btn_back')}", "btn_prev')}", "btn_next')}", "btn_refresh')}")
        offenders = [str(p) for p in root.rglob("*.py")
                     if any(b in p.read_text(encoding="utf-8") for b in banned)]
        self.assertEqual(offenders, [])


class ServiceStatusTests(unittest.TestCase):
    def test_custom_status_near_end_of_script_is_detected(self) -> None:
        from monitor.entware_ops import _detect_status_subcmd
        d = tmpdir()
        script = d / "S99qbot"
        body = "#!/bin/sh\n" + ("# padding line to push the case past 4 KB\n" * 200)
        body += 'case "$1" in\n    start) start ;;\n    status) status ;;\nesac\n'
        script.write_text(body)
        self.assertGreater(len(body), 4096)
        self.assertEqual(_detect_status_subcmd(script), "status")

    def test_rc_func_service_uses_check(self) -> None:
        from monitor.entware_ops import _detect_status_subcmd
        d = tmpdir()
        script = d / "S80dropbear"
        script.write_text("#!/bin/sh\nENABLED=yes\nPROCS=dropbear\n. /opt/etc/init.d/rc.func\n")
        self.assertEqual(_detect_status_subcmd(script), "check")


class ReconnectNotificationTests(unittest.TestCase):
    def test_back_online_offers_all_not_errored(self) -> None:
        from core import notify_buttons as nb
        tr = translator("tr")
        markup = nb.with_nav(tr, [nb.STATUS, nb.LIST_ALL])
        cbs = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertIn("nw:ls:all:0", cbs)   # notification buttons carry the nw: prefix
        self.assertNotIn("nw:ls:er:0", cbs)

    def test_watchdog_recovered_source_uses_list_all(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "core" / "notifier_parts" / "watchdog.py").read_text()
        block = src.split("def _send_watchdog_recovered", 1)[1].split("\n    def ", 1)[0]
        self.assertIn("nb.LIST_ALL", block)
        self.assertNotIn("nb.LIST_ERR", block)


class SettingsMenuTests(unittest.TestCase):
    def test_security_access_has_no_duplicate_pin_or_terminal(self) -> None:
        r = bare_router()
        _t, mk = r._render_settings_category("sec")
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertNotIn("cf:pin", cbs)   # PIN lives in Security & Connection (cf:sec)
        self.assertNotIn("sh:m", cbs)     # Terminal lives on the main menu
        self.assertIn("cf:sec", cbs)
        self.assertIn("cf:aud", cbs)

    def test_security_connection_page_still_has_pin(self) -> None:
        r = bare_router()
        r._qbt = mock.Mock()
        r._qbt.get_connection_info.return_value = {"url": "http://x", "username": "admin", "has_password": True}
        r._watchdog_restart_cmd = ""
        r._wd_auto_label = lambda: "—"
        _t, mk = r._render_settings_security()
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("cf:pin", cbs)

    def test_download_speed_has_single_scheduler(self) -> None:
        r = bare_router()
        r._qbt = mock.Mock()
        r._qbt.get_speed_limits_mode.return_value = False
        _t, mk = r._render_settings_category("dl")
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("sc:rf", cbs)       # the Scheduler itself stays
        self.assertNotIn("ss:m", cbs)     # its settings open from inside the Scheduler, not here
        self.assertEqual(cbs.count("sc:rf"), 1)


class SysinfoDiskButtonTests(unittest.TestCase):
    def _snapshot(self) -> dict:
        disk = {"device": "/dev/sdb", "smart_supported": True, "passed": True, "model": "T", "media_type": "HDD"}
        return {"os_name": "Linux", "uptime_sec": 10, "load": "0", "mem_total": 0, "swap_total": 0,
                "bot_rss": 0, "qbt_rss": 0, "disks": [], "smart": [disk], "thermals": []}

    def test_disk_button_on_both_tabs_with_back(self) -> None:
        # v2.33.2: each disk is one button that opens its panel; both tabs show it, both have Back.
        r = bare_router()
        r._disk_paths = []
        r._smart_devices = []
        r._default_save_path = "/tmp"
        r._watcher = None
        r.set_smart_devices_cache = lambda chat_id, devs: None
        with mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value=self._snapshot()), \
                mock.patch("handlers.router_parts.system.collect_network_snapshot", return_value={"supported": False}):
            for tab in ("sum", "dsk"):
                _t, mk = r._render_sysinfo(tab, chat_id=5)
                cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
                self.assertIn("sm:d:0", cbs, f"no disk button on {tab}")
                self.assertIn("hb:sy", cbs, f"no Back button on {tab}")


class MenuShortcutTests(unittest.TestCase):
    def test_shortcuts_sorted_alphabetically_with_rescan(self) -> None:
        r = bare_router()
        r._cfg = {"menu": {"pinned": []}}
        _t, mk = r.render_menu_pins_panel()
        rows = mk["inline_keyboard"]
        labels = [b["text"].split(" ", 2)[-1] for row in rows for b in row if b["callback_data"].startswith("mp:tg:")]
        self.assertEqual(labels, sorted(labels, key=str.lower))
        cbs = [b["callback_data"] for row in rows for b in row]
        self.assertIn("mp:rescan", cbs)
        self.assertIn("mp:rs", cbs)

    def test_rescan_prunes_unknown_pins(self) -> None:
        r = bare_router()
        saved: dict = {}
        r._cfg_section = lambda name: {"pinned": ["speed", "ghost_menu", "search"]}
        r._save_cfg = saved.update
        r._cb_mp(_ctx("mp:rescan"))
        self.assertEqual(saved[("menu", "pinned")], ["speed", "search"])   # ghost dropped, order kept


def _ctx(data: str):
    from handlers.routing import CallbackCtx
    parts = data.split(":")
    return CallbackCtx(cb={"id": "c", "data": data}, cb_id="c", chat_id=1, msg_id=2, user_id=1, parts=parts, role="admin")


if __name__ == "__main__":
    unittest.main()
