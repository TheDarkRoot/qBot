"""Navigation buttons, Back targets, menus and removed screens."""

from __future__ import annotations

import json
import logging
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

import main
from core.config import DEFAULT_CONFIG
from core.state import StateStore
from tests import test_router_crawl as _RC
from tests.helpers import _cbs, bare_router, full_router, tmpdir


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

    def test_disk_button_on_smart_tab_with_back(self) -> None:
        # v2.43.0 (H): three tabs. Every tab has Back; the per-disk buttons live on the S.M.A.R.T. (dsk) tab.
        r = bare_router()
        r._disk_paths = []
        r._smart_devices = []
        r._default_save_path = "/tmp"
        r._watcher = None
        r.set_smart_devices_cache = lambda chat_id, devs: None
        with mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value=self._snapshot()), \
                mock.patch("handlers.router_parts.system.collect_network_snapshot", return_value={"supported": False}), \
                mock.patch("handlers.router_parts.system.discover_storage_mounts", return_value=[]):
            cbs_by_tab = {}
            for tab in ("sum", "sto", "dsk"):
                _t, mk = r._render_sysinfo(tab, chat_id=5)
                cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
                cbs_by_tab[tab] = cbs
                self.assertIn("hb:sy", cbs, f"no Back button on {tab}")
            # v2.43.1 (#3): per-disk buttons live on the Storage (sto) tab now, not the S.M.A.R.T. tab.
            self.assertIn("sm:d:0", cbs_by_tab["sto"], "no disk button on the Storage tab")
            self.assertNotIn("sm:d:0", cbs_by_tab["sum"], "disk buttons should not be on the summary tab")
            self.assertNotIn("sm:d:0", cbs_by_tab["dsk"], "disk buttons moved off the S.M.A.R.T. tab")


def _ctx(data: str):
    from handlers.routing import CallbackCtx
    parts = data.split(":")
    return CallbackCtx(cb={"id": "c", "data": data}, cb_id="c", chat_id=1, msg_id=2, user_id=1, parts=parts, role="admin")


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


class FmNavFixTests(unittest.TestCase):
    """v2.41.1 fixes: FM directory previous-page button + icon-only trash button."""

    def _fm(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from core.filemanager import FileManager
        self._td = TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        root = os.path.realpath(self._td.name)
        for i in range(30):   # > FM_PER_PAGE (12) so there are several pages
            (Path(root) / f"f{i:02d}.txt").write_text("x", encoding="utf-8")
        r = bare_router()
        r._filemanager = FileManager(roots=[root], allow_write=True)
        r._fm_load(100, root)
        return r

    def _cbs(self, mk):
        return [b["callback_data"] for row in mk["inline_keyboard"] for b in row if "callback_data" in b]

    def test_first_page_has_next_no_prev(self) -> None:
        r = self._fm()
        _t, mk = r._fm_dir_view(100)
        cbs = self._cbs(mk)
        self.assertIn("fm:pg:1", cbs)                 # next page
        self.assertNotIn("fm:pg:-1", cbs)             # no previous on page 0

    def test_middle_page_has_prev_and_next(self) -> None:
        r = self._fm()
        r._fm_get(100)["page"] = 1
        _t, mk = r._fm_dir_view(100)
        cbs = self._cbs(mk)
        self.assertIn("fm:pg:0", cbs)                 # previous page now present
        self.assertIn("fm:pg:2", cbs)                 # next page

    def test_trash_button_is_icon_only(self) -> None:
        r = self._fm()
        _t, mk = r._fm_storages_view(100)
        labels = [b["text"] for row in mk["inline_keyboard"] for b in row if b.get("callback_data") == "fm:tr"]
        self.assertTrue(labels)
        self.assertNotIn("Trash", labels[0])
        self.assertNotIn("Çöp", labels[0])
        self.assertTrue(labels[0].startswith("🗑"))


class InputCleanupTests(unittest.TestCase):
    def test_consumed_input_deletes_user_message(self) -> None:
        r = full_router()
        r._arm_input(7, 7, "smart_hour", 2, {})
        r._consume_pending_input(7, 7, 999, "4")
        self.assertIn(("delete", 999), r._tg.calls)


class BackButtonTests(_RC.FullServicesCrawlTests):
    ROOTS = ("cf:m", "hb:sy", "hb:tr")
    # RSS feeds/rules are two tabs of one screen; the other two are picks that redraw or finish a dialog.
    FINE = {("rs:fd", "rs:rl"), ("rs:rl", "rs:fd"), ("rs:fdl", "rs:rl"), ("rs:rd", "rs:fd"), ("rs:rt", "rs:fd"),
            ("nt:m", "nt:kd"), ("cg:new", "cg:pk")}
    SKIP = ("ln:", "fm:", "dt:", "ls:", "ac:", "tm:", "nw:", "mn:", "so:", "ba:", "dc:", "lv:")

    def test_back_returns_to_the_screen_that_opened_it(self) -> None:
        """Press every settings/system button; Back must lead to a screen like the one it was pressed on.
        Buttons that only redraw a panel, or finish a dialog on an earlier one, open nothing new."""
        def fam(cb: str) -> str:
            return cb if cb.startswith("cf:c:") else ":".join(cb.split(":")[:2])

        def same(a: set[str], b: set[str]) -> bool:
            return len(a & b) / max(1, len(a | b)) >= 0.5
        screens: dict[str, tuple[str | None, set[str]]] = {}
        opened: list[tuple[str, str]] = []
        queue: deque[tuple[str, str | None]] = deque((r, None) for r in self.ROOTS)
        while queue and len(screens) < 700:
            data, parent = queue.popleft()
            if parent is not None:
                opened.append((parent, data))
            if data in screens:
                continue
            before = len(self.tg.out)
            self.r._handle_callback({"id": "c", "from": {"id": _RC.ADMIN}, "data": data,
                                     "message": {"message_id": 1, "chat": {"id": 100, "type": "private"}}})
            shown = [m for m in self.tg.out[before:] if (m.get("markup") or {}).get("inline_keyboard")]
            if not shown:
                continue
            btns = [(b["text"].strip(), b["callback_data"]) for row in shown[-1]["markup"]["inline_keyboard"]
                    for b in row if b.get("callback_data")]
            screens[data] = (next((c for text, c in btns if text == "↩️"), None), {fam(c) for _t, c in btns} - {"mn:home"})
            queue.extend((c, data) for text, c in btns if text not in ("↩️", "🏠", "🔄") and not c.startswith(self.SKIP))
        wrong: set[str] = set()
        for parent, data in opened:
            if data not in screens or screens[data][0] is None or screens[parent][0] is None and parent not in self.ROOTS:
                continue   # no Back button, or the parent is a prompt with only Cancel
            back, keys = screens[data]
            up = screens[parent][0]
            if back == parent or fam(str(back)) == fam(parent) or same(keys, screens[parent][1]):
                continue
            if back in screens and same(screens[back][1], screens[parent][1]):
                continue
            if up in screens and same(keys, screens[up][1]):
                continue   # the action finished and went back up by itself
            if (fam(parent), fam(data)) in self.FINE:
                continue
            wrong.add(f"{fam(parent)} -> {fam(data)}: back {back}")
        self.assertGreater(len(screens), 150)
        self.assertEqual(sorted(wrong), [])

    def test_audit_log_left_the_pin_panel(self) -> None:
        cbs = _cbs(self.r._render_pin_panel()[1])
        self.assertFalse([c for c in cbs if c.startswith("cf:aud")])
        self.assertIn("cf:sec", cbs)
        self.assertIn("cf:aud:s", _cbs(self.r._render_settings_security()[1]))


for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    setattr(BackButtonTests, _name, None)


class ActiveTasksRemovedTests(unittest.TestCase):
    def test_old_buttons_open_the_main_menu(self) -> None:
        r = full_router()
        for parts in (["az", "m"], ["az", "c"]):
            with mock.patch.object(r, "_update_msg") as upd, mock.patch.object(r, "_ack") as ack:
                r._cb_az(mock.Mock(chat_id=7, msg_id=2, cb_id="1", parts=parts, is_admin=True))
            ack.assert_called_once()
            cbs = _cbs(upd.call_args.kwargs["reply_markup"])
            self.assertIn("fm:m", cbs)
            self.assertFalse([c for c in cbs if c.startswith("az:")])

    def test_every_feature_it_listed_has_its_own_button(self) -> None:
        r = full_router()
        cbs = set()
        for mk in (r._render_settings_category("aut")[1], r._render_settings_category("ntf")[1], r._render_settings_category("dl")[1],
                   r._render_settings_security()[1], r._render_system_hub()[1]):
            cbs |= set(_cbs(mk))
        self.assertLessEqual({"dk:m", "rc:m", "rl:m", "om:m", "ms:m", "at:m", "dg:m", "qh:m", "sc:rf", "cf:gen",
                              "cf:in:wd", "cf:pin", "tf:m"}, cbs)

    def test_compact_mode_is_dropped_from_the_state(self) -> None:
        d = tmpdir()
        state = StateStore(d / "state.json")
        state.set("compact_mode", True, durable=True)
        main.migrate_legacy_state_flags(json.loads(json.dumps(DEFAULT_CONFIG)), d / "config.json", state, logging.getLogger("t"))
        self.assertIsNone(state.get("compact_mode"))


if __name__ == "__main__":
    unittest.main()
