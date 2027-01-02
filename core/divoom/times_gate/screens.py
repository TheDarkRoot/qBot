"""What stands on the five screens. Every screen is drawn from a few plain values, so that it can be tested alone."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from core.divoom.gif import Film
from core.divoom.jpeg import Encoder, padded
from core.divoom.look import ALARM, FULL_AT, WORDS, Theme, amount, capitals, colors_of, percent, rate, shorter, span, title
from core.divoom.paint import Art, Canvas, Color, mix
from core.divoom.times_gate.more import MORE, More
from core.divoom.times_gate.wolf import FRAMES, SPEED, Wolf

DRAWN = ("speed", "torrent", "disk", "wolf", "system", "event", "clock", *MORE)   # there is a picture of its own for each
MOVING = ("wolf", "wolf_only", "time", "pair")   # all are drawn as "wolf": both in turns, only the wolf, only the time, both at once
KINDS = (*DRAWN, "wolf_only", "time", "pair")    # what a screen can be set to
LEAST, MOST = 5300, 6500   # bytes of a picture that the clock takes without a loading sign


class Painter(More):
    """Makes the finished pictures. What does not change on a screen is drawn once for each theme."""

    def __init__(self) -> None:
        self._art = Art(Path(__file__).with_name("art.bin"))
        self._encoders = [Encoder(q, keep=9000) for q in (82, 70, 56)]
        self._look: tuple[str, str] = ("", "")
        self._base: dict[str, Canvas] = {}
        self._wolf = Wolf()
        self._wolves: dict[str, tuple[str, bytes]] = {}   # the wolf and the time at rest, and which time it is
        self._films: dict[str, Film | bytes] = {}         # the same in motion: under way, or finished

    def film(self, face: str, color: str, lang: str) -> bytes:
        """The moving picture under `face` (wolf, time or pair) as a file. It takes a while, so every call makes only one of
        its pictures; until all are there this gives nothing."""
        self._dress(color, lang)
        made = self._films.get(face, b"")
        if isinstance(made, bytes) and made:
            return made
        film = made if isinstance(made, Film) else Film(SPEED)
        data: dict[str, Any] = {"wolf": {}, "time": {"bare": True}, "pair": {"pair": True}}[face]
        film.add(*self.canvas("wolf", data, color, lang, len(film)).planes())
        self._films[face] = film if len(film) < FRAMES else film.made()
        return b""

    def picture(self, kind: str, data: dict[str, Any], color: str, lang: str) -> bytes:
        if kind != "wolf":
            return self._finish(self.canvas(kind, data, color, lang))
        self._dress(color, lang)
        text = str(data.get("clock") or "") + str(data.get("sec") or "")
        way = "pair" if data.get("pair") else "time" if text else ""
        if self._wolves.get(way, ("?", b""))[0] != text:   # of each way only the last one is kept
            self._wolves[way] = text, self._finish(self.canvas(kind, data, color, lang))
        return self._wolves[way][1]

    def _dress(self, color: str, lang: str) -> str:
        """In another colour or language nothing that is kept can be used again."""
        lang = "tr" if lang == "tr" else "en"
        if self._look != (color, lang):
            self._look, self._base, self._wolves, self._films = (color, lang), {}, {}, {}
        return lang

    def _finish(self, canvas: Canvas) -> bytes:
        made = b""
        for encoder in self._encoders:
            made = encoder.encode(*canvas.planes())
            if len(made) <= MOST:
                break
        return padded(made, LEAST)

    def canvas(self, kind: str, data: dict[str, Any], color: str, lang: str, part: int = 0) -> Canvas:
        lang = self._dress(color, lang)
        theme = colors_of(color)
        pair = bool(data.get("pair"))
        name = "time" if kind == "wolf" and data.get("clock") and not pair else kind
        base = self._base.get(name)
        if base is None:
            base = self._base[name] = self._frame(theme)
            if kind == "wolf":
                self._wolf.still(base, theme)
                if name == "time":
                    self._wolf.around(base, theme)
            else:
                base.stamp("head", theme[0])
                base.write(WORDS[lang][kind], 10, 16, "10", theme[2])
                getattr(self, f"_still_{kind}")(base, theme, WORDS[lang])
        canvas = base.copy()
        if kind == "wolf":
            text = str(data.get("clock") or "")
            if pair:
                self._wolf.pair(canvas, theme, part)
                self._wolf.under(canvas, theme, ":".join(filter(None, (text, str(data.get("sec") or "")))))
            elif data.get("bare"):
                self._wolf.rings(canvas, theme, part)
            elif text:
                self._wolf.clock(canvas, theme, text, str(data.get("sec") or ""))
            else:
                self._wolf.wolf(canvas, theme, part)
            return canvas
        canvas.stamp("node", theme[1] if data.get("ok", True) else ALARM)
        getattr(self, f"_{kind}")(canvas, data, theme, lang)
        return canvas

    def _frame(self, theme: Theme) -> Canvas:
        weight, y, small, cb, cr = self._art.frame()
        r, g, b = theme[0]
        light = .299 * r + .587 * g + .114 * b
        tables = [bytes(max(0, min(255, round(w * v / 255 + 64))) for w in range(256)) for v in (light, (b - light) * .564, (r - light) * .713)]

        def add(plane: bytes, weights: bytes, table: bytes) -> bytes:
            return bytes([max(0, min(255, p + w - 64)) for p, w in zip(plane, weights.translate(table), strict=True)])
        table_y = bytes(min(255, round(w * light / 255)) for w in range(256))
        bright = bytes([min(255, p + w) for p, w in zip(y, weight.translate(table_y), strict=True)])
        return Canvas(self._art, (bright, add(cb, small, tables[1]), add(cr, small, tables[2])))

    @staticmethod
    def _soft(theme: Theme) -> Color:
        return mix(theme[1], theme[2], .45)

    @staticmethod
    def _bar(c: Canvas, x: int, y: int, share: float, theme: Theme, *, big: bool = False, alarm: bool = False) -> None:
        name, step, count = ("seg6", 6, 18) if big else ("seg5", 5, 22)
        on = min(count, max(1 if share > 0 else 0, round(share * count)))
        for i in range(count):
            dx, dy = x + i * step - 20, y - 20
            if i < on:
                c.stamp(name, ALARM if alarm else mix(theme[0], theme[2], i / count), dx, dy)
            else:
                c.stamp(name, theme[0], dx, dy, .24)

    # ---- speed ----

    def _still_speed(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        c.stamp("arc", t[0], share=.26)
        c.stamp("tick", t[0])
        c.stamp("tick5", t[1])

    def _speed(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        down, up = float(d.get("dl") or 0), float(d.get("ul") or 0)
        past, past_up = [float(v or 0) for v in d.get("day") or []], [float(v or 0) for v in d.get("day_up") or []]
        top, top_up = max([down, 1048576, *past]), max([up, 262144, *past_up])
        if down > 0:
            c.arc("arc", (64, 63), max(.02, down / top), lambda h: mix(t[0], t[2], h))
        if up > 0:
            c.arc("arc2", (64, 63), max(.02, up / top_up), lambda h: t[3])
        number, unit = rate(down)
        c.write(number, 64, 69, "20", t[2], "m")
        c.write(unit, 64, 79, "8", self._soft(t), "m")
        number, unit = rate(up)
        text = number + ("K" if unit[0] == "K" else "")
        c.write(text, 120, 99, "10", t[3], "r")
        c.stamp("up", t[3], round(120 - c.width(text, "10")) - 103)
        self._graph(c, past, top, t[1], 19, fill=True)
        self._graph(c, past_up, top, t[3], 19)

    @staticmethod
    def _graph(c: Canvas, values: list[float], top: float, color: Color, height: float, *, fill: bool = False) -> None:
        """A line over the whole width that stands on the lower edge; `top` reaches up to `height`."""
        if len(values) < 2:
            return
        left, width, floor = 9, 110, 119.0
        heights = []
        for x in range(width + 1):
            at = x / width * (len(values) - 1)
            i = min(len(values) - 2, int(at))
            heights.append(floor - (values[i] + (values[i + 1] - values[i]) * (at - i)) / top * height)
        for x in range(width):
            a, b = heights[x], heights[x + 1]
            middle, slope = (a + b) / 2, math.hypot(1, b - a)
            if fill:
                first = math.ceil(middle)
                for y in range(first, int(floor)):
                    c.dot(left + x, y, color, .55 - .4 * (y - middle) / (floor - middle + .01))
            reach = .8 * slope + .5
            for y in range(math.floor(middle - reach), math.ceil(middle + reach) + 1):
                if y < floor:
                    c.dot(left + x, y, color, min(1.0, max(0.0, .8 + .5 - abs(y + .5 - middle) / slope)))

    # ---- torrents ----

    def _still_torrent(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        c.rect(9, 96, 110, 1, t[0], .6)
        for x, key in ((27, "down"), (64, "seed"), (101, "err")):
            c.write(w[key], x, 118, "8", self._soft(t), "m")

    def _torrent(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        w, top, counts = WORDS[lang], d.get("top"), d.get("counts") or {}
        for x, key in ((27, "down"), (64, "seed"), (101, "err")):
            n = int(counts.get(key) or 0)
            c.write(str(min(n, 9999)), x, 108, "12", ALARM if key == "err" and n else t[2], "m")
        if not d.get("ok", True) or not top:
            last = d.get("last") or {}
            if not d.get("ok", True) or not last:
                c.write(w["idle" if d.get("ok", True) else "off"], 64, 56, "10", self._soft(t), "m")
                self._bar(c, 9, 66, 0, t, big=True)
                return
            c.write(w["done"], 10, 34, "8", t[3])
            c.write(str(last.get("at") or ""), 119, 34, "8", self._soft(t), "r")
            self._lines(c, title(str(last.get("n") or ""), lang), 10, 49, t[2])
            number, unit = rate(float(d.get("ul") or 0))
            c.stamp("up", t[3], -86, -9)
            c.write(f"{number} {unit}", 23, 90, "10", t[3])
            return
        share, eta = float(top.get("p") or 0), float(top.get("e") or 0)
        text = percent(share, lang)
        c.write(text, 9, 57, "33" if c.width(text, "33") <= 68 else "20", t[2])
        if 0 < eta < 8640000:
            c.write(span(eta, lang), 119, 41, "10", t[2], "r")
            c.write(w["left"], 119, 55, "8", self._soft(t), "r")
        else:
            number, unit = rate(float(top.get("d") or 0))
            c.write(number, 119, 41, "10", t[2], "r")
            c.write(unit, 119, 55, "8", self._soft(t), "r")
        self._bar(c, 9, 66, share, t, big=True)
        c.write(c.fit(title(str(top.get("n") or ""), lang), "10", 110), 9, 90, "10", t[2])

    # ---- disks ----

    def _still_disk(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        return None

    def _disk(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        for i, disk in enumerate((d.get("disks") or [])[:3]):
            y, total = 26 + i * 32, float(disk.get("total") or 0)
            share = float(disk.get("used") or 0) / total if total else 0.0
            full = share * 100 >= FULL_AT
            c.write(c.fit(capitals(str(disk.get("label") or ""), lang), "9", 74), 10, y + 10, "9", self._soft(t))
            c.write(percent(share, lang), 119, y + 10, "13", ALARM if full else t[2], "r")
            self._bar(c, 9, y + 14, share, t, alarm=full)
            c.write(WORDS[lang]["free"], 10, y + 29, "8", self._soft(t))
            c.write(amount(float(disk.get("free") or 0)), 119, y + 29, "8", t[2], "r")

    # ---- system ----

    def _still_system(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        for dx, key in ((0, "heat"), (60, "ram")):
            c.stamp("sarc", t[0], dx, share=.26)
            c.stamp("stick", t[0], dx)
            c.stamp("stick5", t[1], dx)
            if key != "heat":   # devices without a sensor show how busy the processor is instead
                c.write(w[key], 34 + dx, 80, "8", self._soft(t), "m")
        for dx, key in ((0, "load"), (58, "up")):
            c.stamp("box", t[0], dx, share=.12)
            c.stamp("boxl", t[0], dx, share=.75)
            c.rect(8 + dx, 116, 18, 2, t[0])
            c.write(w[key], 35 + dx, 113, "8", self._soft(t), "m")

    def _system(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        heat, ram, busy = d.get("temp"), float(d.get("ram") or 0), float(d.get("cpu") or 0)
        c.write(WORDS[lang]["heat" if heat else "cpu"], 34, 80, "8", self._soft(t), "m")
        for dx, share, text, hot in ((0, float(heat) / 100 if heat else busy, f"{round(heat)}°" if heat else percent(busy, lang), float(heat or 0) >= 90),
                                     (60, ram, percent(ram, lang), ram >= .95)):
            if share > 0:
                c.arc("sarc", (34, 55), min(1.0, share), (lambda h: ALARM) if hot else (lambda h: mix(t[0], t[2], h)), dx)
            c.write(text, 34 + dx, 60, "13" if c.width(text, "13") <= 34 else "10", ALARM if hot else t[2], "m")
        c.write(f"{float(d.get('load') or 0):.2f}", 35, 101, "10", t[2], "m")
        c.write(span(float(d.get("uptime") or 0), lang), 93, 101, "10", t[2], "m")

    # ---- the last event and the speed of twelve hours ----

    def _told(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str, top: int) -> None:
        """The last event in two lines under a small heading."""
        c.write(WORDS[lang]["last"], 10, top, "8", t[3])
        if d.get("at"):
            c.write(str(d["at"]), 119, top, "8", self._soft(t), "r")
        head, body = str(d.get("head") or ""), str(d.get("body") or "")
        if not head:
            c.write(WORDS[lang]["none"], 10, top + 15, "9", self._soft(t))
            return
        head = capitals(head, lang)
        if c.width(head, "8") > 110:
            head = shorter(head)
        size = next((s for s in ("10", "9", "8") if c.width(head, s) <= 110), "8")
        c.write(c.fit(head, size, 110), 10, top + 14, size, ALARM if d.get("crit") else t[2])
        if body:
            c.write(c.fit(title(body, lang), "9", 110), 10, top + 26, "9", self._soft(t))

    def _still_event(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        c.rect(9, 63, 110, 1, t[0], .6)
        c.write(w["past"], 10, 74, "8", self._soft(t))
        for share in (1 / 3, 2 / 3, 1):
            for x in range(9, 119, 4):
                c.rect(x, round(119 - 40 * share), 2, 1, t[0], .35)
        for hour in range(13):
            c.rect(min(118, 9 + round(hour * 110 / 12)), 119, 1, 3 if hour % 3 == 0 else 2, t[1] if hour % 3 == 0 else t[0], .8)

    def _event(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        self._told(c, d, t, lang, 32)
        past, past_up = [float(v or 0) for v in d.get("past") or []], [float(v or 0) for v in d.get("past_up") or []]
        top = max([1048576, *past, *past_up])
        number, unit = rate(top)
        c.write(f"{number} {unit}", 119, 74, "8", t[2], "r")
        self._graph(c, past, top, t[1], 40, fill=True)
        self._graph(c, past_up, top, t[3], 40)

    # ---- the time and the last event ----

    def _still_clock(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        c.rect(9, 64, 110, 1, t[0], .6)

    def _clock(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        c.write(str(d.get("clock") or ""), 64, 55, "clock", t[2], "m")
        self._told(c, d, t, lang, 78)
        self._bar(c, 9, 111, 1, t)
