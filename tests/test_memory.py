"""Memory: what is found on the device decides the advice (monitor/memory.py), and one shared TLS context."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import net
from monitor import memory

ZRAM = "Filename Type Size Used Priority\n/dev/zram0 partition 262140 95308 0\n/dev/sda1 partition 2096124 0 -1\n"
DISK = "Filename Type Size Used Priority\n/opt/swap\\040file file 524284 1024 -2\n"


class MemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name)
        (self.proc / "sys/vm").mkdir(parents=True)
        (self.proc / "sys/vm/swappiness").write_text("60\n")
        patch = mock.patch.object(memory, "PROC", self.proc)
        patch.start()
        self.addCleanup(patch.stop)
        self.info(250192, 43424)

    def info(self, total: int, left: int) -> None:
        (self.proc / "meminfo").write_text(f"MemTotal: {total} kB\nMemAvailable: {left} kB\n")

    def test_every_kind_of_device(self) -> None:
        for swaps, total, tier, advice in ((ZRAM, 250192, "zram", 100), (DISK, 250192, "disk", 30), ("Filename\n", 250192, "none", None),
                                           (None, 250192, "none", None), (ZRAM, 4_000_000, "roomy", None)):
            with self.subTest(tier=tier):
                (self.proc / "swaps").unlink(missing_ok=True)
                if swaps is not None:
                    (self.proc / "swaps").write_text(swaps)
                self.info(total, 43424)
                got = memory.report()
                self.assertEqual((got["tier"], got["advice"], got["swappiness"]), (tier, advice, 60))
        (self.proc / "swaps").write_text(DISK)
        self.assertEqual(memory.swaps(), [{"n": "/opt/swap file", "kind": "disk", "total": 524284 * 1024, "used": 1024 * 1024}])

    def test_tight_and_unknown(self) -> None:
        self.assertTrue(memory.tight())
        self.info(250192, 120_000)
        self.assertFalse(memory.tight())
        (self.proc / "meminfo").unlink()
        self.assertFalse(memory.tight())   # not known (not Linux): no caution
        self.assertEqual(memory.tier(), "roomy")

    def test_swappiness(self) -> None:
        self.assertTrue(memory.set_swappiness(100))
        self.assertEqual(memory.swappiness(), 100)
        (self.proc / "sys/vm/swappiness").unlink()
        (self.proc / "sys/vm").rmdir()
        self.assertFalse(memory.set_swappiness(30))
        self.assertIsNone(memory.report()["advice"])

    def test_programs_are_added_up_by_name(self) -> None:
        for pid, name, ram, swap in ((1, "nginx", 4280, 5844), (2, "nginx", 648, 7672), (3, "python3", 12000, 17216)):
            (self.proc / str(pid)).mkdir()
            (self.proc / str(pid) / "status").write_text(f"Name:\t{name}\nVmRSS:\t {ram} kB\nVmSwap:\t {swap} kB\n")
        (self.proc / "4").mkdir()   # ended meanwhile
        got = memory.programs()
        self.assertEqual([(p["n"], p["count"]) for p in got], [("python3", 1), ("nginx", 2)])
        self.assertEqual(got[1]["ram"], (4280 + 648) * 1024)


class NetTests(unittest.TestCase):
    def test_one_context(self) -> None:
        net._context.cache_clear()
        with mock.patch.object(net.ssl, "create_default_context", wraps=net.ssl.create_default_context) as made:
            jobs = [threading.Thread(target=net.tls) for _ in range(6)]
            for job in jobs:
                job.start()
            for job in jobs:
                job.join()
        self.assertEqual(made.call_count, 1)
        self.assertIs(net.tls(), net.tls())
        self.assertTrue(net.tls().check_hostname)

    def test_the_second_request_waits_for_the_first(self) -> None:
        once, gate, calls = net.Once(), threading.Event(), []

        def work() -> int:
            calls.append(1)
            gate.wait(5)
            return 7
        out: list[int] = []
        both = [threading.Thread(target=lambda: out.append(once.run("k", work))) for _ in range(2)]
        for t in both:
            t.start()
        gate.set()
        for t in both:
            t.join(5)
        self.assertEqual((out, len(calls)), ([7, 7], 1))
        self.assertEqual([once.run("", lambda: 1), once.run("", lambda: 2)], [1, 2])   # no key: nothing is kept
        with self.assertRaises(ValueError):
            once.run("e", lambda: int("x"))
        self.assertIsNone(once.run("e", lambda: 1))   # the first one failed: it is not repeated behind one's back


if __name__ == "__main__":
    unittest.main()
