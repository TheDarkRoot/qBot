from __future__ import annotations

import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Iterable, List, Optional, Tuple

from api.qbittorrent import QBittorrentClient, QBittorrentError

_LOGGER = logging.getLogger("qbot.search")

_USER_AGENT = "qBot/2.6 (+https://github.com/TheDarkRoot/qBot)"
_HASH40_RE = re.compile(r"\b([a-fA-F0-9]{40})\b")
_SIZE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?i?B)", re.IGNORECASE)

_MAGNET_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
)

ENGINE_CATALOG: Tuple[Tuple[str, str], ...] = (
    ("qbt", "qBittorrent"),
    ("apibay", "APIBay"),
    ("torrentscsv", "Torrents-CSV"),
    ("yts", "YTS (Movies)"),
    ("nyaa", "Nyaa (Anime)"),
    ("knaben", "Knaben"),
)

VALID_ENGINES: Tuple[str, ...] = tuple(code for code, _ in ENGINE_CATALOG)
ENGINE_LABELS: Dict[str, str] = {code: label for code, label in ENGINE_CATALOG}


def _build_magnet(info_hash: str, title: str = "") -> str:
    h = str(info_hash or "").strip().lower()
    if not h:
        return ""
    params: List[Tuple[str, str]] = []
    if title:
        params.append(("dn", title.strip()[:120]))
    for trk in _MAGNET_TRACKERS:
        params.append(("tr", trk))
    qs = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return f"magnet:?xt=urn:btih:{h}&{qs}" if qs else f"magnet:?xt=urn:btih:{h}"


def _extract_hash(magnet_or_hash: str) -> str:
    raw = str(magnet_or_hash or "").strip()
    if len(raw) == 40 and all(c in "0123456789abcdefABCDEF" for c in raw):
        return raw.lower()
    m = _HASH40_RE.search(raw)
    return m.group(1).lower() if m else ""


def _parse_human_size(text: str) -> int:
    m = _SIZE_RE.search(str(text or "").replace(",", "."))
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {
        "B": 1,
        "KB": 1000,
        "KIB": 1024,
        "MB": 1_000_000,
        "MIB": 1_048_576,
        "GB": 1_000_000_000,
        "GIB": 1_073_741_824,
        "TB": 1_000_000_000_000,
        "TIB": 1_099_511_627_776,
    }.get(unit, 1)
    return int(round(val * mult))


def _http_get_bytes(url: str, timeout: int = 8) -> bytes:
    ctx = ssl.create_default_context()
    req = urllib.request.Request(
        url=url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, application/xml, text/xml, */*",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def _http_post_json(url: str, payload: Dict[str, Any], timeout: int = 8) -> Any:
    ctx = ssl.create_default_context()
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


# =============================================================================
# MOTOR 1: qBittorrent Yerlesik Arama Eklentileri
# =============================================================================

def _search_qbt(
    qbt: Optional[QBittorrentClient], query: str, limit: int = 20, timeout: int = 8
) -> List[Dict[str, Any]]:
    if qbt is None:
        return []
    plugins = qbt.get_search_plugins()
    if not any(bool(p.get("enabled")) for p in plugins):
        return []

    job_id = qbt.start_search(query, plugins="enabled", category="all")
    results: List[Dict[str, Any]] = []
    try:
        deadline = time.monotonic() + max(3, min(10, timeout))
        while time.monotonic() < deadline:
            time.sleep(0.8)
            statuses = qbt.get_search_status(job_id)
            if statuses and str(statuses[0].get("status", "")).lower() == "stopped":
                break
        try:
            qbt.stop_search(job_id)
        except QBittorrentError:
            pass

        raw = qbt.get_search_results(job_id, limit=limit, offset=0)
        for item in raw.get("results") or []:
            title = str(item.get("fileName") or "").strip()
            link = str(item.get("fileUrl") or "").strip()
            if not title or not link:
                continue
            ih = _extract_hash(link)
            results.append(
                {
                    "title": title,
                    "magnet": link,
                    "info_hash": ih,
                    "size": max(0, int(item.get("fileSize", 0) or 0)),
                    "seeders": max(0, int(item.get("nbSeeders", 0) or 0)),
                    "leechers": max(0, int(item.get("nbLeechers", 0) or 0)),
                    "source": "qBt",
                }
            )
    finally:
        try:
            qbt.delete_search(job_id)
        except QBittorrentError:
            pass
    return results


# =============================================================================
# MOTOR 2: APIBay (TPB JSON API)
# =============================================================================

def _search_apibay(query: str, limit: int = 20, timeout: int = 8) -> List[Dict[str, Any]]:
    url = f"https://apibay.org/q.php?q={urllib.parse.quote_plus(query)}"
    data = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8", errors="replace"))
    if not isinstance(data, list):
        return []

    results: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        ih = str(item.get("info_hash") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        if not ih or ih == "0" * 40 or not name or name.lower() == "no results returned":
            continue
        results.append(
            {
                "title": name,
                "magnet": _build_magnet(ih, name),
                "info_hash": ih,
                "size": max(0, int(item.get("size", 0) or 0)),
                "seeders": max(0, int(item.get("seeders", 0) or 0)),
                "leechers": max(0, int(item.get("leechers", 0) or 0)),
                "source": "APIBay",
            }
        )
        if len(results) >= limit:
            break
    return results


# =============================================================================
# MOTOR 3: Torrents-CSV (Acik Indeks JSON)
# =============================================================================

def _search_torrentscsv(query: str, limit: int = 20, timeout: int = 8) -> List[Dict[str, Any]]:
    url = f"https://torrents-csv.com/service/search?q={urllib.parse.quote_plus(query)}&size={limit}"
    data = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8", errors="replace"))
    entries = data.get("torrents") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(entries, list):
        return []

    results: List[Dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        ih = str(item.get("infohash") or item.get("info_hash") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        if not ih or not name:
            continue
        results.append(
            {
                "title": name,
                "magnet": _build_magnet(ih, name),
                "info_hash": ih,
                "size": max(0, int(item.get("size_bytes", 0) or 0)),
                "seeders": max(0, int(item.get("seeders", 0) or 0)),
                "leechers": max(0, int(item.get("leechers", 0) or 0)),
                "source": "Torrents-CSV",
            }
        )
        if len(results) >= limit:
            break
    return results


# =============================================================================
# MOTOR 4: YTS (Film JSON API + Yedek Mirror)
# =============================================================================

def _search_yts(query: str, limit: int = 20, timeout: int = 8) -> List[Dict[str, Any]]:
    qs = urllib.parse.urlencode({"query_term": query, "limit": 12, "sort_by": "seeds"})
    data: Any = None
    last_err: Optional[Exception] = None
    for base in ("https://yts.mx/api/v2/list_movies.json", "https://yts.lt/api/v2/list_movies.json"):
        try:
            data = json.loads(_http_get_bytes(f"{base}?{qs}", timeout=timeout).decode("utf-8", errors="replace"))
            break
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = exc
    if data is None:
        if last_err:
            raise last_err
        return []

    movies = (data.get("data") or {}).get("movies") if isinstance(data, dict) else None
    if not isinstance(movies, list):
        return []

    results: List[Dict[str, Any]] = []
    for mv in movies:
        base_title = str(mv.get("title_long") or mv.get("title") or "").strip()
        for tor in mv.get("torrents") or []:
            ih = str(tor.get("hash") or "").strip().lower()
            if not ih:
                continue
            qual = str(tor.get("quality") or "").strip()
            ttype = str(tor.get("type") or "").strip()
            codec = str(tor.get("video_codec") or "").strip()
            suffix = " ".join(p for p in (qual, ttype, codec) if p)
            full_title = f"{base_title} [{suffix}]" if suffix else base_title
            results.append(
                {
                    "title": full_title,
                    "magnet": _build_magnet(ih, full_title),
                    "info_hash": ih,
                    "size": max(0, int(tor.get("size_bytes", 0) or 0)),
                    "seeders": max(0, int(tor.get("seeds", 0) or 0)),
                    "leechers": max(0, int(tor.get("peers", 0) or 0)),
                    "source": "YTS",
                }
            )
            if len(results) >= limit:
                return results
    return results


# =============================================================================
# MOTOR 5: Nyaa.si (Anime / Asya RSS XML)
# =============================================================================

def _search_nyaa(query: str, limit: int = 20, timeout: int = 8) -> List[Dict[str, Any]]:
    url = f"https://nyaa.si/?page=rss&q={urllib.parse.quote_plus(query)}&c=0_0&f=0"
    raw = _http_get_bytes(url, timeout=timeout)
    root = ET.fromstring(raw)  # noqa: S314 - expat >= 2.4 varlik genislemesini sinirlar, dis varlik yuklenmez

    ns = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
    results: List[Dict[str, Any]] = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        ih = (item.findtext("nyaa:infoHash", namespaces=ns) or "").strip().lower()
        if not title or not ih:
            continue
        seeders = int(item.findtext("nyaa:seeders", namespaces=ns) or 0)
        leechers = int(item.findtext("nyaa:leechers", namespaces=ns) or 0)
        size_bytes = _parse_human_size(item.findtext("nyaa:size", namespaces=ns) or "")
        results.append(
            {
                "title": title,
                "magnet": _build_magnet(ih, title),
                "info_hash": ih,
                "size": max(0, size_bytes),
                "seeders": max(0, seeders),
                "leechers": max(0, leechers),
                "source": "Nyaa",
            }
        )
        if len(results) >= limit:
            break
    return results


# =============================================================================
# MOTOR 6: Knaben (Coklu Indeks JSON API v1)
# =============================================================================

def _search_knaben(query: str, limit: int = 20, timeout: int = 8) -> List[Dict[str, Any]]:
    payload = {
        "search_field": "title",
        "query": query,
        "order_by": "seeders",
        "order_direction": "desc",
        "from": 0,
        "size": limit,
        "hide_unsafe": True,
        "hide_xxx": True,
    }
    data = _http_post_json("https://api.knaben.org/v1", payload, timeout=timeout)
    hits = data.get("hits") if isinstance(data, dict) else []
    if not isinstance(hits, list):
        return []

    results: List[Dict[str, Any]] = []
    for item in hits:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        magnet = str(item.get("magnetUrl") or "").strip()
        ih = _extract_hash(str(item.get("hash") or magnet))
        if not magnet and ih:
            magnet = _build_magnet(ih, title)
        if not title or not magnet:
            continue
        origin = str(item.get("cachedOrigin") or "").strip()
        src_label = f"Knaben/{origin[:10]}" if origin else "Knaben"
        results.append(
            {
                "title": title,
                "magnet": magnet,
                "info_hash": ih,
                "size": max(0, int(item.get("bytes", 0) or 0)),
                "seeders": max(0, int(item.get("seeders", 0) or 0)),
                "leechers": max(0, int(item.get("peers", 0) or 0)),
                "source": src_label,
            }
        )
        if len(results) >= limit:
            break
    return results


# =============================================================================
# PARALEL BIRLESTIRICI
# =============================================================================

def search_torrents(
    query: str,
    engines: Optional[Iterable[str]] = None,
    qbt: Optional[QBittorrentClient] = None,
    max_results: int = 25,
    timeout_sec: int = 9,
) -> Dict[str, Any]:
    """Search across enabled torrent engines in parallel, deduplicate by info_hash, and sort by seeders."""
    cleaned = str(query or "").strip()
    if not cleaned:
        return {"results": [], "stats": {}, "elapsed_sec": 0.0}

    active = [
        e for e in (engines if engines is not None else VALID_ENGINES) if e in VALID_ENGINES
    ]
    if not active:
        active = list(VALID_ENGINES)

    started = time.monotonic()
    stats: Dict[str, Dict[str, Any]] = {}
    raw_items: List[Dict[str, Any]] = []

    def _run_one(eng: str) -> Tuple[str, List[Dict[str, Any]], str]:
        try:
            if eng == "qbt":
                return eng, _search_qbt(qbt, cleaned, limit=max_results, timeout=timeout_sec), ""
            if eng == "apibay":
                return eng, _search_apibay(cleaned, limit=max_results, timeout=timeout_sec), ""
            if eng == "torrentscsv":
                return eng, _search_torrentscsv(cleaned, limit=max_results, timeout=timeout_sec), ""
            if eng == "yts":
                return eng, _search_yts(cleaned, limit=max_results, timeout=timeout_sec), ""
            if eng == "nyaa":
                return eng, _search_nyaa(cleaned, limit=max_results, timeout=timeout_sec), ""
            if eng == "knaben":
                return eng, _search_knaben(cleaned, limit=max_results, timeout=timeout_sec), ""
            return eng, [], "unknown engine"
        except Exception as exc:
            _LOGGER.debug("Search engine '%s' failed: %s", eng, exc)
            return eng, [], str(exc)[:120]

    workers = max(1, min(4, len(active)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="qbot-srch") as pool:
        futs = {pool.submit(_run_one, eng): eng for eng in active}
        for fut in as_completed(futs):
            eng, items, err = fut.result()
            stats[eng] = {"ok": not bool(err), "count": len(items), "error": err}
            raw_items.extend(items)

    # info_hash uzerinden tekillestir (en yuksek seed sayisina sahip kaydi koru)
    dedup_by_hash: Dict[str, Dict[str, Any]] = {}
    no_hash_items: List[Dict[str, Any]] = []
    for item in raw_items:
        ih = str(item.get("info_hash") or "").lower()
        if not ih:
            no_hash_items.append(item)
            continue
        existing = dedup_by_hash.get(ih)
        if existing is None or int(item["seeders"]) > int(existing["seeders"]):
            dedup_by_hash[ih] = item

    merged = list(dedup_by_hash.values()) + no_hash_items
    merged.sort(key=lambda x: (int(x.get("seeders", 0)), int(x.get("leechers", 0))), reverse=True)

    return {
        "results": merged[: max(5, int(max_results))],
        "stats": stats,
        "elapsed_sec": round(time.monotonic() - started, 2),
    }