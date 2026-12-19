"""Main menu, status panel, hub pages and navigation integrity (v2.16.0)."""

import re
import threading
import unittest

from core.auth import AuthManager
from core.automation import AutomationService
from core.notifier import CompletionNotifier
from core.state import StateStore
from tests.helpers import ROOT, FakeTG, tmpdir, translator

CODE_FILES = [p for p in (ROOT / "handlers").rglob("*.py")] + [ROOT / "core" / "notify_buttons.py", ROOT / "core" / "automation.py", ROOT / "core" / "notifier.py"]


def _all_code() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in CODE_FILES)


class NavigationIntegrityTests(unittest.TestCase):
    def test_every_button_kind_has_a_handler(self):
        import handlers.router as R
        from handlers.routing import INPUT_KINDS, ROUTES, handler_name
        code = _all_code()
        handled = set(ROUTES) | {"nw"}  # nw: opens the notification button in a new message (pre-processing)
        for kind in ROUTES:
            self.assertTrue(callable(getattr(R.BotRouter, handler_name(kind), None)), kind)
        for kind in INPUT_KINDS:
            self.assertTrue(callable(getattr(R.BotRouter, f"_input_{kind}", None)), kind)
        used = set(re.findall(r'"callback_data": f?"(\w+):', code))
        used |= set(re.findall(r'NavItem = \("[^"]+", "\w+", "(\w+):', code))
        self.assertFalse(used - handled, f"islenmeyen dugme turleri: {sorted(used - handled)}")

    def test_settings_folder_links_exist(self):
        code = _all_code()
        cats = set(re.findall(r'"cf:c:(\w+)"', code))
        self.assertTrue(cats <= {"sec", "dl", "aut", "ntf", "mnt", "sys"}, cats)


class _Q:
    def get_connection_info(self): return {"url": "http://127.0.0.1:8080", "username": "a", "has_password": True, "verify_ssl": False}
    def get_app_version(self): return "v5.0.2"
    def get_transfer_info(self): return {"dl_info_speed": 2048, "up_info_speed": 1024, "connection_status": "connected", "dht_nodes": 7, "dl_info_data": 0, "up_info_data": 0}
    def get_speed_limits_mode(self): return False
    def get_torrents(self, **k):
        self.last_sort = (k.get("sort"), k.get("reverse"))
        return [{"hash": "a", "name": "Ubuntu 24.04 ISO", "state": "downloading"}, {"hash": "b", "name": "Debian <12>", "state": "missingFiles"},
                {"hash": "c", "name": "Fedora 41", "state": "uploading"}]
    def get_preferences(self): return {"save_path": ""}


class DashboardTests(unittest.TestCase):
    def _router(self):
        import handlers.router as R
        d = tmpdir()
        cfg = d / "config.json"; cfg.write_text("{}")
        st = StateStore(d / "state.json")
        st.set("update_cache", {"latest": "v99.0.0", "checked_at": 9e9})
        st.set("opkg_cache", {"supported": True, "count": 3, "checked_at": 9e9})
        tr = translator()
        tg = FakeTG()
        ev = threading.Event()
        auto = AutomationService(_Q(), tg, tr, [7], ev, state=st, disk_guard_cfg={"enabled": True, "min_free_gb": 5},
                                 default_save_path=str(d), quiet_cfg={"enabled": True, "start": "00:00", "end": "08:00"})
        notifier = CompletionNotifier(_Q(), tg, tr, [7], ev, state=st, auto_recover_cfg={"enabled": True})
        r = R.BotRouter(tg=tg, qbt=_Q(), auth=AuthManager([7], [8]), translator=tr, state=st, config_path=cfg, cfg={},
                        app_version="2.16.0", automation=auto, notifier=notifier, default_save_path=str(d),
                        watchdog_restart_cmd="/opt/etc/init.d/S89qbittorrent restart")
        r._run_bg = lambda fn, *a, **k: None
        return r

    def test_admin_dashboard_sections(self):
        r = self._router()
        text, markup = r._render_menu(is_admin=True)
        self.assertIn("qBot Ana Kontrol Paneli", text)
        self.assertIn("v5.0.2", text)
        self.assertIn("⬇️ 1", text)  # 1 inen
        self.assertIn("v99.0.0", text)  # new version info
        self.assertIn("<b>3</b> paket", text)  # Entware updates
        self.assertIn("🟢 Bağlı", text)
        for gone in ("DHT", "🐢", "Port", "AÇIK", "KAPALI", "⚪ <b>"):
            self.assertNotIn(gone, text)  # no port/DHT/turtle; enabled systems only, without labels
        # v2.33.3: Protection & Automation moved to the Active Tasks screen; the dashboard no longer lists it.
        self.assertNotIn("Disk Koruması", text)
        self.assertNotIn("Watchdog", text)
        self.assertLess(len(text), 4096)
        cbs = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertEqual(cbs[:6], ["pc:m", "hb:sy", "sh:m", "hb:tr", "az:m", "cf:m"])
        self.assertNotIn("st:ref", cbs)

    def test_active_tasks_screen_has_the_automation_overview(self):
        r = self._router()
        text, markup = r.render_active_tasks()
        self.assertIn("Aktif Görevler", text)
        self.assertIn("🟢 <b>Disk Koruması</b> — eşik 5,00 GB", text)
        self.assertIn("🟢 <b>Otomatik Kurtarma</b> — şu an 1 hatalı", text)
        self.assertIn("🟢 <b>Watchdog</b> — komut: <code>S89qbittorrent</code>", text)
        self.assertIn("🟢 <b>Sessiz Saatler</b> — 00:00–08:00", text)
        cbs = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertIn("mn:home", cbs)
        self.assertIn("az:m", cbs)

    def test_dashboard_system_section(self):
        text, _mk = self._router()._render_menu(is_admin=True)
        sys_at = text.index("<b>Sistem</b>")
        self.assertLess(text.index("💾 Disk"), sys_at)
        self.assertLess(sys_at, text.index("💻 Bilgisayarım"))
        self.assertLess(text.index("⌨️ Terminal"), text.index("<b>Güncellemeler</b>"))

    def test_list_footer_rows(self):
        r = self._router()
        r._per_page = 1  # 3 torrents -> 3 pages
        # v2.33 (bugs G/M): actions row has no Home; the nav row is ↩️ Torrents · ⬅️ prev · 🔄 · ➡️ next · 🏠,
        # icon-only, with no ⬅️ on the first page and no ➡️ on the last. Back (↩️) always goes to Torrents.
        _t, mk = r._render_list("all", 0, is_admin=True)
        rows = [[b["callback_data"] for b in row] for row in mk["inline_keyboard"]]
        labels = [[b["text"] for b in row] for row in mk["inline_keyboard"]]
        self.assertEqual(rows[-2], ["so:m:all:0", "ba:m:all:0"])
        self.assertEqual(rows[-1], ["hb:tr", "ls:all:0", "ls:all:1", "mn:home"])  # first page: no prev
        self.assertEqual(labels[-1], ["↩️", "🔄", "➡️", "🏠"])                      # icon-only
        _t, mk = r._render_list("all", 1, is_admin=True)  # middle page: both prev and next
        self.assertEqual([b["callback_data"] for b in mk["inline_keyboard"][-1]], ["hb:tr", "ls:all:0", "ls:all:1", "ls:all:2", "mn:home"])
        _t, mk = r._render_list("all", 2, is_admin=True)  # last page: prev but no next
        self.assertEqual([b["callback_data"] for b in mk["inline_keyboard"][-1]], ["hb:tr", "ls:all:1", "ls:all:2", "mn:home"])
        _t, mk = r._render_list("all", 0, is_admin=False)
        self.assertEqual([b["callback_data"] for b in mk["inline_keyboard"][-2]], ["so:m:all:0"])

    def test_refresh_button_forces_update_check(self):
        import time
        from unittest import mock

        import handlers.router_parts.menus as M
        r = self._router()
        hour_ago = time.time() - 3600  # newer than the 6/12-hour interval: normally not checked
        r._state.set("update_cache", {"latest": "v2.16.0", "checked_at": hour_ago})
        r._state.set("opkg_cache", {"supported": True, "count": 0, "checked_at": hour_ago})
        r._run_bg = lambda fn, *a, **k: fn(*a)
        updates = []
        r._update_msg = lambda chat_id, msg_id, text, reply_markup=None: updates.append(text)
        r._tg.answer_callback_query = lambda *a, **k: True
        _t, mk = r._render_menu(is_admin=True)
        self.assertIn("mn:rf", [b["callback_data"] for row in mk["inline_keyboard"] for b in row])
        with mock.patch.object(type(r), "_fetch_latest_github_version", lambda self: ("v99.1.0", "")), \
             mock.patch.object(M, "check_opkg_updates", lambda: {"supported": True, "ok": True, "packages": ["a", "b"]}):
            r._handle_callback({"id": "c", "from": {"id": 7}, "data": "mn:rf",
                                "message": {"message_id": 5, "chat": {"id": 7, "type": "private"}}})
        self.assertIn("kontrol ediliyor", updates[0])  # first the "kontrol ediliyor" (checking) line
        self.assertIn("v99.1.0", updates[-1])          # then the same message with the new result
        self.assertIn("<b>2</b> paket", updates[-1])
        self.assertNotIn("kontrol ediliyor", updates[-1])
        self.assertGreater(r._state.get("update_cache")["checked_at"], hour_ago + 3000)

    def test_manual_checks_update_dashboard_cache(self):
        r = self._router()
        r._record_update_check("v77.0.0")
        r._record_opkg_check({"supported": True, "ok": True, "packages": ["x"]})
        text, _ = r._render_menu(is_admin=True)
        self.assertIn("v77.0.0", text)
        self.assertIn("<b>1</b> paket", text)

    def test_callback_without_user_id_is_refused(self):
        # the bug mypy caught: a callback without from.id crashed in get_role(None)
        r = self._router()
        answers = []
        r._tg.answer_callback_query = lambda cb_id, text=None, show_alert=False: answers.append((text, show_alert))
        for frm in (None, {}, {"id": None}, {"id": "7"}):
            r._handle_callback({"id": "c1", "from": frm, "data": "mn:home",
                                "message": {"message_id": 5, "chat": {"id": 7, "type": "private"}}})
        self.assertEqual(answers, [(r._tr.t("unauthorized_toast"), True)] * 4)

    def test_user_dashboard_is_limited(self):
        r = self._router()
        text, markup = r._render_menu(is_admin=False)
        self.assertNotIn("Koruma", text)
        self.assertNotIn("Güncellemeler", text)
        self.assertEqual([b["callback_data"] for b in markup["inline_keyboard"][0]], ["hb:tr", "mn:home"])

    def test_hubs(self):
        r = self._router()
        r._set_sort(100, "sz")
        text, markup = r._render_torrents_hub(is_admin=True, chat_id=100)
        self.assertLess(text.index("Torrentler"), text.index("1. ⬇️ Ubuntu 24.04 ISO"))
        self.assertLess(text.index("3. ⬆️ Fedora 41"), text.index("Toplam"))
        self.assertIn("Debian &lt;12&gt;", text)  # HTML-safe
        from handlers.router_parts.common import _SORT_MODES
        self.assertEqual(r._qbt.last_sort, _SORT_MODES["sz"][:2])  # the last chosen sort order
        cbs = {b["callback_data"] for row in markup["inline_keyboard"] for b in row}
        self.assertTrue({"ls:all:0", "sr:m", "rs:fd", "ct:m", "cf:c:dl"} <= cbs)
        for gone in ("ls:dl:0", "ls:er:0", "gl:pa", "gl:ra", "sp:m"):
            self.assertNotIn(gone, cbs)
        _t, umk = r._render_torrents_hub(is_admin=False)
        self.assertNotIn("cf:c:dl", {b["callback_data"] for row in umk["inline_keyboard"] for b in row})
        text, markup = r._render_system_hub()
        cbs = {b["callback_data"] for row in markup["inline_keyboard"] for b in row}
        self.assertTrue({"sy:sum", "tf:m", "wn:m", "sv:ls", "op:ck", "up:ck", "lg:qbot", "cl:sc"} <= cbs)

    def test_settings_folders_and_back_buttons(self):
        r = self._router()
        _t, home = r._render_settings_home()
        self.assertEqual({b["callback_data"] for row in home["inline_keyboard"] for b in row},
                         {"cf:c:sec", "cf:c:aut", "cf:c:ntf", "cf:c:mnt", "mn:home", "cf:m"})
        r._remember_profile({"id": 7, "first_name": "Ali", "username": "ali_k"})
        info, _mk = r._render_settings_home(7)
        for needle in ("Ali", "@ali_k", "<code>7</code>", "Yönetici", "1 yönetici", "Yönlendirici", "qBittorrent"):
            self.assertIn(needle, info)
        self.assertRegex(info, r"• \w+.*: <code>\d+\.\d+\.\d+\.\d+</code>")  # at least one interface IP
        for cat in ("sec", "aut", "ntf", "mnt"):
            _t, mk = r._render_settings_category(cat)
            self.assertEqual(mk["inline_keyboard"][-1][0]["callback_data"], "cf:m", cat)
        _t, mk = r._render_settings_category("dl")  # Download & Speed now live under Torrents
        self.assertEqual(mk["inline_keyboard"][-1][0]["callback_data"], "hb:tr")
        _t, mk = r._render_disk_guard_panel()
        self.assertEqual(mk["inline_keyboard"][-1][0]["callback_data"], "cf:c:aut")
        _t, mk = r._render_traffic_panel()
        self.assertEqual(mk["inline_keyboard"][-1][0]["callback_data"], "hb:sy")


if __name__ == "__main__":
    unittest.main()
