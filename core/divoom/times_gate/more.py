"""More to choose from for a small screen: lists of torrents, traffic, the internet, computers, episodes and the date."""

from __future__ import annotations

from typing import Any

from core.divoom.look import ALARM, DAYS, MONTHS, WORDS, Theme, amount, capitals, percent, rate, span, title
from core.divoom.paint import Canvas, Color, mix

MORE = ("queue", "recent", "traffic", "net", "pcs", "shows", "date")


class More:
    """Drawing for these screens. `Painter` brings the two helpers."""

    _soft: Any
    _bar: Any

    @staticmethod
    def _lines(c: Canvas, text: str, x: int, y: int, color: Color, size: str = "10", room: int = 110) -> None:
        """A name on up to two lines, broken between words."""
        first = ""
        words = text.split()
        while words and c.width(f"{first} {words[0]}".strip(), size) <= room:
            first = f"{first} {words.pop(0)}".strip()
        if not first and words:
            first, words = c.fit(words[0], size, room), words[1:]
        c.write(first, x, y, size, color)
        if words:
            c.write(c.fit(" ".join(words), size, room), x, y + 13, size, color)

    def _empty(self, c: Canvas, t: Theme, text: str) -> None:
        c.write(text, 64, 72, "10", self._soft(t), "m")

    def _rows(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = (d.get("rows") or [])[:3]
        if not rows:
            self._empty(c, t, WORDS[lang]["nothing" if d.get("ok", True) else "off"])
        return rows

    def _nothing_still(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        return None

    _still_queue = _still_recent = _still_net = _still_pcs = _still_shows = _still_date = _nothing_still

    def _queue(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        for i, row in enumerate(self._rows(c, d, t, lang)):
            y, share = 26 + i * 32, float(row.get("p") or 0)
            number, unit = rate(float(row.get("d") or 0))
            c.write(c.fit(title(str(row.get("n") or ""), lang), "9", 76), 10, y + 10, "9", self._soft(t))
            c.write(percent(share, lang), 119, y + 10, "10", t[2], "r")
            self._bar(c, 9, y + 14, share, t)
            c.write(f"{number} {unit}", 10, y + 29, "8", self._soft(t))
            if 0 < float(row.get("e") or 0) < 8640000:
                c.write(span(float(row["e"]), lang), 119, y + 29, "8", t[2], "r")

    def _recent(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        for i, row in enumerate(self._rows(c, d, t, lang)):
            y = 26 + i * 32
            if i:
                c.rect(9, y, 110, 1, t[0], .5)
            c.write(c.fit(title(str(row.get("n") or ""), lang), "10", 110), 10, y + 14, "10", t[2])
            c.write(str(row.get("at") or ""), 10, y + 27, "8", t[3])
            c.write(amount(float(row.get("s") or 0)), 119, y + 27, "8", self._soft(t), "r")

    def _still_traffic(self, c: Canvas, t: Theme, w: dict[str, str]) -> None:
        c.write(w["today"], 10, 34, "8", self._soft(t))
        c.write(w["month"], 10, 62, "8", self._soft(t))
        c.rect(9, 80, 110, 1, t[0], .6)

    def _traffic(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        if not d.get("on"):
            self._empty(c, t, WORDS[lang]["measure"])
            return
        for y, key in ((47, "today"), (75, "month")):
            down, up = (d.get(key) or [0, 0])[:2]
            c.write(amount(float(down)), 10, y, "10", t[2])
            c.write(amount(float(up)), 119, y, "10", t[3], "r")
        week = [float(v) for v in d.get("week") or []][-7:]
        top = max([1.0, *week])
        for i, value in enumerate(week):
            high = max(1, round(value / top * 32))
            c.rect(11 + i * 16, 118 - high, 11, high, mix(t[0], t[2], i / 6) if i < 6 else t[2])

    def _net(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        w, cut, test = WORDS[lang], bool(d.get("cut")), d.get("test") or {}
        c.write(w["cut" if cut else "online"], 64, 48, "16", ALARM if cut else t[2], "m")
        c.write(f"{w['days30']}: {int(d.get('count') or 0)} {w['cuts']}", 64, 62, "8", self._soft(t), "m")
        c.rect(9, 69, 110, 1, t[0], .6)
        c.write(w["test"], 10, 82, "8", t[3])
        if not test:
            c.write("--", 119, 82, "8", self._soft(t), "r")
            return
        c.write(str(test.get("at") or ""), 119, 82, "8", self._soft(t), "r")
        c.stamp("down", t[1], -84, 1)
        c.write(f"{float(test.get('down') or 0):.0f}", 24, 101, "13", t[2])
        c.stamp("up", t[3], -24, 1)
        c.write(f"{float(test.get('up') or 0):.0f}", 84, 101, "13", t[3])
        c.write("MBPS", 10, 116, "8", self._soft(t))
        if int(test.get("ping") or -1) >= 0:
            c.write(f"{int(test['ping'])} MS", 119, 116, "8", t[2], "r")

    def _pcs(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        rows = (d.get("rows") or [])[:4]
        if not rows:
            self._empty(c, t, WORDS[lang]["nothing"])
        for i, row in enumerate(rows):
            y, on = 42 + i * 23, bool(row.get("on"))
            c.stamp("dot", t[1] if on else mix((0, 0, 0), t[0], .6), 0, y - 18)
            c.write(c.fit(capitals(str(row.get("n") or ""), lang), "10", 56), 22, y, "10", t[2] if on else self._soft(t))
            c.write(WORDS[lang]["on" if on else "shut"], 119, y, "8", t[3] if on else self._soft(t), "r")
            c.rect(9, y + 6, 110, 1, t[0], .35)

    def _shows(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        w = WORDS[lang]
        for i, row in enumerate(self._rows(c, d, t, lang)):
            y, days = 26 + i * 32, int(row.get("in") or 0)
            if i:
                c.rect(9, y, 110, 1, t[0], .5)
            c.write(c.fit(title(str(row.get("n") or ""), lang), "10", 110), 10, y + 14, "10", t[2])
            c.write(f"S{int(row.get('s') or 0):02d} E{int(row.get('e') or 0):02d}", 10, y + 27, "8", self._soft(t))
            c.write(w["today"] if days <= 0 else w["tomorrow"] if days == 1 else f"{days} {w['d']}", 119, y + 27, "8", t[3], "r")

    def _date(self, c: Canvas, d: dict[str, Any], t: Theme, lang: str) -> None:
        day, month, weekday = int(d.get("mday") or 1), int(d.get("month") or 1), int(d.get("weekday") or 0)
        name = DAYS[lang][weekday]
        c.write(name, 64, 41, "12" if c.width(name, "12") <= 108 else "10", t[3] if weekday > 4 else t[1], "m")
        c.write(str(day), 64, 80, "33", t[2], "m")
        c.write(f"{MONTHS[lang][month - 1]} {int(d.get('year') or 2000)}", 64, 97, "10", t[1], "m")
        for i in range(7):
            c.rect(16 + i * 14, 108, 11, 5, t[2] if i == weekday else t[0], 1.0 if i == weekday else .35)
