"""monitor/entware_ops: init.d servisleri, opkg ve S.M.A.R.T. islemleri.

Gercek komutlar yerine gecici klasorde sahte calistirilabilir betikler (opkg, smartctl, hdparm,
init.d) olusturulur; boylece ciktilarin ayristirilmasi gercek alt surec cagrilariyla sinanir.
"""

from __future__ import annotations

import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

import monitor.entware_ops as E
from tests.helpers import tmpdir

POSIX = os.name == "posix"


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@unittest.skipUnless(POSIX, "POSIX sh gerekir")
class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.d = tmpdir() / "init.d"
        self.d.mkdir()
        _script(self.d / "S89qbittorrent", "# . /opt/etc/init.d/rc.func\ncase \"$1\" in check) echo ' Checking qbittorrent-nox...  alive.';; start|restart) echo started;; stop) echo stopped;; esac\n")
        _script(self.d / "S10custom", "case \"$1\" in\n  status) echo 'custom is not running'; exit 3;;\n  start) echo 'boom' >&2; exit 1;;\nesac\n")
        _script(self.d / "S99qbot", "echo ok\n")
        (self.d / "README").write_text("not a service")
        (self.d / "rc.func").write_text("")

    def test_list_services(self) -> None:
        svcs = {s["name"]: s for s in E.list_entware_services(self.d)}
        self.assertEqual(sorted(svcs), ["S10custom", "S89qbittorrent", "S99qbot"])
        self.assertEqual(svcs["S89qbittorrent"]["status"], "running")
        self.assertIn("alive", svcs["S89qbittorrent"]["detail"])
        self.assertEqual(svcs["S10custom"]["status"], "stopped")
        self.assertEqual(svcs["S99qbot"]["is_self"], "true")
        self.assertEqual(E.list_entware_services(self.d / "yok"), [])

    def test_control_service(self) -> None:
        self.assertEqual(E.control_entware_service("S89qbittorrent", "restart", self.d), (True, "started"))
        ok, msg = E.control_entware_service("S10custom", "start", self.d)
        self.assertFalse(ok)
        self.assertEqual(msg, "boom")
        self.assertFalse(E.control_entware_service("S89qbittorrent", "rm", self.d)[0])
        self.assertFalse(E.control_entware_service("../etc/passwd", "start", self.d)[0])
        self.assertFalse(E.control_entware_service("S77missing", "start", self.d)[0])
        with mock.patch.object(E.subprocess, "Popen") as popen:
            ok, msg = E.control_entware_service("S99qbot", "restart", self.d)
        self.assertTrue(ok)
        self.assertIn("sleep 2", popen.call_args[0][0][2])

    def test_status_parsing(self) -> None:
        self.assertEqual(E._parse_service_running(1, "qbittorrent is running."), "running")
        self.assertEqual(E._parse_service_running(0, "inactive"), "stopped")
        self.assertEqual(E._parse_service_running(0, ""), "running")
        self.assertEqual(E._parse_service_running(2, "???"), "stopped")


@unittest.skipUnless(POSIX, "POSIX sh gerekir")
class OpkgTests(unittest.TestCase):
    def setUp(self) -> None:
        self.d = tmpdir()
        (self.d / "installed").write_text("python3 - 3.11.1-1\ncurl - 8.0-1\n")
        (self.d / "update_rc").write_text("0")
        self.opkg = _script(self.d / "opkg", f"""D={self.d}
case "$1" in
  update) cat "$D/update_rc" | grep -q 0 || {{ echo 'wget: download failed' >&2; exit 1; }}; echo 'Updated list';;
  list-upgradable) echo 'python3 - 3.11.1-1 - 3.11.2-1'; echo 'curl - 8.0-1 - 8.1-1'; echo 'garbage line';;
  list-installed) cat "$D/installed";;
  upgrade) printf 'python3 - 3.11.2-1\\ncurl - 8.0-1\\n' > "$D/installed"; echo 'Configuring python3.'; echo 'Collected errors:' >&2; exit 255;;
esac
""")
        self.p = mock.patch.object(E, "_find_binary", lambda cands, name: str(self.opkg) if name == "opkg" else None)
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()

    def test_check_and_upgrade(self) -> None:
        res = E.check_opkg_updates()
        self.assertTrue(res["ok"])
        self.assertEqual(res["packages"], [{"name": "python3", "old": "3.11.1-1", "new": "3.11.2-1"},
                                           {"name": "curl", "old": "8.0-1", "new": "8.1-1"}])
        up = E.run_opkg_upgrade()
        self.assertTrue(up["ok"])  # cikis kodu hatali ama paket yukseldi
        self.assertEqual(up["upgraded"], [{"name": "python3", "old": "3.11.1-1", "new": "3.11.2-1"}])
        self.assertEqual([p["name"] for p in up["remaining"]], ["curl"])
        self.assertIn("Collected errors", up["error"])

    def test_update_failure(self) -> None:
        (self.d / "update_rc").write_text("1")
        res = E.check_opkg_updates()
        self.assertTrue(res["supported"])
        self.assertFalse(res["ok"])
        self.assertIn("download failed", res["error"])
        self.assertFalse(E.run_opkg_upgrade()["ok"])

    def test_missing_opkg(self) -> None:
        with mock.patch.object(E, "_find_binary", lambda *a: None):
            self.assertFalse(E.check_opkg_updates()["supported"])
            self.assertEqual(E.run_opkg_upgrade()["error"], "opkg binary not found")


SMART_OUT = """=== START OF INFORMATION SECTION ===
Device Model:     WDC WD40EFRX-68N32N0
Serial Number:    WD-WCC7K1234567
SMART overall-health self-assessment test result: PASSED
Self-test execution status:      ( 249) Self-test routine in progress...
                                        90% of test remaining.
ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE
  5 Reallocated_Sector_Ct   0x0033   200   200   140    Pre-fail  Always       -       0
  9 Power_On_Hours          0x0032   093   093   000    Old_age   Always       -       5123
194 Temperature_Celsius     0x0022   118   105   000    Old_age   Always       -       34 (Min/Max 20/45)
197 Current_Pending_Sector  0x0032   200   200   000    Old_age   Always       -       0
199 UDMA_CRC_Error_Count    0x0032   200   200   000    Old_age   Always       -       2
# 1  Short offline       Completed without error       00%      5120         -
"""


@unittest.skipUnless(POSIX, "POSIX sh gerekir")
class SmartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.d = tmpdir()
        (self.d / "smart.txt").write_text(SMART_OUT)
        (self.d / "mode").write_text("ok")
        self.smart = _script(self.d / "smartctl", f"""D={self.d}
MODE=$(cat "$D/mode")
SAT=0; [ "$1" = "-d" ] && SAT=1
if [ "$MODE" = "bridge" ] && [ $SAT = 0 ]; then echo 'Unknown USB bridge [0x152d:0x0578]'; exit 1; fi
case "$*" in
  *"-t short"*) [ "$MODE" = busy ] && {{ echo "Can't start self-test without aborting current test"; exit 4; }}
                [ "$MODE" = fail ] && {{ echo 'Read Device Identity failed'; exit 2; }}
                echo 'Testing has begun.'; echo 'Please wait 2 minutes for test to complete.';;
  *"-s standby,now"*) echo 'Device placed in STANDBY mode';;
  *) cat "$D/smart.txt";;
esac
""")
        self.hd = _script(self.d / "hdparm", "exit 1\n")
        bins = {"smartctl": str(self.smart), "hdparm": str(self.hd)}
        self.p = mock.patch.object(E, "_find_binary", lambda cands, name: bins.get(name))
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()

    def test_short_test_start(self) -> None:
        res = E.start_smart_short_test("/dev/sda")
        self.assertTrue(res["ok"])
        self.assertFalse(res["used_sat"])
        self.assertEqual(res["est_minutes"], 2)
        (self.d / "mode").write_text("bridge")
        self.assertTrue(E.start_smart_short_test("/dev/sda")["used_sat"])
        (self.d / "mode").write_text("busy")
        self.assertTrue(E.start_smart_short_test("/dev/sda")["already_running"])
        (self.d / "mode").write_text("fail")
        res = E.start_smart_short_test("/dev/sda")
        self.assertFalse(res["ok"])
        self.assertIn("Identity", res["error"])
        self.assertFalse(E.start_smart_short_test("/dev/sda; reboot")["ok"])

    def test_snapshot_parsing(self) -> None:
        s = E.get_smart_test_snapshot("/dev/sda")
        self.assertTrue(s["ok"])
        self.assertEqual(s["model"], "WDC WD40EFRX-68N32N0")
        self.assertEqual(s["serial"], "WD-WCC7K1234567")
        self.assertEqual(s["health"], "PASSED")
        self.assertTrue(s["in_progress"])
        self.assertEqual(s["remaining_pct"], 90)
        self.assertEqual(s["test_status"], "Completed without error")
        self.assertEqual(s["test_lifetime_hours"], "5120")
        self.assertEqual((s["temp_c"], s["power_on_hours"], s["reallocated"], s["crc_errors"]), (34, 5123, 0, 2))

    def test_snapshot_scsi_fallbacks(self) -> None:
        (self.d / "smart.txt").write_text("Product: Ultra\nSMART Health Status: OK\nCurrent Drive Temperature:     41 C\n"
                                         "Self-test execution status:      (   0) The previous self-test routine completed\n")
        s = E.get_smart_test_snapshot("/dev/sdb", use_sat=True)
        self.assertEqual((s["model"], s["health"], s["temp_c"], s["used_sat"]), ("Ultra", "PASSED", 41, True))
        self.assertIn("previous self-test", s["test_status"])

    def test_standby(self) -> None:
        self.assertEqual(E.standby_disk("/dev/sda"), (True, "Disk spun down to standby.", "smartctl"))
        _script(self.hd, "exit 0\n")
        self.assertEqual(E.standby_disk("/dev/sda")[2], "hdparm")
        self.assertFalse(E.standby_disk("sda")[0])
        with mock.patch.object(E, "_find_binary", lambda *a: None):
            ok, msg, _ = E.standby_disk("/dev/sda")
        self.assertFalse(ok)
        self.assertIn("smartctl", msg)

    def test_find_binary(self) -> None:
        self.p.stop()
        try:
            self.assertEqual(E._find_binary((str(self.smart),), "nope-xyz"), str(self.smart))
            self.assertEqual(E._find_binary(("/yok/x",), Path(sys.executable).name), E.shutil.which(Path(sys.executable).name))
        finally:
            self.p.start()


if __name__ == "__main__":
    unittest.main()
