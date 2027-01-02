"""What the title of a torrent says about a series, and which of several torrents is the best one."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_EPISODE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})(?!\d)|(?<![\dx])(\d{1,2})x(\d{2,3})(?![\dx])", re.I)
_RANGE = re.compile(r"s\d{1,2}[ ._-]*e\d{1,3}[ ._]*(?:-|e|~|to)[ ._]*e?\d{1,3}(?!\d)", re.I)
_QUALITY = re.compile(r"(?<!\d)(2160|1080|720|480)[pi]|(?<![a-z0-9])(4k|uhd)(?![a-z0-9])", re.I)
_POOR = re.compile(r"(?<![a-z0-9])(cam|camrip|hdcam|ts|hdts|telesync|telecine|screener|scr|workprint)(?![a-z0-9])", re.I)

Episode = tuple[int, int]


def plain(text: str) -> str:
    """Lower case letters and digits with single spaces; accents and dots do not matter."""
    flat = unicodedata.normalize("NFKD", text.replace("ı", "i").replace("İ", "i"))
    flat = "".join(c for c in flat if not unicodedata.combining(c)).lower()
    return re.sub(r"[^\w]+|_+", " ", re.sub(r"['’`]", "", flat)).strip()


def episode_of(title: str) -> Episode | None:
    """(season, episode); None for whole seasons, several episodes in one, and everything else."""
    if _RANGE.search(title):
        return None
    m = _EPISODE.search(title)
    if m is None:
        return None
    return int(m[1] or m[3]), int(m[2] or m[4])


def quality_of(title: str) -> str:
    m = _QUALITY.search(title)
    return "" if m is None else "2160p" if m[2] else f"{m[1]}p"


def is_show(title: str, name: str) -> bool:
    """The title begins with the name of the series, followed by a year, a country or the episode itself."""
    have, want = plain(title), plain(name)
    if not want or not (have + " ").startswith(want + " "):
        return False
    rest = have[len(want):].strip()
    return re.match(r"(?:(?:19|20)\d\d |us |uk |tr )*(?:s\d{1,2} ?e\d|s\d{1,2}(?: |$)|\d{1,2}x\d|season )", rest + " ") is not None


def best(results: list[dict[str, Any]], show: dict[str, Any], wanted: Episode) -> dict[str, Any] | None:
    """The torrent to take for one episode: right quality, not too big, enough seeds, then the most seeds."""
    good = []
    for r in results:
        title, seeds, size = str(r.get("title") or ""), int(r.get("seeders") or 0), int(r.get("size") or 0)
        if not (r.get("magnet") or r.get("link")) or episode_of(title) != wanted or not is_show(title, show["name"]) or _POOR.search(title):
            continue
        if show["q"] and quality_of(title) != show["q"] or seeds < show["seeds"] or show["max"] and (not size or size > show["max"] * 1024 ** 3):
            continue
        good.append(r)
    return max(good, key=lambda r: (int(r.get("seeders") or 0), -int(r.get("size") or 0)), default=None)


def newest(results: list[dict[str, Any]], name: str) -> Episode:
    """The newest episode there is of a series, (0, 0) when none was found."""
    return max((e for r in results if is_show(str(r.get("title") or ""), name) and (e := episode_of(str(r.get("title") or "")))), default=(0, 0))
