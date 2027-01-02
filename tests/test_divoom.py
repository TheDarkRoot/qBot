"""The displays of Divoom (v2.49), Times Gate and Times Frame: pictures, connections, loops and the settings pages."""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock

from core.divoom import gif, jpeg, link, look, loop, shelf
from core.divoom.look import THEMES
from core.divoom.times_frame import device as frame_device
from core.divoom.times_frame.service import FrameLoop
from core.divoom.times_frame.sheet import HIGH, WIDE, Sheet
from core.divoom.times_gate import device, live, screens, service, wolf
from core.divoom.times_gate.screens import DRAWN, KINDS, Painter
from core.speed_history import SpeedHistory
from tests import test_miniapp, test_webui
from tests.test_flows_ui import quiet

MB = 1048576
FIVE = ("torrent", "disk", "wolf", "system", "event")
NIGHT: dict[str, Any] = {"night": False, "night_from": "23:00", "night_to": "07:00", "night_bright": 0, "off": False, "day_bright": 0, "power": True, "wake": True}
FIGURES: dict[str, dict[str, Any]] = {
    "speed": {"dl": 27.6 * MB, "ul": 2 * MB, "day": [None, 3 * MB, 30 * MB, 12 * MB], "day_up": [0, MB, 2 * MB, MB]},
    "torrent": {"counts": {"down": 2, "seed": 14, "err": 0}, "top": {"n": "ubuntu-26.04-desktop-amd64.iso", "p": .42, "e": 3720, "d": 10 * MB}},
    "disk": {"disks": [{"label": "Medya", "total": 100, "used": 61, "free": 1.4e12}, {"label": "Depo", "total": 100, "used": 95, "free": 7e10}]},
    "system": {"temp": 58, "ram": .62, "load": .42, "uptime": 136800},
    "wolf": {"clock": ""},
    "queue": {"rows": [{"n": "ubuntu-26.04.iso", "p": .42, "d": 12 * MB, "e": 3700}, {"n": "x" * 90, "p": 1, "d": 0, "e": 8640000}]},
    "recent": {"rows": [{"n": "debian.13.iso", "at": "18:02", "s": 4e9}] * 3},
    "traffic": {"on": True, "today": [4e10, 6e9], "month": [4e11, 7e10], "week": [1, 5, 0, 9, 2, 4, 3]},
    "net": {"cut": False, "count": 2, "test": {"down": 94.3, "up": 23.0, "ping": 9, "at": "12:30"}},
    "pcs": {"rows": [{"n": "Masaüstü", "on": True}, {"n": "NAS", "on": False}]},
    "shows": {"rows": [{"n": "Silo", "s": 3, "e": 5, "in": 0}, {"n": "Severance", "s": 3, "e": 2, "in": 1}, {"n": "Dark", "s": 1, "e": 1, "in": 30}]},
    "date": {"mday": 28, "month": 2, "year": 2027, "weekday": 6},
    "alert": {"done": 5, "bad": 1, "cut": False},
    "event": {"head": "✅ İndirme tamamlandı", "body": "Debian.13.1.0.iso", "at": "18:04", "crit": False, "past": [0, 3 * MB, 30 * MB] * 24, "past_up": [MB] * 72},
    "clock": {"clock": "18:20", "head": "✅ İndirme tamamlandı", "body": "Debian.13.1.0.iso", "at": "18:04", "crit": False},
}


class FakeClock(ThreadingHTTPServer):
    """Takes commands like a Times Gate: it wants the token and ignores a picture whose number is not higher."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.shown: dict[int, bytes] = {}
        self.films: dict[int, bytes] = {}              # the moving pictures that it has fetched, by screen
        self.written: dict[int, list[dict[str, Any]]] = {}   # what it writes over them
        self.stuck, self.fetches = False, True
        self.off, self.zone, self.sets = 0.0, 0, 0      # how wrong its time is; its time zone; None for off: it does not know it
        self.keeps = True                               # whether it takes the time that it gets
        self.number, self.token, self.deaf, self.bright = 0, 123456, False, 80
        super().__init__(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def take(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.seen.append({k: v for k, v in body.items() if k != "PicData"})
        if path != "/post" or body.get("LocalToken") != self.token:
            return {"error_code": "DeviceToken is err"}
        if body["Command"] == "Draw/ResetHttpGifId":
            self.number = 0
        if body["Command"] == "Channel/SetBrightness":
            self.bright = body["Brightness"]
        if body["Command"] == "Channel/GetAllConf":
            return {"error_code": 0, "Brightness": self.bright}
        if body["Command"] == "Draw/GetHttpGifId":
            return {"error_code": 0, "PicId": self.number}
        if body["Command"] == "Draw/SendHttpGif":
            screen = body["LcdArray"].index(1)
            assert body["PicNum"] == 1, "in many parts it shows the loading sign"
            self.stuck = self.stuck or screen in self.written
            if body["PicID"] > self.number:
                self.number, self.shown[screen] = body["PicID"], base64.b64decode(body["PicData"])
                self.films.pop(screen, None)
        if body["Command"] == "Device/GetDeviceTime":
            now = int(time.time() + self.off)
            return {"error_code": 0, "UTCTime": now, "LocalTime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now + self.zone))}
        if body["Command"] == "Device/SetUTC":
            self.sets += 1
            if self.keeps:
                self.off = body["Utc"] - time.time()
        if body["Command"] == "Draw/ClearHttpText":
            self.written.pop(body["LcdId"], None)
        if body["Command"] == "Device/PlayGif":
            screen = body["LcdArray"].index(1)
            self.stuck = self.stuck or screen in self.written
            self.fetch(screen, body["FileName"][0])
        if body["Command"] == "Draw/SendHttpItemList":
            self.stuck = self.stuck or not body["ItemList"] or body["NewFlag"] == 0 and body["LcdIndex"] not in self.written
            old = {} if body["NewFlag"] else {x["TextId"]: x for x in self.written[body["LcdIndex"]]}
            self.written[body["LcdIndex"]] = list({**old, **{x["TextId"]: x for x in body["ItemList"]}}.values())
            if body["NewFlag"]:
                self.fetch(body["LcdIndex"], body["BackgroudGif"])
        return {"error_code": 0}

    def fetch(self, screen: int, address: str) -> None:
        """It answers first and fetches the picture a little later."""
        def go() -> None:
            with urllib.request.urlopen(address, timeout=5) as answer:
                self.films[screen] = answer.read()
        if self.fetches:
            threading.Timer(.05, go).start()

    def commands(self) -> list[str]:
        return [s["Command"] for s in self.seen]


class _Handler(BaseHTTPRequestHandler):
    server: FakeClock

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.deaf:
            self.connection.close()
            return
        out = json.dumps(self.server.take(self.path, body)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class PictureTests(unittest.TestCase):
    def test_every_screen_in_every_color(self) -> None:
        painter = Painter()
        for color in (*THEMES, "#e6288c", "#e6288c,#ffa0d0,#ffe0f0,#ffc040", "#000000"):
            for lang in ("tr", "en", "ja"):
                for kind in DRAWN:
                    picture = painter.picture(kind, FIGURES[kind], color, lang)
                    self.assertTrue(picture.startswith(b"\xff\xd8") and picture.endswith(b"\xff\xd9"))
                    self.assertTrue(screens.LEAST <= len(picture) <= 7000, (kind, color, len(picture)))

    def test_screens_without_figures(self) -> None:
        painter = Painter()
        odd: list[dict[str, Any]] = [{}, {"ok": False}, {"dl": 5e12, "ul": 9e12, "day": [0] * 24}, {"top": {"n": "", "p": 1, "e": 8640000, "d": 0}, "counts": {"err": 123456}},
               {"top": {"n": "日本語 " * 40, "p": 2, "e": 9e9}}, {"disks": [{"label": "x" * 200, "total": 0}] * 9}, {"temp": None, "ram": 1, "uptime": 9e9, "load": 999},
               {"clock": "23:59", "head": "Ş" * 300, "body": "<b>" * 99, "at": "31.12", "crit": True}]
        for data in odd:
            for kind in DRAWN:
                self.assertTrue(painter.picture(kind, data, "Blue", "tr"))

    def test_the_same_figures_give_the_same_picture(self) -> None:
        painter = Painter()
        first = painter.picture("speed", FIGURES["speed"], "Blue", "tr")
        self.assertNotEqual(first, painter.picture("speed", FIGURES["speed"], "Red", "tr"))
        self.assertEqual(first, painter.picture("speed", FIGURES["speed"], "Blue", "tr"))
        self.assertNotEqual(first, painter.picture("speed", {**FIGURES["speed"], "dl": 3 * MB}, "Blue", "tr"))

    def test_a_small_picture_is_filled_up(self) -> None:
        plain = jpeg.Encoder(80).encode(bytes([90]) * 16384, bytes([128]) * 4096, bytes([128]) * 4096)
        filled = jpeg.padded(plain, 5300)
        self.assertEqual(len(filled), 5300)
        self.assertEqual(filled.split(b"\xff\xfe", 1)[0], b"\xff\xd8")
        self.assertEqual(jpeg.padded(filled, 100), filled)

    def test_the_encoder_against_a_decoder(self) -> None:
        """A small decoder of its own: what goes in has to come out again, nearly."""
        y = bytes((x * 2 + row) & 255 if row < 64 else (40, 200)[(x // 9 + row // 7) & 1] for row in range(128) for x in range(128))
        data = jpeg.Encoder(92).encode(y, bytes([120]) * 4096, bytes([140]) * 4096)
        self.assertLess(_mean_error(data, y), 6)

    def test_words(self) -> None:
        self.assertEqual(look.capitals("indirme ışık é Ş 日", "tr"), "İNDİRME IŞIK E Ş")
        self.assertEqual(look.capitals("indirme", "en"), "INDIRME")
        self.assertEqual(look.title("Ubuntu.26.04.desktop_amd64", "en"), "UBUNTU 26.04 DESKTOP AMD64")
        self.assertEqual((look.percent(.999, "tr"), look.percent(1.2, "en")), ("%99", "100%"))
        self.assertEqual((look.rate(27.6 * MB), look.rate(300 * 1024), look.rate(250 * MB)), (("27.6", "MB/S"), ("300", "KB/S"), ("250", "MB/S")))
        self.assertEqual((look.amount(1.4 * 1024**4), look.amount(512 * 1024**3), look.amount(0)), ("1.4 TB", "512 GB", "0.0 MB"))
        self.assertEqual((look.span(3720, "tr"), look.span(20, "en"), look.span(400000, "tr")), ("1 SA", "1 MIN", "4 GÜN"))

    def test_colors(self) -> None:
        self.assertEqual(look.light_of(THEMES["Blue"][0]), "#0193ff")
        for good in ("Blue", "#1b80cb", "1b80cb", "#1b80cb,#7dc8ff,#b9ffff,#ffbe5a"):
            self.assertTrue(look.good_color(good), good)
        for bad in ("Pink", "#12", "#1b80cb,#7dc8ff", "", None, 5, "#1b80cb;x"):
            self.assertFalse(look.good_color(bad), bad)


def _mean_error(data: bytes, y: bytes) -> float:
    """Decode the brightness of a picture of ours and compare it."""
    import math
    at, quant, codes = 2, {}, {}
    while data[at + 1] != 0xDA:
        kind, size = data[at + 1], int.from_bytes(data[at + 2:at + 4], "big")
        part = data[at + 4:at + 2 + size]
        if kind == 0xDB:
            quant[part[0]] = part[1:65]
        if kind == 0xC4:
            code = n = 0
            table = codes[part[0]] = {}
            for length in range(1, 17):
                for _ in range(part[length]):
                    table[format(code, f"0{length}b")] = part[17 + n]
                    code, n = code + 1, n + 1
                code <<= 1
        at += 2 + size
    raw = data[at + 2 + int.from_bytes(data[at + 2:at + 4], "big"):-2].replace(b"\xff\x00", b"\xff")
    bits, pos = bin(int.from_bytes(b"\x01" + raw, "big"))[3:], 0

    def symbol(table: dict[str, int]) -> int:
        nonlocal pos
        for length in range(1, 17):
            found = table.get(bits[pos:pos + length])
            if found is not None:
                pos += length
                return found
        raise AssertionError("not a code")

    def number(size: int) -> int:
        nonlocal pos
        text = bits[pos:pos + size]
        pos += size
        return 0 if not size else int(text, 2) if text[0] == "1" else int(text, 2) - (1 << size) + 1
    cosine = [[math.cos((2 * x + 1) * u * math.pi / 16) * (.5 if u else 8 ** -.5) for u in range(8)] for x in range(8)]
    last, wrong = [0, 0, 0], 0.0
    for block in range(64 * 6):
        comp = max(0, block % 6 - 3)
        pair = 1 if comp else 0
        flat = [0.0] * 64
        last[comp] += number(symbol(codes[pair]))
        flat[0] = last[comp] * quant[pair][0]
        k = 1
        while k < 64:
            both = symbol(codes[16 + pair])
            if both == 0:
                break
            k += both >> 4
            if both & 15:
                flat[jpeg._ZIGZAG[k]] = number(both & 15) * quant[pair][k]
            k += 1
        if comp:
            continue
        unit, part_ = divmod(block, 6)
        left, top = unit % 8 * 16 + part_ % 2 * 8, unit // 8 * 16 + part_ // 2 * 8
        half = [[sum(cosine[x][u] * flat[v * 8 + u] for u in range(8)) for x in range(8)] for v in range(8)]
        for row in range(8):
            for x in range(8):
                value = sum(cosine[row][v] * half[v][x] for v in range(8)) + 128
                wrong += abs(value - y[(top + row) * 128 + left + x])
    return wrong / 16384


def _pictures_of(data: bytes) -> int:
    """Reads a GIF file like a viewer does, and gives the number of its pictures."""
    assert data[:6] == b"GIF89a" and data[6:10] == b"\x80\0\x80\0" and data[-1:] == b";"
    at, count = 13 + 768, 0
    while data[at] != 0x3B:
        extra = data[at] == 0x21
        at += 2 if extra else 11
        if not extra:
            places = b""
        while data[at]:
            if not extra:
                places += data[at + 1:at + 1 + data[at]]
            at += data[at] + 1
        at += 1
        if not extra:
            out = _unsqueeze(places)
            assert len(out) == 16384 and 0 not in out, "place 0 is see-through on the clock"
            count += 1
    return count


def _unsqueeze(data: bytes) -> bytes:
    bits = int.from_bytes(data, "little")
    at, width, table, out, last = 0, 9, [bytes([n]) for n in range(256)] + [b"", b""], bytearray(), b""
    while True:
        code = bits >> at & (1 << width) - 1
        at += width
        if code == 257:
            return bytes(out)
        if code == 256:
            width, last = 9, b""
            del table[258:]
            continue
        found = table[code] if code < len(table) else last + last[:1]
        if last and len(table) < 4096:
            table.append(last + found[:1])
        out += found
        last = found
        if len(table) == 1 << width and width < 12:
            width += 1


class FilmTests(unittest.TestCase):
    def test_what_goes_in_comes_out(self) -> None:
        import random
        luck = random.Random(3)
        for made in (bytes([5]) * 16384, bytes(luck.randrange(1, 256) for _ in range(16384)), bytes(n // 60 % 9 + 1 for n in range(16384))):
            blocks, data, at = gif.squeeze(made), b"", 1
            while blocks[at]:
                data += blocks[at + 1:at + 1 + blocks[at]]
                at += blocks[at] + 1
            self.assertEqual(_unsqueeze(data), made)

    def test_every_face_in_motion(self) -> None:
        painter = Painter()
        for color in ("Blue", "#000000", "#e6288c,#ffa0d0,#ffe0f0,#ffc040"):
            for face in ("time", "pair", "wolf") if color == "Blue" else ("time", "pair"):
                calls = 0
                while not painter.film(face, color, "tr"):
                    calls += 1
                self.assertEqual((calls, _pictures_of(painter.film(face, color, "tr"))), (wolf.FRAMES, wolf.FRAMES))
                self.assertLess(len(painter.film(face, color, "tr")), 500_000)


class WritingTests(unittest.TestCase):
    def test_it_stays_in_the_middle(self) -> None:
        for face in ("time", "pair"):
            for style in (*range(live.STYLES), 99):
                for seconds in (True, False):
                    found = live.writing(face, style, seconds)
                    self.assertEqual("".join(key for key, _f, _t in found) in ("hms", "hm" + "s"), seconds)
                    self.assertTrue(all(40 <= top and top + font[2] <= 92 for _k, font, top in found), found)


class ShelfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shelf = shelf.Shelf("127.0.0.1")
        self.addCleanup(self.shelf.close)

    def test_only_what_lies_there(self) -> None:
        first = self.shelf.put(1, b"one")
        self.assertRegex(first, r"^http://127\.0\.0\.1:\d+/[0-9a-f]{12}\.gif$")
        self.assertFalse(self.shelf.taken(first))
        with urllib.request.urlopen(first, timeout=5) as answer:
            self.assertEqual((answer.read(), answer.headers["Content-Type"]), (b"one", "image/gif"))
        self.until_taken(first)
        second = self.shelf.put(1, b"two")
        for gone in (first, second.rsplit("/", 1)[0] + "/config.json", second.rsplit("/", 1)[0] + "/../config.json"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(gone, timeout=5)
            caught.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(second, b"x", timeout=5)
        caught.exception.close()

    def until_taken(self, address: str) -> None:
        end = time.monotonic() + 5
        while not self.shelf.taken(address):
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)

    def test_nobody_else_gets_anything(self) -> None:
        address = self.shelf.put(1, b"one")
        self.shelf._ip = "192.168.1.26"
        with self.assertRaises(OSError):
            urllib.request.urlopen(address, timeout=5)


class _WithClock(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.addCleanup(self.clock.server_close)
        self.addCleanup(self.clock.shutdown)
        port = self.clock.server_address[1]
        for name, value in (("DOORS", ((port, "/post"),)),):
            patch = mock.patch.object(device, name, value)
            patch.start()
            self.addCleanup(patch.stop)


class ClockTests(_WithClock):
    def test_only_the_home_network(self) -> None:
        for good in ("192.168.1.26", "10.0.0.5", "172.16.3.4"):
            self.assertTrue(link.good_address(good))
        for bad in ("8.8.8.8", "127.0.0.1", "169.254.1.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "clock.local", "192.168.1", "192.168.1.26:80", "::1", ""):
            self.assertFalse(link.good_address(bad), bad)

    def test_commands(self) -> None:
        clock = device.Clock("127.0.0.1", "123456")
        clock.open(True)
        clock.show(2, b"abc")
        clock.light("#0092ff", 50)
        self.assertEqual(self.clock.shown, {2: b"abc"})
        self.assertEqual(self.clock.commands(), ["Draw/ResetHttpGifId", "Channel/SetIndex", "Draw/SendHttpGif", "Channel/SetRGBInfo"])
        self.assertEqual({k: self.clock.seen[3][k] for k in ("OnOff", "Brightness", "Color", "SelectLightIndex")}, {"OnOff": 1, "Brightness": 50, "Color": "#0092ff", "SelectLightIndex": 0})
        self.assertFalse(clock.restarted())
        self.clock.number = 909   # the Divoom app has sent pictures as well
        self.assertFalse(clock.restarted())
        clock.show(1, b"x")
        self.assertEqual(self.clock.number, 910)
        self.clock.number = 0
        self.assertTrue(clock.restarted())

    def test_problems_have_names(self) -> None:
        with self.assertRaisesRegex(link.DivoomError, "token"):
            device.Clock("127.0.0.1", "1").open(True)
        self.clock.deaf = True
        with self.assertRaisesRegex(link.DivoomError, "unreachable"):
            device.Clock("127.0.0.1", "123456").open(True)

    def test_the_second_door(self) -> None:
        port = self.clock.server_address[1]
        with mock.patch.object(device, "DOORS", ((1, "/post"), (port, "/post"))):
            device.Clock("127.0.0.1", "123456").open(False)
        self.assertEqual(self.clock.commands(), ["Draw/ResetHttpGifId"])


class LoopTests(_WithClock):
    def setUp(self) -> None:
        super().setUp()
        self.cfg: dict[str, Any] = {"ip": "127.0.0.1", "token": "123456", "faces": list(FIVE), "color": "Blue", "light": True, "bright": 100, "wolf_sec": 600, "time_sec": 30, "wolf_move": True, "digits": 0, "seconds": True, "early": 0, "alert": False, **NIGHT}
        self.on, self.stop, self.data = True, threading.Event(), {k: dict(v) for k, v in FIGURES.items()}
        for where, name, value in ((loop, "good_address", bool), (loop, "WAITS", (0.05,)), (loop, "WAITS_AWAY", (0.05,)), (service, "GAP_SEC", 0.0), (live, "PAUSE_SEC", 0.0), (service, "PAUSE_SEC", 0.0), (service, "EVERY", dict.fromkeys(DRAWN, 0.0))):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.gate = service.Gate(lambda: self.cfg, lambda: self.on, lambda kind, _when: dict(self.data[kind]), lambda: "tr", self.stop, lambda k, v: self.cfg.update({k: v}))
        self.addCleanup(self._end)

    def _end(self) -> None:
        self.stop.set()
        thread = self.gate._thread
        self.gate._wake.set()
        if thread is not None:
            thread.join(5)

    def until(self, check: Any) -> None:
        end = time.monotonic() + 15
        while not check():
            self.assertLess(time.monotonic(), end, self.clock.commands()[-5:])
            time.sleep(0.02)

    def test_pictures_light_and_changes(self) -> None:
        self.gate.apply()
        self.until(lambda: len(self.clock.shown) == 5 and self.gate.ok)
        self.assertEqual([bool(p) for p in self.gate.pictures()], [True] * 5)
        self.assertIn("#0193ff", [s.get("Color") for s in self.clock.seen])
        sent = self.clock.commands().count("Draw/SendHttpGif")
        time.sleep(1.3)
        self.assertEqual(self.clock.commands().count("Draw/SendHttpGif"), sent)   # nothing new, nothing sent
        before = dict(self.clock.shown)
        self.data["disk"]["disks"][0]["used"] = 70
        self.until(lambda: self.clock.shown[1] != before[1])
        self.assertEqual(self.clock.shown[0], before[0])
        self.cfg = {**self.cfg, "color": "Red", "bright": 50}
        self.gate.apply()
        self.until(lambda: all(self.clock.shown[i] != before[i] for i in range(5)))
        light = [s for s in self.clock.seen if s["Command"] == "Channel/SetRGBInfo"][-1]
        self.assertEqual((light["Color"], light["Brightness"]), ("#ff160a", 50))
        self.on = False
        self.gate.apply()
        self.until(lambda: self.gate._thread is None)
        self.assertEqual((self.clock.seen[-1]["Command"], self.clock.seen[-1]["SelectIndex"]), ("Channel/SetIndex", 0))
        self.on = True
        self.gate.apply()
        self.until(lambda: self.gate.ok)

    def minute(self, seconds: float) -> Any:
        """Let the next minute begin in so many seconds: the loop sees another time of the day."""
        shift, real = (60 - time.time() % 60 - seconds) % 60, time.time   # always forwards
        patch = mock.patch.object(service.time, "time", lambda: real() + shift)
        patch.start()
        self.addCleanup(patch.stop)
        return lambda: real() + shift

    def test_only_the_wolf(self) -> None:
        self.cfg["faces"] = ["", "", "wolf_only", "", ""]
        self.gate.apply()
        self.until(lambda: 2 in self.clock.films)
        self.assertEqual(_pictures_of(self.clock.films[2]), wolf.FRAMES)
        self.assertIn(2, self.clock.shown, "a wolf at rest stands there until the moving one is ready")
        time.sleep(.3)
        sent = [c for c in self.clock.commands() if not c.startswith("Draw/Get")]
        time.sleep(1.5)
        self.assertEqual([c for c in self.clock.commands() if not c.startswith("Draw/Get")], sent, "then nothing is sent any more")
        self.assertLess(self.clock.number, 1000, "large numbers make the clock show a loading sign")
        self.assertEqual(self.clock.written, {})

    def test_the_clock_writes_the_time_itself(self) -> None:
        self.cfg["faces"] = ["time", "", "pair", "", ""]
        self.gate.apply()
        self.until(lambda: set(self.clock.films) == {0, 2})
        self.assertNotEqual(self.clock.films[0], self.clock.films[2])
        for screen, kinds in ((0, [5, 1]), (2, [6])):
            self.assertEqual([x["type"] for x in self.clock.written[screen]], kinds, "hours and minutes, and the seconds under them or beside them")
            for item in self.clock.written[screen]:
                self.assertTrue(0 <= item["x"] and item["x"] + item["TextWidth"] <= 128 and item["y"] + item["Textheight"] <= 128)
        self.until(lambda: not self.gate.still and self.gate.ok)
        films, font = dict(self.clock.films), self.clock.written[0][0]["font"]
        self.cfg["digits"] = 1
        self.gate.apply()
        self.until(lambda: self.clock.written[0][0]["font"] != font)
        self.assertEqual(self.clock.films, films, "only the writing changes")
        self.cfg["seconds"] = False
        self.gate.apply()
        self.until(lambda: [[x["type"] for x in self.clock.written.get(i, [])] for i in (0, 2)] == [[5], [5]])
        self.cfg["color"] = "Red"
        self.gate.apply()
        self.until(lambda: len(self.clock.films) == 2 and all(self.clock.films[i] != films[i] for i in films))
        self.cfg["faces"] = ["disk", "", "wolf_only", "", ""]
        before = self.clock.shown[0]
        self.gate.apply()
        self.until(lambda: self.clock.shown[0] != before and not self.clock.written and 2 in self.clock.films)
        self.assertFalse(self.clock.stuck)

    def test_it_keeps_our_time(self) -> None:
        self.cfg.update(faces=["", "", "time", "", ""], early=8)
        self.clock.off = -3.0
        self.gate.apply()
        self.until(lambda: abs(self.clock.off - 8) < .3)
        for sets, early in ((2, 9), (3, -5)):
            self.cfg["early"] = early
            self.gate.apply()
            self.until(lambda early=early: abs(self.clock.off - early) < .3)   # type: ignore[misc]
            self.assertEqual(self.clock.sets, sets, "one second counts too")
        self.assertEqual({x["type"] for x in self.clock.written[2]}, {5, 1}, "it counts by itself")

    def test_a_clock_that_keeps_another_time_asks_for_ours(self) -> None:
        for wrong in ({"keeps": False, "off": 20.0}, {"zone": 3600}, {"off": 7200.0}):
            with self.subTest(wrong):
                for name, value in {"keeps": True, "off": 0.0, "zone": 0, **wrong}.items():
                    setattr(self.clock, name, value)
                self.cfg.update(faces=["", "", "time", "", ""], early=30)
                self.gate.apply()
                self.until(lambda: [x["type"] for x in self.clock.written.get(2, [])] == [23, 23])
                said = []
                for item in self.clock.written[2]:
                    self.assertEqual(item["update_time"], 1)
                    with urllib.request.urlopen(item["TextString"], timeout=5) as answer:
                        said.append(json.loads(answer.read())["DispData"])
                self.assertIn(":".join(said), [time.strftime("%H:%M:%S", time.localtime(time.time() + 30 - n)) for n in (0, 1)])
                self.cfg["faces"] = ["", "", "", "disk", ""]
                self.gate.apply()
                self.until(lambda: not self.clock.written)

    def test_in_turns(self) -> None:
        self.cfg.update(faces=["", "", "wolf", "", ""], wolf_sec=1, time_sec=2)
        self.gate.apply()
        self.until(lambda: 2 in self.clock.films)
        animal = self.clock.films[2]
        self.until(lambda: self.clock.films.get(2, animal) != animal and self.clock.written)
        began = time.monotonic()
        self.until(lambda: self.clock.films.get(2) == animal and not self.clock.written)
        self.assertGreater(time.monotonic() - began, 1.5, "the time keeps its place as long as it was told")
        self.assertFalse(self.clock.stuck)

    def test_in_turns_at_rest(self) -> None:
        self.minute(50)
        self.cfg.update(faces=["", "", "wolf", "", ""], wolf_sec=1, time_sec=1, wolf_move=False)
        self.gate.apply()
        self.until(lambda: 2 in self.clock.shown)
        animal = self.clock.shown[2]
        self.until(lambda: self.clock.shown[2] != animal)
        self.until(lambda: self.clock.shown[2] == animal)
        self.assertEqual(self.clock.films, {})

    def test_a_clock_that_fetches_nothing(self) -> None:
        self.clock.fetches = False
        self.cfg["faces"] = ["", "", "pair", "wolf_only", ""]
        with mock.patch.object(live, "FETCH_SEC", .1), self.assertLogs("qbot.divoom", "WARNING"):
            self.gate.apply()
            self.until(lambda: self.gate.still and len(self.clock.shown) == 2 and self.gate.ok)
        self.until(lambda: not self.clock.written)
        self.assertFalse(self.clock.stuck)
        self.clock.fetches = True
        for move in (False, True):   # the switch on the page tries it again
            self.cfg["wolf_move"] = move
            self.gate.apply()
            self.until(lambda: not self.gate.still)
        self.until(lambda: set(self.clock.films) == {2, 3})

    def test_a_lower_number_after_a_film_is_no_power_cut(self) -> None:
        self.cfg["faces"] = ["", "", "wolf_only", "disk", ""]
        with mock.patch.object(service, "CHECK_SEC", .2):
            self.gate.apply()
            self.until(lambda: 2 in self.clock.films)
            self.clock.number = 0
            time.sleep(.6)
            self.assertEqual(self.clock.commands().count("Draw/ResetHttpGifId"), 1)

    def test_the_time_is_there_when_the_minute_begins(self) -> None:
        now, arrived, taken = self.minute(3.0), [], FakeClock.take

        def take(server: FakeClock, path: str, body: dict[str, Any]) -> dict[str, Any]:
            out = taken(server, path, body)
            if body.get("PicNum") == 1 and body["LcdArray"][2]:
                arrived.append((now(), server.shown[2]))
            return out
        self.cfg.update(faces=["clock", "disk", "time", "pair", ""], wolf_move=False)
        self.gate._collect = lambda kind, when: {"clock": time.strftime("%H:%M", time.localtime(when))} if kind == "clock" else dict(self.data[kind])
        for early in (0, 2, -3):
            self.cfg["early"] = early
            with mock.patch.object(FakeClock, "take", take):
                begins = now() // 60 * 60 + 60
                arrived.clear()
                self.gate.apply()
                wanted = Painter().picture("wolf", {"clock": time.strftime("%H:%M", time.localtime(begins))}, "Blue", "tr")
                self.until(lambda wanted=wanted: [a for a in arrived if a[1] == wanted])   # type: ignore[misc]
                came = next(a[0] for a in arrived if a[1] == wanted)
                self.assertLess(abs(came - (begins - early)), 1.6, "about when the minute begins, and earlier when that is wanted")
            self.minute(4.0) if not early else None
            now = self.minute(4.0)

    def test_the_night(self) -> None:
        def at(clock: str) -> Any:
            hour, minute = map(int, clock.split(":"))
            return mock.patch.object(loop.time, "localtime", return_value=time.struct_time((2027, 1, 2, hour, minute, 0, 5, 2, 0)))
        self.cfg.update(night=True, night_bright=20)
        for clock, level in (("22:59", None), ("23:00", 20), ("03:10", 20), ("07:00", None)):
            with at(clock):
                self.assertEqual(self.gate.night(), level, clock)
        self.cfg.update(night_from="01:00", night_to="05:00")
        for clock, level in (("00:59", None), ("01:00", 20), ("05:00", None)):
            with at(clock):
                self.assertEqual(self.gate.night(), level, clock)

    def test_darker_and_dark_at_night(self) -> None:
        level: list[int | None] = [None]
        with mock.patch.object(service.Gate, "night", lambda _self: level[0]):
            self.gate.apply()
            self.until(lambda: len(self.clock.shown) == 5 and self.gate.ok)
            self.assertNotIn("Channel/SetBrightness", self.clock.commands(), "the brightness of the Divoom app stays")
            level[0] = 20
            self.until(lambda: self.clock.bright == 20)
            self.until(lambda: [s["Brightness"] for s in self.clock.seen if s["Command"] == "Channel/SetRGBInfo"][-1] == 20)
            level[0] = None
            self.until(lambda: self.clock.bright == 80 and self.cfg["day_bright"] == 0)
            level[0] = 0
            self.until(lambda: self.cfg["off"] and not any(self.gate.pictures()))
            level[0] = None
            self.gate.apply()
            self.until(lambda: not self.cfg["off"] and all(self.gate.pictures()))
        self.assertEqual([s["OnOff"] for s in self.clock.seen if s["Command"] == "Channel/OnOffScreen"], [0, 1])

    def test_the_lamps_tell_it(self) -> None:
        def colors() -> list[str]:
            return [s["Color"] for s in self.clock.seen if s["Command"] == "Channel/SetRGBInfo"]
        self.cfg["alert"] = True
        with mock.patch.object(service, "ALERT_SEC", 0.0):
            self.gate.apply()
            self.until(lambda: self.gate.ok and self.gate._thread and len(self.clock.shown) == 5)
            time.sleep(1.2)
            self.assertEqual(colors(), ["#0193ff"], "what happened before is not told")
            self.data["alert"]["done"] = 9
            self.until(lambda: service.GREEN in colors())
            self.until(lambda: colors()[-1] == "#0193ff")
            self.data["alert"]["cut"] = True
            self.until(lambda: service.RED in colors())
            self.until(lambda: colors()[-1] == "#0193ff")

    def test_after_a_power_cut(self) -> None:
        def cut() -> None:
            self.clock.number = 0   # as it is when the clock has started anew
            self.gate.apply()

        def sent(command: str) -> list[int]:
            return [s["OnOff"] for s in self.clock.seen if s["Command"] == command]
        with mock.patch.object(service, "CHECK_SEC", 0.0):
            self.gate.apply()
            self.until(lambda: len(self.clock.shown) == 5 and self.gate.ok)
            self.assertEqual(sent("Channel/OnOffScreen"), [], "nothing is switched as long as nothing happens")
            self.cfg["wake"] = False
            cut()
            self.until(lambda: sent("Channel/OnOffScreen") == [0])
            self.assertIs(self.cfg["power"], False, "the page says so as well")
            self.assertEqual(sent("Channel/SetRGBInfo")[-1], 0, "the lamps are off too")
            self.clock.shown.clear()
            time.sleep(0.5)
            self.assertEqual(self.clock.shown, {}, "no pictures for dark screens")
            self.cfg["power"] = True
            self.gate.apply()
            self.until(lambda: len(self.clock.shown) == 5)
            self.assertEqual((sent("Channel/OnOffScreen"), sent("Channel/SetRGBInfo")[-1]), ([0, 1], 1))

    def test_switched_off_by_hand(self) -> None:
        self.gate.apply()
        self.until(lambda: self.gate.ok)
        self.cfg["power"] = False
        self.gate.apply()
        self.until(lambda: self.clock.seen[-1]["Command"] in ("Channel/OnOffScreen", "Draw/GetHttpGifId") and self.gate.ok and not any(self.gate.pictures()))
        self.clock.deaf = True
        with mock.patch.object(loop, "AWAY_SEC", 0.1), mock.patch.object(service, "CHECK_SEC", 0.1):
            self.gate.apply()
            with self.assertLogs("qbot.divoom", "WARNING"):
                self.until(lambda: self.gate.ok is False)
            time.sleep(0.3)
            self.clock.deaf = False   # the power is back, and "wake" is on
            self.until(lambda: self.cfg["power"] and any(self.gate.pictures()))

    def test_a_new_color_while_the_film_is_made(self) -> None:
        self.cfg["faces"] = ["", "", "pair", "", ""]
        self.gate.apply()
        self.until(lambda: 2 in self.clock.shown)
        blue = self.clock.shown[2]
        self.cfg["color"] = "Red"
        self.gate.apply()
        self.until(lambda: self.clock.shown[2] != blue)
        self.until(lambda: 2 in self.clock.films and self.clock.written)
        painter = Painter()
        while not painter.film("pair", "Red", "tr"):
            pass
        self.assertEqual(self.clock.films[2], painter.film("pair", "Red", "tr"))

    def test_a_screen_can_be_left_alone(self) -> None:
        self.cfg = {**self.cfg, "faces": ["", "disk", "", "", ""], "light": False}
        self.gate.apply()
        self.until(lambda: 1 in self.clock.shown)
        self.assertEqual(list(self.clock.shown), [1])
        self.assertFalse({"Channel/SetIndex", "Channel/SetRGBInfo"} & set(self.clock.commands()))

    def test_it_comes_back(self) -> None:
        self.clock.deaf = True
        self.gate.apply()
        with self.assertLogs("qbot.divoom", "WARNING"):
            self.until(lambda: self.gate.ok is False)
        self.assertEqual(self.gate.error, "unreachable")
        self.clock.deaf = False
        self.until(lambda: self.gate.ok is True and len(self.clock.shown) == 5)

    def test_a_restarted_clock_gets_everything_again(self) -> None:
        with mock.patch.object(service, "CHECK_SEC", 0.0):
            self.gate.apply()
            self.until(lambda: len(self.clock.shown) == 5 and self.gate.ok)
            self.clock.shown.clear()
            self.clock.number = 0
            self.until(lambda: len(self.clock.shown) == 5)

    def test_wrong_figures_do_not_end_it(self) -> None:
        good = self.gate._collect
        self.gate._collect = lambda kind, when: good(kind, when) if kind != "disk" else {}["gone"]
        with self.assertLogs("qbot.divoom", "ERROR") as told:
            self.gate.apply()
            self.until(lambda: self.gate.ok is True and len(self.clock.shown) == 5)
            time.sleep(1.2)
        self.assertEqual(len(told.output), 1, "said once, and the other screens go on")
        empty = self.clock.shown[1]
        self.gate._collect = good
        self.until(lambda: self.clock.shown[1] != empty)

    def test_a_mistake_in_the_drawing_is_told(self) -> None:
        with mock.patch.object(Painter, "picture", side_effect=RuntimeError("x")), self.assertLogs("qbot.divoom", "ERROR"):
            self.gate.apply()
            self.until(lambda: self.gate.error == "failed")
        self.until(lambda: self.gate.ok is True)


class FakeFrame(ThreadingHTTPServer):
    """As strict as the description of the Times Frame: two parts with their own lengths, and no face that it does not know."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.face, self.shown, self.background, self.known = {}, 523, b"", False   # type: ignore[var-annotated]
        super().__init__(("127.0.0.1", 0), _FrameHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def take(self, path: str, kind: str, raw: bytes) -> dict[str, Any]:
        picture = b""
        if path != "/divoom_api":
            mark = kind.split("boundary=")[1].encode()
            parts = []
            at = 0
            for _ in range(2):
                start = raw.index(b"--" + mark + b"\r\n", at)
                head, _sep, _rest = raw[start:].partition(b"\r\n\r\n")
                size = int(re.search(rb"Content-Length: (\d+)", head)[1])   # type: ignore[index]
                at = start + len(head) + 4
                parts.append((head, raw[at:at + size]))
                at += size
            assert raw[at:] == b"\r\n--" + mark + b"--\r\n", "closed as it has to be"
            assert b'name="json"; filename="cmd.json"' in parts[0][0]
            raw, picture = parts[0][1], parts[1][1]
        body = json.loads(raw)
        self.seen.append((path, body))
        command = body["Command"]
        if command == "Device/GetLocalClockInfo":
            if body.get("UseCurrentDisplayClock"):
                return {"ReturnCode": 0, "ClockId": self.shown, "ItemList": [{}]}
            return {"ReturnCode": 0, "ClockId": 60000, "ItemList": [{}]} if self.known else {"ReturnCode": 1, "ReturnMessage": "clock not found"}
        wanted = {"/create_local_clock": "Device/CreateLocalClock", "/patch_local_clock": "Device/PatchLocalClockInfo", "/replace_clock_dial_bg": "Device/ReplaceClockDialBgFile"}
        if path in wanted:
            if command != wanted[path] or (path == "/create_local_clock") is self.known:
                return {"ReturnCode": 2, "ReturnMessage": "wrong order"}
            self.known, self.background = True, picture
            self.face = body if "ItemList" in body else self.face
        if command == "Channel/SetClockSelectId":
            self.shown = body["ClockId"]
        return {"ReturnCode": 0, "ReturnMessage": "OK"}


class _FrameHandler(BaseHTTPRequestHandler):
    server: FakeFrame

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        out = json.dumps(self.server.take(self.path, self.headers["Content-Type"], self.rfile.read(int(self.headers["Content-Length"])))).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class FrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frame = FakeFrame()
        self.addCleanup(self.frame.server_close)
        self.addCleanup(self.frame.shutdown)
        for where, name, value in ((loop, "good_address", bool), (frame_device, "PORT", self.frame.server_address[1])):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.cfg: dict[str, Any] = {"ip": "127.0.0.1", "token": "", "color": "Green", "follow": True, **NIGHT}
        self.on, self.stop, self.data = True, threading.Event(), {k: dict(v) for k, v in FIGURES.items()}
        self.loop = FrameLoop(lambda: self.cfg, lambda: self.on, lambda kind, _when: dict(self.data[kind]), lambda: "tr", self.stop, lambda k, v: self.cfg.update({k: v}))
        self.addCleanup(self._end)

    def _end(self) -> None:
        self.stop.set()
        thread = self.loop._thread
        self.loop._wake.set()
        if thread is not None:
            thread.join(5)

    def until(self, check: Any) -> None:
        end = time.monotonic() + 15
        while not check():
            self.assertLess(time.monotonic(), end, [c["Command"] for _p, c in self.frame.seen[-5:]])
            time.sleep(0.02)

    def test_the_sheet(self) -> None:
        sheet = Sheet()
        for color, lang in (("Green", "tr"), ("#e6288c", "en")):
            for data in (FIGURES, {}, {k: {"ok": False} for k in FIGURES}, {"event": {"head": "Ş" * 300, "body": "x" * 300, "crit": True}, "torrent": {"top": {"n": "", "p": 2, "e": 0}, "counts": {"err": 5}},
                         "disk": {"disks": [{"label": "x" * 90, "total": 1, "used": 1, "free": 1}] * 9}, "system": {"temp": 99, "ram": 1}, "speed": {"dl": 9e12, "past": [5] * 500, "past_up": [None] * 80}}):
                picture = sheet.picture(data, color, lang)
                self.assertEqual(picture[picture.index(b"\xff\xc0") + 5:][:4], HIGH.to_bytes(2, "big") + WIDE.to_bytes(2, "big"))
                self.assertLess(len(picture), 500_000)

    def test_a_face_is_made_shown_renewed_and_left(self) -> None:
        self.loop.apply()
        self.until(lambda: self.loop.ok)
        self.assertEqual(self.frame.shown, 60000)
        self.assertTrue(self.frame.background.startswith(b"\xff\xd8"))
        item = self.frame.face["ItemList"][0]
        self.assertEqual((item["disp"], item["font"], item["color_1"], self.frame.face["ItemIdList"]), (4, 110, "#8cf096", ["time_main"]))
        self.assertFalse([b for _p, b in self.frame.seen if "LocalToken" in b], "no token given, none sent")
        first = self.frame.background
        self.cfg = {**self.cfg, "color": "Red"}
        self.loop.apply()
        self.until(lambda: self.frame.background != first)
        self.assertEqual(self.frame.face["ItemList"][0]["color_1"], "#ff968c")
        red, self.data["system"]["temp"] = self.frame.background, 71
        self.loop.apply()
        self.until(lambda: self.frame.background != red)
        self.assertEqual(self.frame.seen[-1][0], "/replace_clock_dial_bg")
        self.assertEqual(self.loop.picture(), self.frame.background)
        self.on = False
        self.loop.apply()
        self.until(lambda: self.loop._thread is None)
        self.assertEqual((self.frame.shown, self.loop.picture()), (523, b""), "the face from before is back")

    def test_off_and_after_a_power_cut(self) -> None:
        def switched() -> list[int]:
            return [b["OnOff"] for _p, b in self.frame.seen if b["Command"] == "Channel/OnOffScreen"]
        self.cfg["wake"] = False
        with mock.patch("core.divoom.times_frame.service._just_booted", return_value=True):
            self.loop.apply()
            self.until(lambda: switched() == [0] and self.loop.ok)
        self.assertIs(self.cfg["power"], False)
        self.assertEqual(self.frame.background, b"", "no picture for a dark screen")
        self.cfg["power"] = True
        self.loop.apply()
        self.until(lambda: switched() == [0, 1] and self.frame.background)

    def test_problems_have_names(self) -> None:
        with mock.patch.object(self.frame, "take", return_value={"ReturnCode": 12, "ReturnMessage": "LocalToken error"}), self.assertRaisesRegex(link.DivoomError, "token"):
            frame_device.Frame("127.0.0.1", "5").open(b"x", "#ffffff")
        with mock.patch.object(frame_device, "PORT", 1), self.assertRaisesRegex(link.DivoomError, "unreachable"):
            frame_device.Frame("127.0.0.1", "5").show(b"x")


class HalfDayTests(unittest.TestCase):
    def test_ten_minutes_and_the_hour_in_their_place(self) -> None:
        kept: dict[str, Any] = {}
        store = mock.Mock(get=kept.get, set=kept.__setitem__)
        start = 1_800_000_000 // 3600 * 3600
        history = SpeedHistory(store)
        for minute in range(0, 13 * 60):
            history.add(minute, 1, now=start + minute * 60)
        down, up = history.half_day(now=start + 13 * 3600 - 1)
        self.assertEqual((len(down), down[0], down[-1], set(up)), (72, 64.5, 774.5, {1.0}))
        self.assertEqual(len(history._tens), 72)
        again = SpeedHistory(store)   # the last hour was not written yet; what was written is there
        self.assertEqual(again.half_day(now=start + 12 * 3600)[0][-7:-1], down[-12:-6])
        again._tens.clear()
        self.assertEqual(len(set(again.half_day(now=start + 12 * 3600)[0][-7:-1])), 1, "one value for the whole hour")
        self.assertEqual(SpeedHistory().half_day(), ([0.0] * 72, [0.0] * 72))


class PageTests(quiet(test_miniapp.MiniAppTests)):  # type: ignore[misc]
    def setUp(self) -> None:
        super().setUp()
        self.token = self.login()
        started = mock.patch.object(loop.Loop, "apply")
        self.applied = started.start()
        self.addCleanup(started.stop)

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return dict(data)

    def test_settings(self) -> None:
        self.assertFalse(self.ok("timesgate")["on"])
        self.assertFalse(self.applied.called, "off: not even loaded")
        self.ok("extras", {"gate": True})
        self.assertEqual(self.applied.call_count, 1)
        out = self.ok("timesgate", {"ip": "192.168.1.26", "token": "424242"})
        self.assertEqual((out["ip"], out["token"], out["on"]), ("192.168.1.26", True, True))
        self.assertNotIn("424242", json.dumps(self.ok("timesgate")))
        self.assertEqual(self.ok("timesgate", {"color": "Gold", "faces": ["disk", "", "pair", "time", "queue"], "wolf_sec": 20, "night": True, "night_to": "06:30", "light": False, "bright": 25, "follow": False})["color"], "Gold")
        for bad in ({"ip": "8.8.8.8"}, {"ip": "http://x"}, {"token": "12a"}, {"token": 5}, {"faces": ["speed"]}, {"faces": ["x"] * 5}, {"faces": [[]] * 5}, {"wolf_sec": 4}, {"time_sec": True}, {"early": 61}, {"early": -61}, {"seconds": 1}, {"digits": 5}, {"night_from": "24:00"}, {"night_bright": -1}, {"off": True}, {"power": 1}, {"color": "Pink"}, {"bright": 0}, {"bright": True}, {"x": 1}):
            self.assertEqual(self.api("timesgate", bad, self.token)[0], 400, bad)

    def test_the_color_of_the_desktop(self) -> None:
        theme = "#1b80cb,#7dc8ff,#b9ffff,#ffbe5a"
        self.assertEqual(self.ok("gatecolor", {"color": theme}), {"used": False}, "off")
        self.ok("extras", {"gate": True})
        calls = self.applied.call_count
        for _ in range(2):
            self.assertEqual(self.ok("gatecolor", {"color": theme}), {"used": True})
        self.assertEqual(self.applied.call_count, calls + 1, "the same colour again changes nothing")
        self.assertEqual(self.ok("timesgate")["color"], theme)
        self.assertEqual(self.api("gatecolor", {"color": "x"}, self.token)[0], 400)
        self.assertIs(self.ok("timesgate", {"color": theme})["follow"], False, "a colour chosen by hand stays")
        self.assertEqual(self.ok("gatecolor", {"color": "Red"}), {"used": False})
        self.assertEqual(self.ok("timesgate")["color"], theme)

    def test_times_frame_has_settings_of_its_own(self) -> None:
        self.ok("extras", {"frame": True})
        self.assertEqual(list(self.router._divoom), ["frame"], "nothing of the Times Gate is loaded")
        out = self.ok("timesframe", {"ip": "192.168.1.27", "token": "77", "color": "Gold"})
        self.assertEqual((out["ip"], out["token"], out["follow"], out["img"], self.ok("timesgate")["ip"]), ("192.168.1.27", True, False, None, ""))
        self.assertEqual(self.api("timesframe", {"faces": []}, self.token)[0], 400)
        self.assertEqual(self.api("timesframe", {"ip": "1.1.1.1"}, self.token)[0], 400)
        self.ok("extras", {"gate": True})
        self.ok("timesframe", {"follow": True})
        self.assertEqual(self.ok("gatecolor", {"color": "Red"}), {"used": True})
        self.assertEqual([self.ok(n)["color"] for n in ("timesgate", "timesframe")], ["Red", "Red"], "the desktop colours both")
        with mock.patch.object(FrameLoop, "picture", return_value=b"jpeg"):
            self.assertEqual((self.ok("timesframe")["img"], self.api("timesframe?img=1", None, self.token)[1]["img"]), (None, base64.b64encode(b"jpeg").decode()))

    def test_figures_of_every_screen(self) -> None:
        self.ok("extras", {"gate": True})
        gate, painter = self.router._divoom["gate"], Painter()
        with mock.patch.object(self.router, "_automation", mock.Mock(speed_history=SpeedHistory())):
            self.assertEqual(len(gate._collect("event", 0)["past"]), 72)
        found: dict[str, Any] = {kind: gate._collect(kind, time.time()) for kind in DRAWN if kind != "wolf"}
        for kind in DRAWN:
            self.assertTrue(painter.picture(kind, found.get(kind, {}), "Blue", "tr"), kind)
        self.assertEqual(sum(found["torrent"]["counts"].values()), len(self.router._qbt.get_torrents()))
        self.assertRegex(found["clock"]["clock"], r"^\d\d:\d\d$")
        self.assertGreater(found["system"]["ram"], 0)
        with mock.patch.object(self.router._qbt, "get_transfer_info", side_effect=OSError("gone")):
            gate._collect.__self__._forget()
            self.assertIs(gate._collect("speed", 0)["ok"], False)

    def test_figures_of_the_other_screens(self) -> None:
        self.ok("extras", {"gate": True, "shows": True})
        collect, now = self.router._divoom["gate"]._collect, int(time.time())
        rows = [{"hash": f"{i:040x}", "name": f"T{i}", "state": "downloading" if i < 2 else "stalledUP", "dlspeed": i * 9 * MB, "upspeed": MB, "progress": i / 10, "eta": 125, "size": 7,
                 "completion_on": now - i * 60 if i > 1 else -1} for i in range(6)]
        mini = collect.__self__
        from datetime import date, timedelta
        show = {"id": "a", "t": "Silo", "i": {"t": "Silo", "next": {"s": 3, "e": 5, "day": (date.today() + timedelta(days=1)).isoformat()}}}
        auto = mock.Mock(speed_history=SpeedHistory())
        auto.traffic.enabled, auto.wan.outage_since.return_value, auto.wan.stats.return_value = True, 5.0, (3, 60.0)
        auto.traffic.summary.return_value = {"today": [5e10, 1e9, 0, 0], "month": [9e11, 2e10, 0, 0], "chart": [("01.01", 10**9, 10**8)] * 7}
        pc = mock.Mock(configured=lambda: True, is_online=lambda max_age: True)
        tests = [{"when": "2020-05-04 12:30", "down": 94.3, "up": 23.0, "ping": 9}]
        with mock.patch.object(mini, "_torrents", return_value=rows), mock.patch.object(mini, "_shows", return_value={"list": [show, {"t": "x", "i": None}]}), \
                mock.patch.object(self.router, "_automation", auto), mock.patch.object(self.router, "_pc_list", return_value=[pc]), mock.patch.object(self.router, "_pc_name", return_value="Ev"), \
                mock.patch.object(self.router, "_speedtest_history", return_value=tests):
            self.assertEqual([r["n"] for r in collect("queue", 0)["rows"]], ["T1", "T0"])
            self.assertEqual([r["n"] for r in collect("recent", 0)["rows"]], ["T2", "T3", "T4"])
            self.assertEqual(len(collect("traffic", 0)["week"]), 7)
            self.assertEqual((collect("net", 0)["cut"], collect("net", 0)["test"]["at"]), (True, "04.05"))
            self.assertEqual(collect("pcs", 0), {"rows": [{"n": "Ev", "on": True}]})
            self.assertEqual(collect("shows", 0), {"rows": [{"n": "Silo", "s": 3, "e": 5, "in": 1}]})
            self.assertEqual((collect("alert", 0)["done"], collect("alert", 0)["cut"]), (now - 120, True))
            rows[:2] = []
            self.assertEqual((collect("torrent", 0)["top"], collect("torrent", 0)["last"]["n"]), (None, "T2"))
        self.ok("extras", {"shows": False})
        self.assertEqual(collect("shows", 0), {"rows": []})
        self.assertEqual(self.ok("timesgate")["desk"], None)
        self.ok("gatecolor", {"color": "Red"})
        self.assertEqual(self.ok("timesgate")["desk"], 0)

class AccountTests(test_webui.WebUiBase):
    def test_it_is_the_owners(self) -> None:
        self.store.add("Can", "baska-parola", sections=["sys", "set"])
        self.store.add("Ece", "baska-parola", sections=["files"])
        self.ui.sync()
        can, ece = self.enter("Can", "baska-parola"), self.enter("Ece", "baska-parola")
        self.assertEqual([self.api(n, b, can)[0] for n in ("timesgate", "timesframe") for b in (None, {"color": "Red"})], [403] * 4)
        self.assertEqual(self.api("gatecolor", {"color": "Red"}, can)[0], 200, "TDRainmeter may use an account that sees the system")
        self.assertEqual(self.api("gatecolor", {"color": "Red"}, ece)[0], 403)


class RepoTests(unittest.TestCase):
    def test_the_page_knows_every_screen_and_color(self) -> None:
        from pathlib import Path
        page = (Path(__file__).resolve().parent.parent / "webapp" / "js" / "divoom.js").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"(\w+):T\(", page.split("const GTK={")[1].split("}")[0])), set(KINDS))
        self.assertEqual(set(re.findall(r"(\w+):\['#", page)), set(THEMES))


if __name__ == "__main__":
    unittest.main()
