"""Prowlarr / Jackett: search the indexers (also private trackers) you have set up there.

Both answer JSON, so no XML package is needed:
  * Prowlarr: GET <url>/api/v1/search?query=…&type=search&indexerIds=-2  (header X-Api-Key;
    -2 = every torrent indexer, so Usenet indexers are not asked at all)
  * Jackett : GET <url>/api/v2.0/indexers/all/results?apikey=…&Query=…  (Jackett accepts the key only in
    the address, not as a header)
Both take the Newznab top-level categories (2000 movies, 5000 TV, …) to narrow a search.
A result without a magnet link carries the indexer's download link instead; it usually contains the
API key, so it is never shown in the chat and the key is masked in the logs.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from core.net import tls

KINDS = ("prowlarr", "jackett")
LABELS = {"prowlarr": "Prowlarr", "jackett": "Jackett"}
MAX_ANSWER_BYTES = 4 * 1024 * 1024
_HASH_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# Newznab top-level categories offered in the panel (v2.31); an empty choice means every category.
CATEGORIES = (2000, 5000, 3000, 7000, 4000, 1000, 8000)


def normalize_categories(value: Any) -> list[int]:
    raw = value if isinstance(value, (list, tuple)) else []
    out: list[int] = []
    for v in raw:
        try:
            c = int(v)
        except (TypeError, ValueError):
            continue
        if c in CATEGORIES and c not in out:
            out.append(c)
    return out


def validate_url(url: str) -> str:
    """Normalized base address; raises ValueError for anything that is not a plain http(s) URL."""
    url = str(url or "").strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The address must start with http:// or https://")
    if parts.query or parts.fragment:
        raise ValueError("The address must not contain ? or #")
    return url


def configured(cfg: dict[str, Any] | None) -> bool:
    cfg = cfg or {}
    return bool(str(cfg.get("indexer_url") or "").strip() and str(cfg.get("indexer_key") or "").strip())


def build_request(kind: str, url: str, api_key: str, query: str, limit: int = 50,
                  categories: Any = None) -> urllib.request.Request:
    base = validate_url(url)
    cats = normalize_categories(categories)
    headers = {"Accept": "application/json", "User-Agent": "qBot"}
    if kind == "jackett":
        params: list[tuple[str, Any]] = [("apikey", api_key), ("Query", query)]
        params += [("Category[]", c) for c in cats]
        full = f"{base}/api/v2.0/indexers/all/results?" + urllib.parse.urlencode(params)
    else:
        params = [("query", query), ("type", "search"), ("limit", int(limit)), ("indexerIds", -2)]
        params += [("categories", c) for c in cats]
        full = f"{base}/api/v1/search?" + urllib.parse.urlencode(params)
        headers["X-Api-Key"] = api_key
    return urllib.request.Request(full, headers=headers, method="GET")


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _result(title: Any, size: Any, seeders: Any, leechers: Any, info_hash: str, magnet: str, link: str,
            source: str) -> dict[str, Any] | None:
    title = str(title or "").strip()
    info_hash = str(info_hash or "").strip().lower()
    if not _HASH_RE.match(info_hash):
        info_hash = ""
    magnet = str(magnet or "").strip()
    if not magnet.startswith("magnet:"):
        link = link or magnet          # Prowlarr may give an http redirect in place of a magnet link
        magnet = ""
    if not magnet and info_hash:
        magnet = f"magnet:?xt=urn:btih:{info_hash}&dn={urllib.parse.quote(title)}"
    link = str(link or "").strip()
    if not title or not (magnet or link.startswith(("http://", "https://"))):
        return None
    return {"title": title, "magnet": magnet, "link": "" if magnet else link, "info_hash": info_hash,
            "size": _int(size), "seeders": _int(seeders), "leechers": _int(leechers), "source": source}


def parse_answer(kind: str, raw: bytes, limit: int = 50) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8", errors="replace"))
    out: list[dict[str, Any]] = []
    if kind == "jackett":
        items = data.get("Results") if isinstance(data, dict) else None
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            # Jackett's "Peers" counts the seeders too
            leechers = _int(it.get("Peers")) - _int(it.get("Seeders"))
            res = _result(it.get("Title"), it.get("Size"), it.get("Seeders"), leechers, it.get("InfoHash") or "",
                          it.get("MagnetUri") or "", it.get("Link") or "", f"Jackett: {it.get('Tracker') or '?'}")
            if res:
                out.append(res)
    else:
        for it in data if isinstance(data, list) else []:
            if not isinstance(it, dict) or str(it.get("protocol") or "torrent") != "torrent":
                continue
            res = _result(it.get("title"), it.get("size"), it.get("seeders"), it.get("leechers"), it.get("infoHash") or "",
                          it.get("magnetUrl") or "", it.get("downloadUrl") or "", f"Prowlarr: {it.get('indexer') or '?'}")
            if res:
                out.append(res)
    out.sort(key=lambda r: r["seeders"], reverse=True)
    return out[:limit]


def search(cfg: dict[str, Any], query: str, limit: int = 50, timeout: int = 15, opener: Any = None) -> list[dict[str, Any]]:
    """Search through Prowlarr or Jackett; raises RuntimeError with a short reason on failure."""
    if not configured(cfg):
        raise RuntimeError("not configured")
    kind = str(cfg.get("indexer_kind") or "prowlarr")
    kind = kind if kind in KINDS else "prowlarr"
    req = build_request(kind, str(cfg["indexer_url"]), str(cfg["indexer_key"]), query, limit,
                        categories=cfg.get("indexer_categories"))
    try:
        with (opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout, context=tls() if req.type == "https" else None)) as resp:
            raw = resp.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError(f"HTTP {exc.code}: API key rejected") from exc
        raise RuntimeError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(str(getattr(exc, "reason", exc))[:120]) from exc
    if len(raw) > MAX_ANSWER_BYTES:
        raise RuntimeError("answer too large")
    try:
        return parse_answer(kind, raw, limit)
    except (ValueError, AttributeError) as exc:
        raise RuntimeError("unexpected answer (is this the right address?)") from exc
