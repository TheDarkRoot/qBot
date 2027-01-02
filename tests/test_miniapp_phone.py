"""Mini App: profile pictures, fingerprint, home layout, gallery, folder sizes, 24-hour history and the button under messages."""

from __future__ import annotations

import struct
import time
import unittest
from typing import Any
from unittest import mock

from core import notify_buttons as nb
from core.device_history import SLOT_SEC, SLOTS, DeviceHistory
from core.fileprops import embedded_thumbnail
from core.security import PinGuard, hash_pin
from core.state import StateStore
from handlers.miniapp import sync_menu_button
from telegram.client import TelegramClient
from tests import test_miniapp as shared
from tests.helpers import tmpdir, translator
from tests.test_miniapp import ADMIN, OPERATOR, STRANGER, USER

JPEG = b"\xff\xd8\xff\xe0small\xff\xd9"


def jpeg_with_thumbnail(turn: int = 6, thumb: bytes = JPEG) -> bytes:
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHIHH", 0x0112, 3, 1, turn, 0) + struct.pack("<I", 26)
    ifd1 = struct.pack("<H", 2) + struct.pack("<HHII", 0x0201, 4, 1, 56) + struct.pack("<HHII", 0x0202, 4, 1, len(thumb)) + struct.pack("<I", 0)
    body = b"Exif\0\0" + b"II*\0" + struct.pack("<I", 8) + ifd0 + ifd1 + thumb
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(body) + 2) + body + b"\xff\xda\0\2picture"


class PhoneTests(shared.MiniAppTests):
    PIN = "482913"

    # ---- profile pictures ----

    def test_a_profile_picture_stays_in_memory_and_follows_a_change(self) -> None:
        tg = self.router._tg
        pic = {"mark": "a", "data": JPEG}
        tg.get_user_profile_photos = lambda uid, limit=1: {"photos": [[{"file_id": "s", "file_unique_id": "s", "width": 80}, {"file_id": "m", "file_unique_id": pic["mark"], "width": 320}]]}
        tg.get_file = lambda fid: {"file_path": fid}
        loads: list[str] = []
        tg.download_file = lambda path, **kw: loads.append(path) or pic["data"]
        before = sorted(p.name for p in self.base.rglob("*"))
        token = self.login()
        first = self.api("avatar", None, token)[1]["img"]
        self.assertTrue(first.startswith("data:image/jpeg;base64,"))
        self.assertEqual(self.api("avatar?fresh=1", None, token)[1]["img"], first)
        self.assertEqual(loads, ["m"])   # the same picture is not fetched twice
        pic.update(mark="b", data=b"\x89PNGnew")
        self.assertTrue(self.api("avatar?fresh=1", None, token)[1]["img"].startswith("data:image/png"))
        self.assertEqual(len(self.web.mini._avatars), 1)
        pic["data"] = b"<svg onload=x>"
        pic["mark"] = "c"
        self.assertEqual(self.api("avatar?fresh=1", None, token)[1]["img"], "")
        tg.get_user_profile_photos = mock.Mock(side_effect=OSError("offline"))
        self.assertEqual(self.api("avatar?fresh=1", None, token)[0], 200)
        tg.get_user_profile_photos = lambda uid, limit=1: {"photos": []}
        self.assertEqual(self.api("avatar?fresh=1", None, token)[1], {"img": ""})
        self.assertEqual(self.web.mini._avatars, {})
        self.assertEqual(sorted(p.name for p in self.base.rglob("*") if "state" not in p.name and "audit" not in p.name), [n for n in before if "state" not in n and "audit" not in n])

    def test_only_admins_see_the_pictures_of_others(self) -> None:
        self.router._tg.get_user_profile_photos = lambda uid, limit=1: {"photos": []}
        self.assertEqual(self.api(f"avatar?id={ADMIN}", None, self.login(USER))[0], 403)
        self.assertEqual(self.api(f"avatar?id={USER}", None, self.login())[0], 200)
        for bad in (STRANGER, "x", "9" * 30):
            self.assertEqual(self.api(f"avatar?id={bad}", None, self.login())[0], 403)

    # ---- fingerprint ----

    def test_a_fingerprint_opens_what_the_pin_opens(self) -> None:
        pin, token = self.router._pin, self.login()
        ask = lambda **b: self.api("bio", {"device": "dev-1", **b}, token)
        self.assertEqual(ask(a="set")[1]["error"], "pin")   # setting it up needs the PIN itself
        self.api("pin", {"pin": self.PIN}, token)
        key = ask(a="set")[1]["key"]
        self.assertGreater(len(key), 30)
        self.assertNotIn(key, str(self.state.get("app_bio")))
        pin._unlocked_until.clear()
        for wrong in ({"key": "x"}, {}, {"key": key, "device": "dev-2"}):
            self.assertEqual(ask(a="use", **wrong)[1]["error"], "bio_gone")
        self.assertFalse(pin.is_unlocked(ADMIN))
        other = self.login(OPERATOR)
        self.assertEqual(self.api("bio", {"a": "use", "device": "dev-1", "key": key}, other)[0], 403)   # somebody else's key
        self.assertEqual(ask(a="use", key=key), (200, {"ok": True}))
        self.assertTrue(pin.is_unlocked(ADMIN))
        self.assertFalse(pin.is_unlocked(OPERATOR))
        pin.set_hash(hash_pin("999111"))   # a new PIN ends every stored key
        self.assertEqual(ask(a="use", key=key)[1]["error"], "bio_gone")
        pin.set_hash("")
        self.assertEqual(ask(a="use", key=key)[0], 403)
        self.assertEqual(ask(a="set")[1]["error"], "need_pin")

    def test_a_fingerprint_does_not_end_a_lock_out_and_can_be_removed(self) -> None:
        token = self.login()
        self.api("pin", {"pin": self.PIN}, token)
        key = self.api("bio", {"a": "set", "device": "d"}, token)[1]["key"]
        for _ in range(5):
            self.api("pin", {"pin": "000000"}, token)
        self.assertEqual(self.api("bio", {"a": "use", "device": "d", "key": key}, token)[1]["error"], "pin_locked")
        self.router._pin._records.clear()
        self.assertEqual(self.api("bio", {"a": "drop", "device": "d"}, token)[0], 200)
        self.assertEqual(self.api("bio", {"a": "use", "device": "d", "key": key}, token)[0], 403)
        self.assertEqual(self.state.get("app_bio"), {})
        self.assertEqual(self.api("bio", {"a": "set", "device": "<x>"}, token)[0], 400)
        self.assertEqual(self.api("bio", {"a": "set", "device": "d"}, self.login(USER))[0], 403)

    # ---- home layout ----

    def test_everyone_arranges_their_own_home_page(self) -> None:
        token = self.login()
        self.assertEqual(self.api("look", {"order": ["tr", "sp"], "off": ["pc"]}, token)[0], 200)
        self.assertEqual(self.api("session", None, token)[1]["look"], {"order": ["tr", "sp"], "off": ["pc"]})
        self.assertEqual(self.api("session", None, self.login(USER))[1]["look"], {})
        for bad in ({}, {"order": ["zz"], "off": []}, {"order": ["tr", "tr"], "off": []}, {"order": [{}], "off": []}, {"order": "tr", "off": []}):
            self.assertEqual(self.api("look", bad, token)[0], 400, bad)
        self.api("look", {"order": [], "off": []}, token)
        self.assertEqual(self.api("session", None, token)[1]["look"], {})

    # ---- gallery and folder sizes ----

    def test_gallery_pictures(self) -> None:
        (self.base / "a.jpg").write_bytes(jpeg_with_thumbnail())
        (self.base / "b.png").write_bytes(b"\x89PNG" + b"x" * 50)
        (self.base / "c.heic").write_bytes(b"x")
        (self.base / "big.jpg").write_bytes(b"\xff\xd8" + b"x" * (3 << 20))
        names = ["a.jpg", "b.png", "c.heic", "big.jpg", "film.mkv", "gone.jpg", "sub"]
        code, got = self.api("thumbs", {"paths": [str(self.base / n) for n in names]}, self.login())
        self.assertEqual(code, 200)
        rows = got["list"]
        self.assertTrue(rows[0]["img"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(rows[0]["o"], 6)
        self.assertTrue(rows[1]["src"].startswith("/d/") and rows[2]["src"].startswith("/d/"))
        self.assertEqual(rows[3:], [{}, {}, {}, {}])
        self.assertEqual(self.api("thumbs", {"paths": [f"/x{i}" for i in range(30)]}, self.login())[0], 400)
        self.assertEqual(self.api("thumbs", {"paths": ["/etc/passwd"]}, self.login())[1]["list"], [{}])
        self.assertEqual(self.api("thumbs", {"paths": ["/x"]}, self.login(OPERATOR))[0], 403)

    def test_damaged_thumbnails_are_left_out(self) -> None:
        good, path = jpeg_with_thumbnail(), self.base / "t.jpg"
        path.write_bytes(good)
        self.assertEqual(embedded_thumbnail(str(path)), (JPEG, 6))
        for bad in (good[:30], good[:60], b"", b"\xff\xd8", jpeg_with_thumbnail(thumb=b"no picture"), good.replace(b"II*\0", b"XX*\0")):
            path.write_bytes(bad)
            self.assertIsNone(embedded_thumbnail(str(path)), bad)
        path.write_bytes(jpeg_with_thumbnail(turn=99))
        self.assertEqual(embedded_thumbnail(str(path)), (JPEG, 1))
        self.assertIsNone(embedded_thumbnail(str(self.base / "none.jpg")))

    def _sizes(self, token: str, extra: str = "") -> dict[str, Any]:
        for _ in range(100):
            got = self.api(f"sizes?path={self.base}{extra}", None, token)[1]
            extra = ""
            if not got["running"]:
                return {r["n"]: r for r in got["list"]}
            time.sleep(0.02)
        self.fail("still counting")

    def test_folder_sizes(self) -> None:
        (self.base / "sub" / "deep").mkdir()
        (self.base / "sub" / "deep" / "x").write_bytes(b"x" * 700)
        (self.base / "sub" / "y").write_bytes(b"x" * 300)
        (self.base / "link").symlink_to(self.base / "sub")
        (self.base / "sub" / "loop").symlink_to(self.base)
        token = self.login()
        rows = self._sizes(token)
        self.assertEqual((rows["sub"]["f"], rows["sub"]["ok"], rows["film.mkv"]["z"]), (3, True, 10))
        self.assertTrue(1000 <= rows["sub"]["z"] < 1300)   # the links themselves, never what they point to
        self.assertTrue(rows["link"]["ok"])
        (self.base / "sub" / "y").write_bytes(b"x" * 5000)
        self.assertLess(self._sizes(token)["sub"]["z"], 1300)   # kept for a while
        self.assertGreater(self._sizes(token, "&again=1")["sub"]["z"], 5000)
        self.assertEqual(self.api("sizes?path=/etc", None, token)[0], 400)
        self.assertEqual(self.api(f"sizes?path={self.base}", None, self.login(USER))[0], 403)

    def test_counting_ends_when_nobody_asks(self) -> None:
        mini = self.web.mini
        use = {"dir": str(self.base), "running": True, "whole": False, "halt": False, "at": 0.0, "asked": time.monotonic() - 60,
               "rows": {str(self.base / "sub"): {"z": 0, "f": 0, "ok": False}}}
        mini._measure(use, [str(self.base / "sub")])
        self.assertEqual((use["running"], use["whole"]), (False, False))

    # ---- 24 hours ----

    def test_device_day(self) -> None:
        auto = self.router._automation = mock.MagicMock()
        auto.device_history = DeviceHistory(None)
        auto.device_history.add({"mem": 40.0, "swap": None, "temp": 61.0})
        got = self.api("devday", None, self.login())[1]
        self.assertEqual((got["mem"][-1], got["swap"][-1], got["temp"][-1], len(got["mem"])), (40.0, None, 61.0, SLOTS))
        self.assertEqual(self.api("devday", None, self.login(OPERATOR))[0], 403)

    def test_waiting_requests_reach_the_home_page_of_admins(self) -> None:
        self.assertEqual(self.api("status", None, self.login())[1]["asks"], 0)
        self.assertNotIn("asks", self.api("status", None, self.login(OPERATOR))[1])


for _name in [n for n in dir(shared.MiniAppTests) if n.startswith("test_")]:   # they ran in their own class already
    setattr(PhoneTests, _name, None)


class DeviceHistoryTests(unittest.TestCase):
    def test_averages_are_kept_for_a_day_and_survive_a_restart(self) -> None:
        state, start = StateStore(tmpdir() / "state.json"), 1_800_000_000 // 3600 * 3600
        hist = DeviceHistory(state)
        for i in range(SLOTS + 10):
            for part, mem in ((5, 40.0), (65, 60.0)):
                hist.add({"mem": mem, "swap": None, "temp": 50.0 + i}, now=start + i * SLOT_SEC + part)
        now = start + (SLOTS + 9) * SLOT_SEC + 70
        got = hist.series(now)
        self.assertEqual(len(hist._slots), SLOTS)
        self.assertEqual(set(got["mem"]), {50.0})
        self.assertEqual(set(got["swap"]), {None})
        self.assertEqual(got["temp"][-1], 50.0 + SLOTS + 9)
        again = DeviceHistory(state).series(now)
        self.assertGreater(sum(v is not None for v in again["mem"]), SLOTS - 12)
        hist.add({"mem": 1.0}, now=start - 86400)   # the clock was set back
        self.assertEqual(len(hist._slots), 1)

    def test_damaged_state_is_ignored(self) -> None:
        state = StateStore(tmpdir() / "state.json")
        for raw in ([], {"x": [1]}, {"5": "a"}, {"5": [1, 2, 3, 4, 5, "z"]}):
            state.set("device_history", raw)
            self.assertEqual(DeviceHistory(state)._slots, {})

    def test_sensors(self) -> None:
        from monitor.system_info import read_load_sample
        got = read_load_sample()
        self.assertEqual(set(got), {"mem", "swap", "temp"})
        with mock.patch("core.clock.time_trusted", return_value=False):
            hist = DeviceHistory(None)
            hist.sample()
        self.assertEqual(hist._slots, {})


class AppButtonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(nb.set_app_url, "")
        self.tr = translator("tr")

    def test_no_button_while_the_app_is_off(self) -> None:
        nb.set_app_url("")
        self.assertEqual(len(nb.with_nav(self.tr, [nb.UPDATE])["inline_keyboard"]), 1)
        self.assertIsNone(nb.with_app(self.tr, "asks"))

    def test_the_button_opens_the_right_page(self) -> None:
        router = mock.MagicMock()
        sync_menu_button(router, True, "https://x.example/")
        first = nb.with_nav(self.tr, [nb.LIST_ERR, nb.DISKS])["inline_keyboard"][0]
        self.assertEqual(first[0]["web_app"]["url"], "https://x.example/app?p=list-err")
        self.assertIn("Uygulamada", first[0]["text"])
        kept = nb.with_app(self.tr, "tor-abc", {"inline_keyboard": [[{"text": "x", "callback_data": "y"}]]})
        assert kept is not None
        self.assertEqual(len(kept["inline_keyboard"]), 2)
        self.assertEqual(len(nb.with_nav(self.tr, [("🧭", "btn_menu", "zz:none")])["inline_keyboard"]), 1)   # no page of its own
        sync_menu_button(router, False, "")
        self.assertIsNone(nb.with_app(self.tr, "asks"))

    def test_groups_get_the_message_without_the_button(self) -> None:
        nb.set_app_url("https://x.example/app")
        tg = TelegramClient("1:a")
        sent: list[Any] = []
        with mock.patch.object(tg, "_call", side_effect=lambda method, payload: sent.append(payload["reply_markup"]) or {}):
            tg.send_message(5, "a", reply_markup=nb.with_nav(self.tr, [nb.UPDATE]))
            tg.send_message(-100, "a", reply_markup=nb.with_nav(self.tr, [nb.UPDATE]))
            tg.send_message(-100, "a", reply_markup=nb.with_app(self.tr, "asks"))
        self.assertEqual([len(m["inline_keyboard"]) if m else None for m in sent], [2, 1, None])


class SealTests(unittest.TestCase):
    def test_a_seal_belongs_to_one_pin(self) -> None:
        a, b = PinGuard(hash_pin("111111")), PinGuard(hash_pin("222222"))
        self.assertEqual(a.seal("k"), a.seal("k"))
        self.assertNotEqual(a.seal("k"), b.seal("k"))


if __name__ == "__main__":
    unittest.main()
