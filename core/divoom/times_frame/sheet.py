"""The one picture of the Times Frame, 800x1280: the wolf above, and below it speed, torrents, disks, system and the last
event. The time is not in the picture: the device writes it itself into the free place under the wolf (see device.py)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.divoom.jpeg import Encoder
from core.divoom.look import ALARM, FULL_AT, WORDS, Theme, amount, capitals, colors_of, percent, rate, span, title
from core.divoom.paint import Art, Canvas, Color, mix

WIDE, HIGH = 800, 1280
MOST = 500_000   # bytes that the device accepts
BLACK: Color = (1, 4, 9)
PARTS = ("speed", "torrent", "disk", "system", "event")


class Sheet:
    def __init__(self) -> None:
        self._art = Art(Path(__file__).with_name("art.bin"))
        self._encoders = [Encoder(q, WIDE, HIGH, 16000) for q in (80, 55)]
        self._look: tuple[str, str] = ("", "")
        self._base: Canvas | None = None

    def picture(self, data: dict[str, dict[str, Any]], color: str, lang: str) -> bytes:
        planes = self.canvas(data, color, lang).planes()
        made = self._encoders[0].encode(*planes)
        return made if len(made) < MOST else self._encoders[1].encode(*planes)

    def canvas(self, data: dict[str, dict[str, Any]], color: str, lang: str) -> Canvas:
        lang = "tr" if lang == "tr" else "en"
        theme = colors_of(color)
        if self._base is None or self._look != (color, lang):
            self._look, self._base = (color, lang), self._still(theme, WORDS[lang])
        canvas = self._base.copy()
        for part in PARTS:
            getattr(self, f"_{part}")(canvas, data.get(part) or {"ok": False}, theme, lang)
        return canvas

    # ---- what stays ----

    def _still(self, t: Theme, w: dict[str, str]) -> Canvas:
        c = Canvas.plain(self._art, WIDE, HIGH, BLACK)
        self._corners(c, t)
        c.stamp("strong", t[0])
        c.stamp("light", mix(t[1], t[2], .4))
        c.stamp("gold", t[3])
        c.stamp("wolfglow", t[0])
        c.shade("wolf", lambda h: mix(t[2], t[1], h * 2) if h < .5 else mix(t[1], t[0], (h - .5) * 1.1))
        c.stamp("eye", (2, 12, 6))
        for x, y, wide, high, name in ((24, 580, 752, 220, "speed"), (24, 814, 752, 170, "torrent"), (24, 998, 368, 158, "disk"),
                                       (408, 998, 368, 158, "system"), (24, 1170, 752, 86, "last")):
            self._panel(c, x, y, wide, high, t)
            c.write(w[name], x + 20, y + 32, "20", t[3] if name == "last" else t[1])
        c.write(w["past"], 756, 680, "20", self._soft(t), "r")
        for i, key in enumerate(("down", "seed", "err")):
            c.write(w[key], 130 + i * 240, 966, "20", self._soft(t))
        for i, key in enumerate(("ram", "load", "up"), 1):
            c.write(w[key], 428, 1062 + i * 27, "20", self._soft(t))
        return c

    @staticmethod
    def _soft(t: Theme) -> Color:
        return mix(t[1], t[2], .45)

    @staticmethod
    def _slope(c: Canvas, x: int, y: int, size: int, way: int, color: Color) -> None:
        """A short line at 45 degrees from (x, y); `way` is 1 to the right and -1 to the left."""
        c.points([(x + way * i + n, y + i, share) for i in range(size + 1) for n, share in ((-1, .5), (0, 1.0), (1, .5))], color)

    def _panel(self, c: Canvas, x: int, y: int, wide: int, high: int, t: Theme) -> None:
        """A box of TDRainmeter: two corners are cut off, and the edge is stronger where it begins."""
        cut, line = 14, mix(BLACK, t[0], .6)
        c.fill(x, y, wide, high, mix(BLACK, t[0], .085))
        c.fill(x, y, wide, 2, line)
        c.fill(x, y + high - 2, wide, 2, line)
        c.fill(x, y, 2, high, line)
        c.fill(x + wide - 2, y, 2, high, line)
        for i in range(0, cut, 2):
            c.fill(x + wide - cut + i, y + i, cut - i, 2, BLACK)
            c.fill(x, y + high - cut + i, i + 2, 2, BLACK)
        self._slope(c, x + wide - cut, y, cut, 1, line)
        self._slope(c, x, y + high - cut - 1, cut, 1, line)
        c.fill(x, y, 90, 4, t[0])
        c.fill(x + wide - 90, y + high - 4, 90, 4, t[0])

    @staticmethod
    def _corners(c: Canvas, t: Theme) -> None:
        for x, y, wide, high in ((8, 8, 130, 4), (8, 8, 4, 130), (662, 8, 130, 4), (788, 8, 4, 130), (8, 1268, 130, 4), (8, 1142, 4, 130),
                                 (662, 1268, 130, 4), (788, 1142, 4, 130)):
            c.fill(x, y, wide, high, t[0])
        for i in range(8):
            c.fill(330 + i * 18, 1266, 12, 4, mix(BLACK, t[0], .5))

    @staticmethod
    def _bar(c: Canvas, x: int, y: int, count: int, high: int, share: float, color: Callable[[float], Color], off: Color) -> None:
        on = min(count, max(1 if share > 0 else 0, round(share * count)))
        for i in range(count):
            c.fill(x + i * 12, y, 8, high, color(i / count) if i < on else off)

    def _bright(self, t: Theme, alarm: bool = False) -> Callable[[float], Color]:
        return (lambda share: ALARM) if alarm else (lambda share: mix(t[0], t[2], share))

    # ---- what changes ----

    def _speed(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        if not d.get("ok", True):
            c.write(WORDS[lang]["off"], 756, 614, "24", ALARM, "r")
        x = 74.0
        for key, mark, color in (("dl", "down", t[2]), ("ul", "up", t[3])):
            number, unit = rate(float(d.get(key) or 0))
            _x, _y, _w, high, _at = self._art.mask(mark)
            c.stamp(mark, color, round(x) - 32, 680 - high - 6)
            c.write(number, x, 680, "44", color)
            x += c.width(number, "44") + 10
            c.write(unit, x, 680, "20", self._soft(t))
            x += c.width(unit, "20") + 76
        past, past_up = [float(v or 0) for v in d.get("past") or []][-72:], [float(v or 0) for v in d.get("past_up") or []][-72:]
        top = max([1048576, *past, *past_up])
        for i, value in enumerate(past):
            high = round(value / top * 44) * 2
            if high:
                c.fill(40 + i * 10, 782 - high, 8, high, mix(t[0], t[2], value / top * .8))
            c.fill(40 + i * 10, 782, 8, 2, mix(BLACK, t[0], .7))
        for i, value in enumerate(past_up):
            if value > 0:
                c.fill(40 + i * 10, 780 - round(value / top * 43) * 2, 8, 2, t[3])

    def _torrent(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        w, top, counts = WORDS[lang], d.get("top"), d.get("counts") or {}
        for i, key in enumerate(("down", "seed", "err")):
            n = int(counts.get(key) or 0)
            c.write(str(min(n, 9999)), 116 + i * 240, 968, "30", ALARM if key == "err" and n else t[2], "r")
        off = mix(BLACK, t[0], .28)
        if not d.get("ok", True) or not top:
            c.write(w["idle" if d.get("ok", True) else "off"], 44, 892, "30", self._soft(t))
            self._bar(c, 44, 906, 59, 20, 0, self._bright(t), off)
            return
        share, eta = float(top.get("p") or 0), float(top.get("e") or 0)
        c.write(percent(share, lang), 756, 868, "44", t[2], "r")
        if 0 < eta < 8640000:
            c.write(f"{span(eta, lang)} {w['left']}", 756 - c.width(percent(share, lang), "44") - 24, 846, "20", self._soft(t), "r")
        c.write(c.fit(title(str(top.get("n") or ""), lang), "24", 540), 44, 892, "24", t[2])
        self._bar(c, 44, 906, 59, 20, share, self._bright(t), off)

    def _disk(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        for i, disk in enumerate((d.get("disks") or [])[:3]):
            y, total = 1048 + i * 36, float(disk.get("total") or 0)
            share = float(disk.get("used") or 0) / total if total else 0.0
            full = share * 100 >= FULL_AT
            free = f"{WORDS[lang]['free']} {amount(float(disk.get('free') or 0))}"
            c.write(c.fit(capitals(str(disk.get("label") or ""), lang), "20", 320 - c.width(free, "20")), 44, y + 16, "20", t[2])
            c.write(free, 376, y + 16, "20", ALARM if full else self._soft(t), "r")
            self._bar(c, 44, y + 22, 27, 6, share, self._bright(t, full), mix(BLACK, t[0], .28))

    def _system(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        heat, ram = d.get("temp"), float(d.get("ram") or 0)
        c.write(WORDS[lang]["heat" if heat else "cpu"], 428, 1062, "20", self._soft(t))
        for i, (text, hot) in enumerate(((f"{round(heat)}°" if heat else percent(float(d.get("cpu") or 0), lang), float(heat or 0) >= 90), (percent(ram, lang), ram >= .95),
                                         (f"{float(d.get('load') or 0):.2f}", False), (span(float(d.get("uptime") or 0), lang), False))):
            c.write(text, 756, 1062 + i * 27, "24", ALARM if hot else t[2], "r")

    def _event(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        if d.get("at"):
            c.write(str(d["at"]), 756, 1202, "20", self._soft(t), "r")
        head, body = capitals(str(d.get("head") or ""), lang), title(str(d.get("body") or ""), lang)
        if not head:
            c.write(WORDS[lang]["none"], 44, 1238, "24", self._soft(t))
            return
        head = c.fit(head, "24", 708)
        c.write(head, 44, 1238, "24", ALARM if d.get("crit") else t[2])
        room = 690 - c.width(head, "24")
        if body and room > 120:
            c.write(c.fit(body, "20", room), 62 + c.width(head, "24"), 1238, "20", self._soft(t))
