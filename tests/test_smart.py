"""Disks and S.M.A.R.T.: detection, panels, self-tests, records and automatic tests."""

from __future__ import annotations

import json
import subprocess
import unittest
from datetime import datetime
from unittest import mock

import monitor.disk_info as di
import monitor.system_info as si
from handlers.features import FEATURE_ROUTES
from handlers.features.filemanager import _clean_storage_name, _colored_disk_bar
from tests.helpers import _cbs, bare_router, full_router


class DiskPanelTests(unittest.TestCase):
    """Bug/enh G & H: a disk panel with a colored capacity bar and the extra S.M.A.R.T. tests."""

    def _snap(self):
        return {"os_name": "Linux", "uptime_sec": 1, "load": "0", "mem_total": 0, "swap_total": 0,
                "bot_rss": 0, "qbt_rss": 0, "thermals": [],
                "disks": [{"device": "/dev/sdb1", "exists": True, "used_pct": 82.0, "free_pct": 18.0,
                           "used": 820, "free": 180, "total": 1000}],
                "smart": [{"device": "/dev/sdb", "smart_supported": True, "passed": True,
                           "model": "WD Red", "media_type": "HDD"}]}

    def _router(self):
        from unittest import mock

        from tests.helpers import bare_router
        r = bare_router()
        r._disk_paths = []
        r._smart_devices = []
        r._default_save_path = "/tmp"
        r._smart_devs_cache = {}
        return r, mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value=self._snap())

    def test_panel_has_capacity_bar_and_all_tests(self) -> None:
        r, patch = self._router()
        r._smart_devs_cache = {5: ["/dev/sdb"]}   # v2.43.1: panel resolves the disk by cached device path
        with patch:
            text, mk = r.render_disk_panel(5, 0)
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("sm:st:0", cbs)   # short
        self.assertIn("sm:lt:0", cbs)   # long
        self.assertIn("sm:ct:0", cbs)   # conveyance
        self.assertIn("sm:sp:0", cbs)   # standby
        self.assertIn("sy:sto", cbs)    # back (disks live under the Storage tab now)
        self.assertIn("🟧", text)       # 82% -> orange bar step (enh H)
        self.assertIn("WD Red", text)

    def test_colored_bar_four_steps(self) -> None:
        from handlers.router_parts.system import _storage_usage_bar
        self.assertIn("🟩", _storage_usage_bar(30))
        self.assertIn("🟨", _storage_usage_bar(70))
        self.assertIn("🟧", _storage_usage_bar(85))
        self.assertIn("🟥", _storage_usage_bar(95))

    def test_test_kind_mapping(self) -> None:
        from handlers.routing import CallbackCtx
        from tests.helpers import bare_router
        r = bare_router()
        r._smart_devs_cache = {5: ["/dev/sdb"]}
        calls = []
        r._run_bg = lambda fn, *a: calls.append(a)
        r._ack = lambda *a, **k: None
        for sub, kind in (("st", "short"), ("lt", "long"), ("ct", "conveyance")):
            calls.clear()
            ctx = CallbackCtx(cb={}, cb_id="c", chat_id=5, msg_id=1, user_id=1, parts=["sm", sub, "0"], role="admin")
            r._cb_sm(ctx)
            self.assertEqual(calls[0], (5, "/dev/sdb", kind))


class SmartReportLocalizationTests(unittest.TestCase):
    """Bug C: the S.M.A.R.T. report values are translated, not raw English from smartctl."""

    def _router(self, lang="tr"):
        from tests.helpers import bare_router
        return bare_router(lang=lang)

    def test_health_type_status_are_localized(self) -> None:
        r = self._router("tr")
        self.assertIn("GEÇTİ", r._smart_health_label("PASSED"))
        self.assertIn("KALDI", r._smart_health_label("FAILED"))
        self.assertEqual(r._smart_test_type_label("Short offline"), "Kısa test")
        self.assertEqual(r._smart_test_type_label("Extended offline"), "Uzun (kapsamlı) test")
        self.assertEqual(r._smart_test_type_label("Conveyance offline"), "Taşıma testi")
        self.assertEqual(r._smart_status_label("Completed without error"), "Hatasız tamamlandı")
        self.assertEqual(r._smart_status_label("Self-test routine in progress"), "Sürüyor")
        self.assertEqual(r._smart_status_label("Interrupted (host reset)"), "Kesildi")

    def test_unknown_values_fall_back_to_raw(self) -> None:
        r = self._router("tr")
        self.assertEqual(r._smart_test_type_label("Weird vendor test"), "Weird vendor test")


class StorageHelperTests(unittest.TestCase):
    def test_clean_name_extracts_label(self) -> None:
        self.assertEqual(_clean_storage_name({"label": '/dev/sdb1: LABEL="Keeneticloud"'}), "Keeneticloud")
        self.assertEqual(_clean_storage_name({"vol_label": "Keeneticloud", "label": ""}), "Keeneticloud")
        self.assertEqual(_clean_storage_name({"label": "", "path": "/opt"}), "opt")

    def test_colored_bar_thresholds(self) -> None:
        self.assertTrue(_colored_disk_bar(30).startswith("🟩"))
        self.assertTrue(_colored_disk_bar(80).startswith("🟨"))
        self.assertTrue(_colored_disk_bar(95).startswith("🟥"))


class StorageViewTests(unittest.TestCase):
    def test_numbered_names_and_capacity(self) -> None:
        r = full_router()
        fake = [{"label": "Entware", "path": "/opt", "used_pct": 40.0, "total": 100, "used": 40, "free": 60},
                {"vol_label": "Keeneticloud", "label": "", "path": "/mnt/x", "used_pct": 10.0, "total": 200, "used": 20, "free": 180}]
        with mock.patch.object(r, "_fm_storages", return_value=fake), mock.patch.object(r, "_fm_trash_items", return_value=[]):
            text, mk = r._fm_storages_view(100)
        self.assertIn("1.", text)
        self.assertIn("2.", text)
        self.assertIn("Keeneticloud", text)
        self.assertNotIn("💾 <b>Entware", text)
        labels = [b["text"] for row in mk["inline_keyboard"] for b in row if b.get("callback_data", "").startswith("fm:st:")]
        self.assertTrue(labels[0].startswith("1."))


class SmartHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()

    def test_add_list_get_and_trim(self) -> None:
        self.r._settings.save({("smart", "history_keep"): 3})
        for i in range(5):
            self.r._smart_history_add({"when": f"t{i}", "device": "/dev/sdb", "health": "PASSED", "report": f"R{i}"})
        hist = self.r._smart_history()
        self.assertEqual(len(hist), 3)
        self.assertEqual(hist[0]["when"], "t4")
        _t, mk = self.r._render_smart_history()
        self.assertIn("sm:hg:0", _cbs(mk))

    def test_report_stored_and_shown(self) -> None:
        self.r._smart_history_add({"when": "t", "device": "/dev/sdb", "health": "FAILED", "report": "FULL REPORT"})
        with mock.patch.object(self.r, "_update_msg") as upd, mock.patch.object(self.r, "_ack"):
            ctx = mock.Mock(cb_id="c", chat_id=1, msg_id=2, user_id=1, parts=["sm", "hg", "0"])
            self.r._cb_sm(ctx)
        self.assertIn("FULL REPORT", upd.call_args.args[2])


class SmartAutoTickTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()

    def _arm(self, **kw):
        base = {"auto_enabled": True, "auto_frequency": "daily", "auto_hour": 4, "auto_last_run": ""}
        base.update(kw)
        self.r._settings.save({("smart", k): v for k, v in base.items()})

    def test_daily_fires_at_hour(self) -> None:
        self._arm()
        with mock.patch.object(self.r, "_first_smart_device", return_value="/dev/sdb"), \
             mock.patch.object(self.r, "_run_bg") as rb:
            self.r._smart_auto_tick(datetime(2026, 12, 22, 4, 0))
        self.assertTrue(rb.called)

    def test_wrong_hour_no_fire(self) -> None:
        self._arm()
        with mock.patch.object(self.r, "_first_smart_device", return_value="/dev/sdb"), \
             mock.patch.object(self.r, "_run_bg") as rb:
            self.r._smart_auto_tick(datetime(2026, 12, 22, 5, 0))
        self.assertFalse(rb.called)

    def test_weekly_only_monday(self) -> None:
        self._arm(auto_frequency="weekly")
        with mock.patch.object(self.r, "_first_smart_device", return_value="/dev/sdb"), \
             mock.patch.object(self.r, "_run_bg") as rb:
            self.r._smart_auto_tick(datetime(2026, 12, 22, 4, 0))   # Tuesday
            self.assertFalse(rb.called)
            self.r._smart_auto_tick(datetime(2026, 12, 21, 4, 0))   # Monday
            self.assertTrue(rb.called)

    def test_disabled_no_fire(self) -> None:
        self._arm(auto_enabled=False)
        with mock.patch.object(self.r, "_run_bg") as rb:
            self.r._smart_auto_tick(datetime(2026, 12, 22, 4, 0))
        self.assertFalse(rb.called)

    def test_last_run_guard(self) -> None:
        self._arm(auto_last_run="2026-12-22")
        with mock.patch.object(self.r, "_first_smart_device", return_value="/dev/sdb"), \
             mock.patch.object(self.r, "_run_bg") as rb:
            self.r._smart_auto_tick(datetime(2026, 12, 22, 4, 0))
        self.assertFalse(rb.called, "already ran today")


class SmartReportTitleTests(unittest.TestCase):
    def test_title_not_short(self) -> None:
        for path in ("locales/en.json", "locales/tr.json"):
            with open(path, encoding="utf-8") as fh:
                v = json.load(fh)["smart_test_report"]
            self.assertNotIn("Short", v)
            self.assertNotIn("Kısa", v)


class SystemReworkTests(unittest.TestCase):
    def test_sm_route_allows_two_part_callbacks(self) -> None:
        # The bug: sm route required 3 parts, so sm:hl / sm:au (2 parts) were dropped (H6).
        self.assertEqual(FEATURE_ROUTES["sm"][0], 2)

    def test_smart_history_and_auto_render(self) -> None:
        r = full_router()
        r._update_msg = lambda *a, **k: None
        for parts in (["sm", "hl"], ["sm", "au"], ["sm", "ad", "-"]):
            ctx = type("C", (), {"cb_id": "1", "chat_id": 7, "msg_id": 2, "user_id": 7, "parts": parts})()
            r._cb_sm(ctx)
        self.assertEqual(r._cfg_section("smart").get("auto_device"), "")

    def test_sysinfo_three_tabs(self) -> None:
        r = full_router()
        r._update_msg = lambda *a, **k: None
        for tab in ("sum", "sto", "dsk"):
            txt, mk = r._render_sysinfo(tab, 7)
            cbs = _cbs(mk)
            self.assertIn("hb:sy", cbs)
        # v2.43.1: Records + auto live on the S.M.A.R.T. tab only; disk buttons on the Storage tab.
        _t, mk_dsk = r._render_sysinfo("dsk", 7)
        self.assertIn("sm:hl", _cbs(mk_dsk))
        self.assertIn("sm:au", _cbs(mk_dsk))
        _t, mk_sum = r._render_sysinfo("sum", 7)
        self.assertNotIn("sm:hl", _cbs(mk_sum))
        # storage tab shows the storage-units heading
        txt, _mk = r._render_sysinfo("sto", 7)
        self.assertIn("💾", txt)


class DiskPanelIndexTests(unittest.TestCase):
    def _snap(self, order):
        return {"smart": [{"device": d, "smart_supported": sup, "passed": True, "physical_bytes": b}
                          for d, sup, b in order], "disks": []}

    def test_panel_opens_cached_device_not_resorted(self) -> None:
        r = bare_router()
        r._disk_paths = []
        r._smart_devices = []
        r._default_save_path = "/tmp"
        # Cache set from the list (sda idx0, sdb idx1); a fresh snapshot returns them in the OPPOSITE order.
        r._smart_devs_cache = {5: ["/dev/sda", "/dev/sdb"]}
        snap = self._snap([("/dev/sdb", True, 300), ("/dev/sda", False, 14)])
        with mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value=snap):
            text0, m0 = r.render_disk_panel(5, 0)   # idx 0 -> cached /dev/sda (unsupported)
            text1, _m1 = r.render_disk_panel(5, 1)   # idx 1 -> cached /dev/sdb (supported)
        self.assertIn("sda", text0)
        self.assertIn("sdb", text1)
        self.assertNotIn("sm:st:0", _cbs(m0))   # unsupported disk panel has no test buttons


HDD = {"smart_support": {"available": True}, "smart_status": {"passed": True}, "ata_version": {"string": "ATA8"},
       "ata_smart_attributes": {"table": [{"id": 194, "raw": {"value": 30}}]},
       "ata_smart_data": {"capabilities": {"self_tests_supported": True, "conveyance_self_test_supported": False}}}


class SmartDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        di._SMART_VERDICTS.clear()
        self.addCleanup(di._SMART_VERDICTS.clear)

    def read(self, run, skip_standby: bool) -> dict:
        info = {"vendor": "SanDisk", "model": "Ultra", "serial": "1", "firmware": "", "usb_speed": "USB 2.0",
                "removable": True, "media_type": "USB_FLASH", "physical_bytes": 15 * 1024**3}
        with mock.patch.object(di.subprocess, "run", run), mock.patch.object(di.shutil, "which", lambda n: "/x/smartctl"), \
                mock.patch.object(di, "_read_sysfs_block_info", lambda d: dict(info)), \
                mock.patch.object(di.Path, "exists", lambda p: True):
            return di.collect_block_devices_info(["/dev/sda"], skip_standby=skip_standby)[0]

    @staticmethod
    def stick(cmd, **kw):
        """A USB stick: no S.M.A.R.T., yet it claims to be asleep when asked for its power mode."""
        data = {"power_mode": "STANDBY"} if "-n" in cmd and "sat" in cmd else {}
        return subprocess.CompletedProcess(cmd, 2, json.dumps(data), "")

    def test_usb_stick_claiming_standby_is_not_smart_capable(self) -> None:
        for order in ((True, False, True), (False, True)):   # panel first, or list first
            di._SMART_VERDICTS.clear()
            for skip in order:
                rec = self.read(self.stick, skip)
                self.assertFalse(rec["smart_supported"] or rec["self_test"] or rec["spindown"])

    def test_unreadable_mount_is_skipped(self) -> None:
        """A failing disk (I/O error) or a forbidden mount must not take the whole storage screen down."""
        for exc in (PermissionError(13, "denied"), OSError(5, "Input/output error")):
            with mock.patch("os.stat", side_effect=exc), mock.patch("pathlib.Path.exists", side_effect=exc):
                self.assertIsNone(si._stat_path_usage("/tmp/mnt/bad"))

    def test_sleeping_hdd_keeps_its_abilities(self) -> None:
        self.read(lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(HDD), ""), False)
        asleep = self.read(lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, json.dumps({"power_mode": "STANDBY"}), ""), True)
        self.assertEqual((asleep["smart_supported"], asleep["self_test"], asleep["conveyance_test"], asleep["spindown"]),
                         (True, True, False, True))
        self.assertEqual(asleep["power_state"], "standby")

    def test_sleeping_hdd_never_seen_awake_is_identified_without_a_wake_up(self) -> None:
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            data = {"power_mode": "STANDBY"} if "-n" in cmd else {"smart_support": {"available": True}}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
        self.assertTrue(self.read(run, True)["smart_supported"])
        self.assertNotIn("-A", calls[-1])   # identify only


class SmartUiTests(unittest.TestCase):
    DISKS = [{"device": "/dev/sdb", "model": "HDD", "smart_supported": True, "passed": True, "physical_bytes": 300,
              "self_test": True, "conveyance_test": False, "spindown": True},
             {"device": "/dev/sda", "model": "Ultra", "smart_supported": False, "physical_bytes": 14,
              "self_test": False, "conveyance_test": False, "spindown": False}]

    def test_list_starts_with_the_legend_then_unsupported_disks(self) -> None:
        lines = bare_router()._sysinfo_disk_select_lines({"smart": list(self.DISKS)})
        body = "\n".join(lines)
        legend = next(i for i, ln in enumerate(lines) if ln.startswith("⚠️ · S.M.A.R.T.:"))
        self.assertLess(legend, next(i for i, ln in enumerate(lines) if "sda" in ln))
        self.assertLess(body.index("sda"), body.index("sdb"))
        self.assertEqual(body.count("S.M.A.R.T.:"), 1)

    def test_panel_shows_only_supported_actions(self) -> None:
        r = bare_router()
        r._disk_paths, r._smart_devices, r._default_save_path = [], [], "/tmp"
        r._smart_devs_cache = {5: ["/dev/sda", "/dev/sdb"]}
        with mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value={"smart": self.DISKS, "disks": []}):
            stick, hdd = (_cbs(r.render_disk_panel(5, i)[1]) for i in (0, 1))
        self.assertFalse([c for c in stick if c.split(":")[1] in ("st", "lt", "ct", "sp")])
        self.assertEqual([c for c in hdd if c.split(":")[1] in ("st", "lt", "ct", "sp")], ["sm:st:1", "sm:lt:1", "sm:sp:1"])

    def test_old_button_on_unsupported_disk_is_refused(self) -> None:
        r = full_router()
        with mock.patch("monitor.disk_info.collect_block_devices_info", return_value=[self.DISKS[1]]), \
                mock.patch("handlers.features.smart.start_smart_short_test") as start, \
                mock.patch("handlers.features.smart.standby_disk") as sleep:
            r._run_smart_short_test_bg(7, "/dev/sda", "short")
            r._run_disk_standby_bg("cb", 7, "/dev/sda")
        start.assert_not_called()
        sleep.assert_not_called()


class DiskPartsTests(unittest.TestCase):
    AWAKE = {"smart_status": {"passed": True}, "ata_version": {"string": "ACS-3"}, "model_name": " WD40 ",
             "rotation_rate": 5400, "power_on_time": {"hours": 12},
             "ata_smart_attributes": {"table": [{"id": 12, "raw": {"value": 7}}, {"id": 197, "raw": {"value": 3}}]}}

    def test_the_usb_bridge_is_asked_only_when_the_disk_says_nothing(self) -> None:
        for first, calls in ((self.AWAKE, [False]), ({"power_mode": "STANDBY"}, [False]), ({}, [False, True])):
            asked: list[bool] = []

            def run(*a, sat_mode, first=first, asked=asked, **kw):
                asked.append(sat_mode)
                return first
            with mock.patch.object(di, "_run_smartctl_json", run):
                di._read_smart("/x/smartctl", "/dev/sda", True)
            self.assertEqual(asked, calls)

    def test_values_are_copied_into_the_record(self) -> None:
        sys_info = {"vendor": "V", "model": "bridge", "serial": "S", "firmware": "", "usb_speed": "", "removable": False,
                    "media_type": "", "physical_bytes": 10}
        rec = di._blank_record("/dev/sda", sys_info)
        self.assertIsNone(rec["passed"])
        di._apply_smart(rec, di._SmartReading(self.AWAKE))
        self.assertEqual((rec["model"], rec["serial"], rec["media_type"], rec["passed"]), ("WD40", "S", "HDD", True))
        self.assertEqual((rec["power_on_hours"], rec["power_cycles"], rec["pending"], rec["reallocated"]), (12, 7, 3, None))


if __name__ == "__main__":
    unittest.main()
