"""Films and series that lie on the disks, with a picture and a line about each: a list the owner asks for.

The device only reads names and sizes. Pictures and texts come from Wikipedia (films) and TVmaze (series), one question a
second and each only once; the pictures themselves are loaded by the phone or computer that looks at the page.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from core.fileio import atomic_write_text
from core.flows.episodes import episode_of, plain
from core.net import tls

FILE_NAME = "library.json"
AGENT = "qBot (https://github.com/TheDarkRoot/qBot)"
VIDEO = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".ts", ".m4v")
MAX_ITEMS, MAX_DIRS, MAX_ANSWER = 3000, 20_000, 1_500_000
PAUSE_SEC = 1.0
_YEAR = re.compile(r"(?<!\d)((?:19[2-9]|20[0-4])\d)(?!\d)")
_CUT = re.compile(r"(?<![a-z0-9])(2160p|1080[pi]|720p|480p|4k|uhd|bluray|blu-ray|brrip|bdrip|webrip|web-dl|web|hdtv|dvdrip|dvd|hdrip|x264|x265|h\.?26[45]|hevc|xvid|remux|"
                  r"proper|extended|unrated|remastered|multi|dual|dublaj|altyazili|tr|yts|imax|s\d{1,2}[ ._-]*e\d{1,3}|\d{1,2}x\d\d)(?![a-z0-9])", re.I)
_SKIP = re.compile(r"(?<![a-z])(sample|trailer|fragman|extras?|featurettes?)(?![a-z])", re.I)


def ask_json(url: str, timeout: int = 15) -> Any:
    """An answer of one of the two services, None for "not there"."""
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=tls()) as res:
            return json.loads(res.read(MAX_ANSWER + 1))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def title_of(name: str) -> tuple[str, int]:
    """("The Film", 1999) out of "The.Film.1999.1080p.BluRay.x264.mkv"."""
    text = re.sub(r"^\s*[\[(][^\])]*[\])]\s*", "", re.sub(r"[._]+", " ", name))
    years = [m for m in _YEAR.finditer(text) if m.start() > 0]
    cut = _CUT.search(text)
    year = next((m for m in reversed(years) if cut is None or m.start() < cut.start()), years[0] if years else None)
    end = min([len(text)] + ([year.start()] if year else []) + ([cut.start()] if cut and cut.start() > 0 else []))
    return re.sub(r"\s+", " ", text[:end]).strip(" -([{") or text.strip(), int(year[1]) if year else 0


def describe(path: str) -> dict[str, Any]:
    """What a file is, by its name or, when that says nothing, by its folder's."""
    name, folder = os.path.splitext(os.path.basename(path))[0], os.path.basename(os.path.dirname(path))
    ep = episode_of(name)
    if ep is not None:
        title = title_of(name)[0]
        if len(plain(title)) < 2 or episode_of(title) is not None:   # "S01E02.mkv" in "The Series/Season 1"
            season = re.fullmatch(r"(?:s|season|sezon|staffel|saison|temporada|stagione|сезон)[ ._-]*\d+|\d+[ .]*(?:season|sezon|сезон)", folder.strip(), re.I)
            title = title_of(os.path.basename(os.path.dirname(os.path.dirname(path))) if season else folder)[0]
        return {"k": "s", "n": title, "y": 0, "s": ep[0], "e": ep[1]}
    title, year = title_of(name)
    other, other_year = title_of(folder)
    if not year and other_year:
        title, year = other, other_year
    return {"k": "m", "n": title, "y": year}


def film_info(title: str, year: int, lang: str) -> dict[str, str] | None:
    """Picture and a line about a film, from the Wikipedia in the reader's language or the English one."""
    for site in dict.fromkeys((lang, "en")):
        query = urlencode({"action": "query", "format": "json", "generator": "search", "gsrsearch": f"{title} {year or ''} film".replace("  ", " "), "gsrlimit": 5,
                           "prop": "pageimages|description|info", "inprop": "url", "piprop": "thumbnail", "pithumbsize": 300, "pilicense": "any", "redirects": 1})
        data = ask_json(f"https://{site}.wikipedia.org/w/api.php?{query}") or {}
        pages = sorted(((data.get("query") or {}).get("pages") or {}).values(), key=lambda p: int(p.get("index") or 99))
        want = plain(title)
        for page in pages:
            name = plain(re.sub(r"\([^)]*\)", "", str(page.get("title") or "")))
            about = str(page.get("description") or "")
            if name != want and not (len(want) > 6 and name.startswith(want)) or year and _YEAR.search(about) and str(year) not in about:
                continue
            if thumb := (page.get("thumbnail") or {}).get("source"):
                return {"th": str(thumb), "d": about[:200], "w": str(page.get("fullurl") or "")}
        time.sleep(PAUSE_SEC)
    return None


def show_info(name: str) -> dict[str, str] | None:
    data = ask_json("https://api.tvmaze.com/singlesearch/shows?" + urlencode({"q": name}))
    if not isinstance(data, dict):
        return None
    about = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", str(data.get("summary") or "")))).strip()
    return {"th": str((data.get("image") or {}).get("medium") or ""), "d": about[:300], "w": str(data.get("url") or ""), "t": str(data.get("name") or "")}


class Library:
    def __init__(self, folder: Path, on: Callable[[], bool], stopped: Callable[[], bool]) -> None:
        self.path = folder / FILE_NAME
        self._on, self._stopped = on, stopped
        self._lock = threading.Lock()
        self.busy = ""        # "scan" or "info" while something runs
        self.left = 0

    def load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        return {"at": int(raw.get("at") or 0), "items": [i for i in raw.get("items") or [] if isinstance(i, dict) and i.get("p")],
                "info": raw.get("info") if isinstance(raw.get("info"), dict) else {}, "cut": bool(raw.get("cut"))}

    def _save(self, data: dict[str, Any]) -> None:
        atomic_write_text(self.path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    @staticmethod
    def key(item: dict[str, Any]) -> str:
        return f"{item['k']}:{plain(item['n'])}:{item['y']}"

    def run(self, roots: list[str], lang: str) -> None:
        """Look through the folders, then ask about what is new. Meant for a thread of its own."""
        with self._lock:
            if self.busy:
                return
            self.busy = "scan"
        try:
            self._scan(roots)
            self.busy = "info"
            self._ask(lang)
        finally:
            self.busy, self.left = "", 0

    def _scan(self, roots: list[str]) -> None:
        items: list[dict[str, Any]] = []
        seen: set[tuple[int, int]] = set()
        count, cut = 0, False
        for root in roots:
            for folder, dirs, files in os.walk(root):
                count += 1
                if count > MAX_DIRS or len(items) >= MAX_ITEMS:
                    cut = True
                    break
                if self._stopped() or not self._on():
                    return
                dirs[:] = sorted(d for d in dirs if d[0] not in ".$@" and d != "lost+found" and not _SKIP.fullmatch(d))
                for name in sorted(files):
                    if not name.lower().endswith(VIDEO) or name[0] == ".":
                        continue
                    full = os.path.join(folder, name)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    if (st.st_dev, st.st_ino) in seen or st.st_size < (30 << 20) or _SKIP.search(name) and st.st_size < (300 << 20):
                        continue
                    seen.add((st.st_dev, st.st_ino))
                    items.append({"p": full, "z": st.st_size, "t": int(st.st_mtime), **describe(full)})
                time.sleep(0.002)   # the disk and the processor belong to the torrents
        old = self.load()
        keys = {self.key(i) for i in items}
        self._save({"at": int(time.time()), "items": items, "info": {k: v for k, v in old["info"].items() if k in keys}, "cut": cut})

    def _ask(self, lang: str) -> None:
        data = self.load()
        todo = {self.key(i): i for i in sorted(data["items"], key=lambda i: -i["t"])}
        want = [(k, i) for k, i in todo.items() if k not in data["info"]]
        failed = 0
        for n, (key, item) in enumerate(want):
            self.left = len(want) - n
            if self._stopped() or not self._on() or failed > 3:
                break
            try:
                found = film_info(item["n"], item["y"], lang) if item["k"] == "m" else show_info(item["n"])
            except (OSError, ValueError):
                failed += 1
                time.sleep(5)
                continue
            data["info"][key] = found or {}
            if n % 10 == 9:
                self._save({**self.load(), "info": data["info"]})
            time.sleep(PAUSE_SEC)
        if want:
            self._save({**self.load(), "info": data["info"]})

    def again(self, key: str) -> None:
        """Ask about this one again at the next look."""
        data = self.load()
        data["info"].pop(key, None)
        self._save(data)
