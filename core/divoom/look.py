"""The look of TDRainmeter: its colours, the words on the displays, and how names, speeds and sizes are written."""

from __future__ import annotations

import colorsys
import re
import unicodedata
from typing import Any

from core.divoom.paint import Color, mix

Theme = tuple[Color, Color, Color, Color]
THEMES: dict[str, Theme] = {   # accent, line, bright text, second colour: as in TDRainmeter
    "Blue": ((27, 128, 203), (125, 200, 255), (185, 255, 255), (255, 190, 90)),
    "Green": ((25, 201, 38), (140, 240, 150), (200, 255, 210), (255, 225, 110)),
    "Orange": ((228, 120, 31), (255, 200, 130), (255, 255, 190), (110, 205, 255)),
    "Red": ((223, 46, 37), (255, 150, 140), (255, 210, 200), (255, 205, 110)),
    "Purple": ((146, 78, 236), (206, 166, 255), (236, 222, 255), (255, 190, 90)),
    "Cyan": ((18, 200, 212), (130, 240, 246), (200, 255, 255), (255, 190, 90)),
    "Gold": ((222, 172, 44), (255, 222, 130), (255, 246, 200), (110, 205, 255)),
    "White": ((150, 166, 186), (206, 218, 232), (245, 250, 255), (255, 190, 90)),
}
ALARM: Color = (255, 60, 40)
FULL_AT = 90   # per cent of a disk from which it is red
WORDS = {
    "tr": {"speed": "QBOT HIZ", "torrent": "TORRENT", "disk": "DİSK", "system": "SİSTEM", "event": "QBOT", "clock": "QBOT", "left": "KALAN", "down": "İNEN", "seed": "SEED", "err": "HATA",
           "free": "BOŞ", "heat": "SICAK", "cpu": "CPU", "ram": "RAM", "load": "YÜK", "up": "AÇIK", "last": "SON OLAY", "none": "YENİ OLAY YOK", "idle": "İNDİRME YOK", "off": "BAĞLI DEĞİL",
           "past": "12 SAAT", "done": "SON BİTEN", "queue": "İNENLER", "recent": "BİTENLER", "traffic": "TRAFİK", "net": "İNTERNET", "pcs": "BİLGİSAYAR", "shows": "DİZİLER", "date": "TAKVİM",
           "today": "BUGÜN", "tomorrow": "YARIN", "month": "BU AY", "online": "BAĞLI", "cut": "KESİK", "cuts": "KESİNTİ", "days30": "30 GÜN", "test": "HIZ TESTİ", "on": "AÇIK", "shut": "KAPALI",
           "nothing": "LİSTE BOŞ", "measure": "ÖLÇÜM KAPALI", "m": "DK", "h": "SA", "d": "GÜN"},
    "en": {"speed": "QBOT SPEED", "torrent": "TORRENT", "disk": "DISKS", "system": "SYSTEM", "event": "QBOT", "clock": "QBOT", "left": "LEFT", "down": "DOWN", "seed": "SEED", "err": "ERR",
           "free": "FREE", "heat": "TEMP", "cpu": "CPU", "ram": "RAM", "load": "LOAD", "up": "UP", "last": "LAST EVENT", "none": "NOTHING NEW", "idle": "NO DOWNLOAD", "off": "NOT CONNECTED",
           "past": "12 HOURS", "done": "LAST DONE", "queue": "DOWNLOADS", "recent": "FINISHED", "traffic": "TRAFFIC", "net": "INTERNET", "pcs": "COMPUTERS", "shows": "EPISODES", "date": "CALENDAR",
           "today": "TODAY", "tomorrow": "TOMORROW", "month": "THIS MONTH", "online": "ONLINE", "cut": "CUT OFF", "cuts": "OUTAGES", "days30": "30 DAYS", "test": "SPEED TEST", "on": "ON", "shut": "OFF",
           "nothing": "NOTHING HERE", "measure": "NOT MEASURED", "m": "MIN", "h": "H", "d": "D"},
}
DAYS = {"tr": ("PAZARTESİ", "SALI", "ÇARŞAMBA", "PERŞEMBE", "CUMA", "CUMARTESİ", "PAZAR"),
        "en": ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")}
MONTHS = {"tr": ("OCAK", "ŞUBAT", "MART", "NİSAN", "MAYIS", "HAZİRAN", "TEMMUZ", "AĞUSTOS", "EYLÜL", "EKİM", "KASIM", "ARALIK"),
          "en": ("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER")}
_HEX = re.compile(r"#?([0-9a-fA-F]{6})\Z")


def colors_of(value: str) -> Theme:
    """A name of a theme, one colour (#rrggbb) or the four colours of a theme (#rrggbb,#rrggbb,...)."""
    if value in THEMES:
        return THEMES[value]
    found = [_HEX.match(p.strip()) for p in value.split(",")]
    parts: list[Color] = []
    for m in found:
        if m is None:
            return THEMES["Blue"]
        parts.append((int(m[1][:2], 16), int(m[1][2:4], 16), int(m[1][4:], 16)))
    if len(parts) == 4:
        return parts[0], parts[1], parts[2], parts[3]
    accent = parts[0]
    top = max(accent) or 1
    strong: Color = (accent[0] * 255 // top, accent[1] * 255 // top, accent[2] * 255 // top)
    white: Color = (255, 255, 255)
    warm = accent[0] > 200 and accent[1] > 90 and accent[2] < 120
    return accent, mix(strong, white, .45), mix(strong, white, .78), (110, 205, 255) if warm else (255, 190, 90)


def good_color(value: Any) -> bool:
    return isinstance(value, str) and (value in THEMES or value.count(",") in (0, 3) and all(_HEX.match(p.strip()) for p in value.split(",")))


def light_of(accent: Color) -> str:
    """The same colour for the lamps: at full brightness, and a little stronger, because light looks paler than a screen."""
    h, s, _v = colorsys.rgb_to_hsv(*(c / 255 for c in accent))
    r, g, b = colorsys.hsv_to_rgb(h, s / 2 if s < .3 else min(1.0, s * 1.15), 1)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def capitals(text: str, lang: str) -> str:
    """Capital letters that the masks have; accents that they do not have are dropped."""
    if lang == "tr":
        text = text.replace("i", "İ").replace("ı", "I")
    out = []
    for c in text.upper():
        out.append(c if c in "ÇĞİÖŞÜ" else "".join(p for p in unicodedata.normalize("NFKD", c) if ord(p) < 128))
    return re.sub(r"\s+", " ", "".join(out)).strip()


def shorter(text: str) -> str:
    """A heading that is too long for a small screen, with a shorter word for the same."""
    for long, short in (("TAMAMLANDI", "BİTTİ"), ("COMPLETED", "DONE"), ("COMPLETE", "DONE"), ("FINISHED", "DONE")):
        text = text.replace(long, short)
    return text


def title(name: str, lang: str) -> str:
    """The name of a torrent without the dots and underscores between its words."""
    plain = re.sub(r"[\[\]{}_+-]+|\.(?!\d)|(?<!\d)\.", " ", name)
    return capitals(plain, lang)


def percent(share: float, lang: str) -> str:
    number = str(int(min(1.0, max(0.0, share)) * 100 + 1e-9))
    return f"%{number}" if lang == "tr" else f"{number}%"


def rate(speed: float) -> tuple[str, str]:
    mega = speed / 1048576
    if mega >= 99.95:
        return str(round(mega)), "MB/S"
    return (f"{mega:.1f}", "MB/S") if mega >= 1 or speed < 1024 else (str(round(speed / 1024)), "KB/S")


def amount(size: float) -> str:
    for unit in ("MB", "GB", "TB"):
        size /= 1024 if unit != "MB" else 1048576
        if size < 1000 or unit == "TB":
            return f"{size:.0f} {unit}" if size >= 100 else f"{size:.1f} {unit}"
    return ""


def span(seconds: float, lang: str) -> str:
    w = WORDS[lang]
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} {w['m']}"
    return f"{round(seconds / 3600)} {w['h']}" if seconds < 172800 else f"{min(999, int(seconds // 86400))} {w['d']}"
