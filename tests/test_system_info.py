"""monitor/system_info: /proc and /sys parsing, disk discovery and S.M.A.R.T. JSON reading.

The /proc, /sys and /dev paths the module reads are redirected to a temporary "fake root" folder, so a
Keenetic-like device (USB disk, zRAM, thermal sensor, qBittorrent process) is fully simulated.
"""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import monitor.disk_info as DI
import monitor.system_info as SI
from tests.helpers import tmpdir

GB = 1024 ** 3
RealPath = Path


def _w(root: Path, rel: str, text: str) -> Path:
    p = root / rel.lstrip("/")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


class FakeRoot:
    """Factory replacing Path that redirects /proc, /sys and /dev to the fake root."""

    PREFIXES = ("/proc", "/sys", "/dev")

    def __init__(self, root: Path) -> None:
        self.root = root

    def __call__(self, *parts):
        p = RealPath(*parts)
        s = str(p)
        if any(s == pre or s.startswith(pre + "/") for pre in self.PREFIXES):
            return RealPath(str(self.root) + s)
        return p


def _build_root() -> tuple:
    root = tmpdir()
    data = tmpdir()  # real directories: they stand in for mounted disks
    usb = data / "usbdisk"
    usb.mkdir()
    opt = data / "opt"
    opt.mkdir()
    _w(root, "/proc/meminfo", "MemTotal:       524288 kB\nMemFree:         65536 kB\nMemAvailable:   131072 kB\n"
                              "Buffers:          1024 kB\nCached:          32768 kB\nSwapTotal:      262144 kB\nSwapFree:       196608 kB\nbad line\n")
    _w(root, "/proc/swaps", "Filename\tType\tSize\tUsed\tPriority\n/dev/zram0 partition 262144 65536 100\n/dev/bad x y z w\nshort\n")
    _w(root, "/proc/uptime", "93784.12 1000.0\n")
    _w(root, "/proc/loadavg", "0.52 0.48 0.40 1/123 4567\n")
    _w(root, "/proc/mounts", "\n".join([
        f"/dev/sda1 {usb} ext4 rw,noatime 0 0",
        f"/dev/sda2 {opt} ext4 rw 0 0",
        "ubi0:storage /storage ubifs rw 0 0",
        "/dev/root /rom squashfs ro 0 0",
        "proc /proc proc rw 0 0",
        "short",
    ]) + "\n")
    # qBittorrent process
    _w(root, "/proc/321/comm", "qbittorrent-nox\n")
    _w(root, "/proc/321/status", "Name:\tqbittorrent-nox\nVmRSS:\t   81920 kB\n")
    _w(root, "/proc/322/comm", "sh\n")
    _w(root, "/proc/322/cmdline", "sh\x00-c\x00sleep")
    _w(root, "/proc/self_not_digit/comm", "x")
    # thermal sensors
    _w(root, "/sys/class/thermal/thermal_zone0/temp", "47500\n")
    _w(root, "/sys/class/thermal/thermal_zone0/type", "cpu-thermal\n")
    _w(root, "/sys/class/thermal/thermal_zone1/temp", "garbage\n")
    _w(root, "/sys/class/thermal/cooling_device0/temp", "1\n")
    # USB disk: /sys/block/sda -> device -> ... -> USB device (idVendor)
    usbdev = root / "sys/devices/usb1/1-1"
    _w(root, "/sys/devices/usb1/1-1/idVendor", "152d\n")
    _w(root, "/sys/devices/usb1/1-1/idProduct", "0578\n")
    _w(root, "/sys/devices/usb1/1-1/manufacturer", "JMicron\n")
    _w(root, "/sys/devices/usb1/1-1/product", "USB to SATA\n")
    _w(root, "/sys/devices/usb1/1-1/serial", "JM0001\n")
    _w(root, "/sys/devices/usb1/1-1/speed", "5000\n")
    scsi = usbdev / "1-1:1.0" / "host0" / "target0" / "0:0:0:0"
    _w(root, str(scsi.relative_to(root)) + "/model", "WD40EFRX\n")
    _w(root, str(scsi.relative_to(root)) + "/rev", "0A82\n")
    blk = root / "sys/block/sda"
    _w(root, "/sys/block/sda/size", str(4 * GB // 512) + "\n")
    _w(root, "/sys/block/sda/removable", "0\n")
    _w(root, "/sys/block/sda/queue/rotational", "1\n")
    os.symlink(scsi, blk / "device")
    # USB stick (no SMART)
    _w(root, "/sys/block/sdb/size", str(16 * GB // 512) + "\n")
    _w(root, "/sys/block/sdb/removable", "1\n")
    (root / "sys/block/loop0").mkdir(parents=True)
    for dev in ("sda", "sda1", "sda2", "sdb"):
        _w(root, f"/dev/{dev}", "")
    return root, data, usb, opt


SMART_JSON = {
    "model_name": "WDC WD40EFRX-68N32N0", "serial_number": "WD-123", "firmware_version": "82.00A82",
    "user_capacity": {"bytes": 4000787030016}, "rotation_rate": 5400, "smart_status": {"passed": True},
    "power_on_time": {"hours": 5123}, "power_cycle_count": 77,
    "ata_smart_attributes": {"table": [
        {"id": 5, "raw": {"value": 0}}, {"id": 194, "raw": {"value": 34, "string": "34 (Min/Max 20/45)"}},
        {"id": 197, "raw": {"string": "1"}}, {"id": 198, "raw": {"value": 0}}, {"id": 199, "raw": {"value": 2}},
    ]},
}


class SystemInfoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root, self.data, self.usb, self.opt = _build_root()
        self.calls = []

        def fake_run(cmd, **kw):
            self.calls.append(cmd)
            name = os.path.basename(cmd[0])
            if name == "blkid":
                return subprocess.CompletedProcess(cmd, 0, "MyDisk\n" if cmd[-1] == "/dev/sda1" else "", "")
            if name == "smartctl":
                dev = cmd[-1]
                sat = "-d" in cmd
                if dev == "/dev/sda" and not sat:
                    return subprocess.CompletedProcess(cmd, 1, json.dumps({"smartctl": {"messages": [{"string": "Unknown USB bridge"}]}}), "")
                if dev == "/dev/sda":
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(SMART_JSON), "")
                return subprocess.CompletedProcess(cmd, 2, "", "")
            raise AssertionError(cmd)

        bins = {"blkid": "/opt/sbin/blkid", "smartctl": "/opt/sbin/smartctl"}
        self.patches = [
            mock.patch.object(SI, "Path", FakeRoot(self.root)),
            mock.patch.object(DI, "Path", FakeRoot(self.root)),
            mock.patch.object(SI.subprocess, "run", fake_run),
            mock.patch.object(SI.shutil, "which", bins.get),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()

    def test_proc_readers(self) -> None:
        mem = SI._read_meminfo()
        self.assertEqual(mem["MemTotal"], 524288 * 1024)
        swaps = SI._read_swaps()
        self.assertEqual(len(swaps), 1)
        self.assertAlmostEqual(swaps[0]["used_pct"], 25.0)
        self.assertEqual(SI._read_uptime_and_load(), {"uptime_sec": 93784, "load": "0.52 / 0.48 / 0.40"})
        self.assertEqual(SI._read_thermal_zones(), [{"name": "cpu-thermal", "temp_c": 47.5}])
        self.assertEqual(SI._read_process_rss("qbittorrent"), 81920 * 1024)
        self.assertEqual(SI._read_process_rss("sleep"), 0)  # matches, but has no VmRSS
        self.assertEqual(SI._read_process_rss("not-running"), 0)

    def test_sysfs_block_info(self) -> None:
        info = DI._read_sysfs_block_info("/dev/sda")
        self.assertEqual(info["media_type"], "HDD")
        self.assertEqual((info["vendor"], info["model"], info["serial"]), ("JMicron", "WD40EFRX", "JM0001"))
        self.assertEqual(info["usb_speed"], "USB 3.0 (5 Gbps)")
        self.assertEqual(info["physical_bytes"], 4 * GB)
        self.assertEqual(DI._read_sysfs_block_info("/dev/sdb")["media_type"], "USB_FLASH")
        self.assertEqual(DI._read_sysfs_block_info("/dev/nvme0n1")["physical_bytes"], 0)

    def test_full_snapshot(self) -> None:
        snap = SI.collect_system_snapshot(disk_paths=[str(self.usb)], smart_devices=["auto", "/dev/sdb", "/dev/missing"],
                                          preferred_save_path=str(self.usb / "downloads"))
        self.assertEqual(snap["mem_total"], 512 * 1024 * 1024)
        self.assertEqual(snap["mem_used"], (524288 - 131072) * 1024)
        self.assertEqual(snap["swap_used"], 64 * 1024 * 1024)
        self.assertEqual(snap["qbt_rss"], 81920 * 1024)
        self.assertTrue(snap["disks"])
        disk = snap["disks"][0]
        self.assertTrue(disk["exists"])
        self.assertIn(disk["device"], ("/dev/sda1", "/dev/sda2"))
        smart = {s["device"]: s for s in snap["smart"]}
        self.assertEqual(sorted(smart), ["/dev/sda", "/dev/sdb"])
        sda = smart["/dev/sda"]
        self.assertTrue(sda["smart_supported"])
        self.assertTrue(sda["passed"])
        self.assertEqual((sda["temp_c"], sda["power_on_hours"], sda["power_cycles"], sda["pending"], sda["crc_errors"]), (34, 5123, 77, 1, 2))
        self.assertEqual((sda["rpm"], sda["media_type"], sda["serial"]), (5400, "HDD", "WD-123"))
        self.assertEqual(smart["/dev/sdb"]["media_type"], "USB_FLASH")
        self.assertFalse(smart["/dev/sdb"]["smart_supported"])
        self.assertTrue(any("-d" in c for c in self.calls if "smartctl" in c[0]))

    def test_standby_disk_is_reported(self) -> None:
        def standby_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 2, json.dumps({"power_mode": "STANDBY"}), "")
        with mock.patch.object(SI.subprocess, "run", standby_run):
            rec = DI.collect_block_devices_info(["/dev/sda"], skip_standby=True)[0]
        self.assertEqual(rec["power_state"], "standby")
        self.assertIsNone(rec["temp_c"])

    def test_mount_helpers(self) -> None:
        self.assertEqual(SI._parent_block_device("/dev/sda1"), "/dev/sda")
        self.assertEqual(SI._parent_block_device("/dev/mmcblk0p2"), "/dev/mmcblk0")
        self.assertEqual(SI._parent_block_device("/dev/nvme0n1"), "/dev/nvme0n1")
        self.assertIsNone(SI._parent_block_device("ubi0:storage"))
        self.assertTrue(SI._compact_mount_path("/tmp/mnt/bfee1e76-1234-5678-9abc/dl").startswith("/tmp/mnt/bfee1e76…"))
        self.assertEqual(SI._compact_mount_path("/opt"), "/opt")
        self.assertEqual(SI._mount_priority("/opt"), 1)
        self.assertEqual(SI._mount_priority("/storage"), 2)
        self.assertEqual(SI._mount_priority("/tmp/mnt/x"), 3)
        self.assertEqual(SI._mount_priority("/"), 4)
        self.assertEqual(SI._mount_priority("/media"), 5)
        self.assertEqual(SI._classify_mount("/opt", "ext4", "/dev/sda2")["label"], "Entware")
        self.assertEqual(SI._classify_mount("/storage", "ubifs", "ubi0")["label_key"], "sysinfo_label_internal")
        self.assertEqual(SI._classify_mount("/x", "ext4", "/dev/sda1")["label"], "MyDisk")
        self.assertEqual(SI._classify_mount("/", "ext4", "/dev/root")["label_key"], "sysinfo_label_root")
        self.assertEqual(SI._classify_mount("/tmp/mnt/u", "ext4", "/dev/sdc1")["label_key"], "sysinfo_label_external")
        self.assertEqual(DI._format_usb_speed("480"), "USB 2.0 (480 Mbps)")
        self.assertEqual(DI._format_usb_speed("7"), "USB (7 Mbps)")
        self.assertEqual(DI._format_usb_speed(""), "")

    def test_without_proc_mounts(self) -> None:
        (self.root / "proc/mounts").unlink()
        res = SI.discover_storage_mounts(explicit_paths=[str(self.usb), "/yok/boyle/bir/yol"])
        self.assertTrue(res[0]["exists"])
        self.assertFalse(res[1]["exists"])


class SmartJsonHelperTests(unittest.TestCase):
    def test_attribute_and_temperature_extraction(self) -> None:
        attrs = {int(a["id"]): a for a in SMART_JSON["ata_smart_attributes"]["table"]}
        self.assertEqual(DI._extract_attr_raw(attrs, 197), 1)
        self.assertIsNone(DI._extract_attr_raw(attrs, 9))
        self.assertEqual(DI._extract_temperature({}, attrs), 34)
        self.assertEqual(DI._extract_temperature({"temperature": {"current": 40}}, {}), 40)
        self.assertEqual(DI._extract_temperature({}, {190: {"raw": {"value": 0x2A2B}}}), 0x2B)
        self.assertIsNone(DI._extract_temperature({}, {}))
        self.assertTrue(DI._is_standby_response({"smartctl": {"messages": [{"string": "Device is in SLEEP mode"}]}}))
        self.assertFalse(DI._is_standby_response({"power_mode": "ACTIVE"}))


if __name__ == "__main__":
    unittest.main()
