"""Zero-dependency Transmission RPC client that speaks qBot's torrent-backend contract (v2.34.1).

It talks to Transmission's JSON-RPC endpoint (``/transmission/rpc``) and returns data shaped like the
qBittorrent client's, so the handlers do not care which client is running. Features Transmission does not
have are reported through ``capabilities`` (see core/backends.py) and are not faked here: the methods for
them raise or return empty, and the UI gates on the capabilities so they are not called.

The errors raised are the same classes the qBittorrent client raises, so every ``except QBittorrentError``
in the handlers catches Transmission failures too.
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import logging
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Iterable
from typing import Any

from api.qbittorrent import (
    QBittorrentAuthError,
    QBittorrentConnectionError,
    QBittorrentError,
)
from core.backends import TRANSMISSION_CAPS, Capabilities

_RPC_PATH = "/transmission/rpc"
_SESSION_HEADER = "X-Transmission-Session-Id"

# The torrent-get fields qBot needs, mapped to qBittorrent keys in _map_torrent.
_TORRENT_FIELDS = [
    "id", "hashString", "name", "totalSize", "sizeWhenDone", "leftUntilDone", "percentDone",
    "status", "error", "errorString", "rateDownload", "rateUpload", "uploadRatio", "uploadedEver",
    "addedDate", "activityDate", "doneDate", "secondsSeeding", "secondsDownloading", "eta",
    "downloadDir", "labels", "peersConnected", "peersSendingToUs", "peersGettingFromUs",
    "queuePosition", "isFinished", "isStalled", "metadataPercentComplete",
]

# Transmission status codes -> qBittorrent-style state strings (see core/formatters.py state table).
_TR_STOPPED, _TR_CHECK_WAIT, _TR_CHECK, _TR_DL_WAIT, _TR_DL, _TR_SEED_WAIT, _TR_SEED = range(7)


class TransmissionClient:
    """Thread-safe Transmission RPC client exposing the qBittorrent client's method surface."""

    BACKEND_NAME = "transmission"
    CAPABILITIES = TRANSMISSION_CAPS
    is_v5 = True   # qBittorrent-only flag; harmless here, read once for a log line in main.py

    def __init__(self, base_url: str, username: str = "", password: str = "",
                 verify_ssl: bool = True, timeout: int = 15) -> None:
        self._base_url = base_url.rstrip("/")
        if self._base_url.endswith(_RPC_PATH):
            self._rpc_url = self._base_url
            self._base_url = self._base_url[: -len(_RPC_PATH)]
        else:
            self._rpc_url = self._base_url + _RPC_PATH
        self._username = username
        self._password = password
        self._verify_ssl = verify_ssl
        self._timeout = timeout
        self._logger = logging.getLogger("qbot.api")
        self._lock = threading.RLock()
        self._session_id = ""
        self._tag = 0
        self._opener = self._build_opener(self._rpc_url, verify_ssl)

    @property
    def capabilities(self) -> Capabilities:
        return self.CAPABILITIES

    @staticmethod
    def _build_opener(url: str, verify_ssl: bool) -> urllib.request.OpenerDirector:
        handlers: list[urllib.request.BaseHandler] = [
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        ]
        if url.lower().startswith("https://"):
            ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()  # noqa: S323
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        return urllib.request.build_opener(*handlers)

    # ---- core RPC ----

    def _rpc(self, method: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """One Transmission RPC call. Handles the 409 session-id handshake and returns ``arguments``."""
        with self._lock:
            self._tag += 1
            tag = self._tag
        body = json.dumps({"method": method, "arguments": arguments or {}, "tag": tag}).encode("utf-8")
        for attempt in (1, 2):
            req = urllib.request.Request(self._rpc_url, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            with self._lock:
                sid, user, pw = self._session_id, self._username, self._password
            if sid:
                req.add_header(_SESSION_HEADER, sid)
            if user or pw:
                token = base64.b64encode(f"{user}:{pw}".encode()).decode("ascii")
                req.add_header("Authorization", f"Basic {token}")
            try:
                with self._opener.open(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 409 and attempt == 1:
                    new_sid = exc.headers.get(_SESSION_HEADER, "") if exc.headers else ""
                    if new_sid:
                        with self._lock:
                            self._session_id = new_sid
                        continue
                if exc.code in (401, 403):
                    raise QBittorrentAuthError(f"Transmission rejected the credentials (HTTP {exc.code})") from exc
                raise QBittorrentError(f"Transmission RPC HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise QBittorrentConnectionError(f"Could not reach Transmission: {exc}") from exc
        else:
            raise QBittorrentConnectionError("Transmission did not accept the session id")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise QBittorrentError("Transmission returned invalid JSON") from exc
        if data.get("result") != "success":
            raise QBittorrentError(f"Transmission RPC error: {data.get('result')}")
        return data.get("arguments", {}) or {}

    @staticmethod
    def _ids(hashes: str | Iterable[str]) -> list[str]:
        if isinstance(hashes, str):
            return [h.strip() for h in hashes.split("|") if h.strip()]
        return [str(h).strip() for h in hashes if str(h).strip()]

    # ---- connection / session ----

    def login(self) -> None:
        self._rpc("session-get", {"fields": ["version"]})

    def retry_login(self) -> None:
        self.login()

    def login_pause(self) -> tuple[float, str]:
        return 0.0, ""

    def get_connection_info(self) -> dict[str, Any]:
        with self._lock:
            return {"url": self._base_url, "username": self._username,
                    "has_password": bool(self._password), "verify_ssl": self._verify_ssl}

    def test_and_update_credentials(self, base_url: str | None = None, username: str | None = None,
                                    password: str | None = None, verify_ssl: bool | None = None) -> str:
        with self._lock:
            new_url = (base_url if base_url is not None else self._base_url).strip().rstrip("/")
            new_user = username if username is not None else self._username
            new_pass = password if password is not None else self._password
            new_ssl = self._verify_ssl if verify_ssl is None else bool(verify_ssl)
            timeout = self._timeout
        probe = TransmissionClient(new_url, new_user, new_pass, new_ssl, timeout)
        probe.login()
        ver = probe.get_app_version()
        with self._lock:
            self._base_url, self._rpc_url = probe._base_url, probe._rpc_url
            self._username, self._password, self._verify_ssl = probe._username, probe._password, probe._verify_ssl
            self._opener, self._session_id = probe._opener, probe._session_id
        self._logger.info("Updated Transmission connection credentials live (%s).", self._base_url)
        return ver

    def get_app_version(self) -> str:
        return str(self._rpc("session-get", {"fields": ["version"]}).get("version", "?"))

    def get_webapi_version(self) -> str:
        return str(self._rpc("session-get", {"fields": ["rpc-version"]}).get("rpc-version", "0"))

    # ---- preferences / transfer ----

    def get_preferences(self) -> dict[str, Any]:
        s = self._rpc("session-get", {"fields": ["download-dir", "incomplete-dir", "incomplete-dir-enabled"]})
        return {
            "save_path": s.get("download-dir", ""),
            "temp_path": s.get("incomplete-dir", ""),
            "temp_path_enabled": bool(s.get("incomplete-dir-enabled", False)),
            "export_dir": "", "export_dir_fin": "", "scan_dirs": {},
        }

    def set_preferences(self, prefs: dict[str, Any]) -> None:
        args: dict[str, Any] = {}
        if "save_path" in prefs:
            args["download-dir"] = prefs["save_path"]
        if args:
            self._rpc("session-set", args)

    def get_main_log(self, last_known_id: int = -1) -> list[dict[str, Any]]:
        return []   # Transmission has no log-fetch RPC

    def get_transfer_info(self) -> dict[str, Any]:
        s = self._rpc("session-stats")
        cur = s.get("current-stats", {}) or {}
        return {
            "dl_info_speed": int(s.get("downloadSpeed", 0) or 0),
            "up_info_speed": int(s.get("uploadSpeed", 0) or 0),
            "dl_info_data": int(cur.get("downloadedBytes", 0) or 0),
            "up_info_data": int(cur.get("uploadedBytes", 0) or 0),
            "connection_status": "connected",
            "dht_nodes": 0,
        }

    def get_speed_limits_mode(self) -> bool:
        return bool(self._rpc("session-get", {"fields": ["alt-speed-enabled"]}).get("alt-speed-enabled", False))

    def toggle_speed_limits_mode(self) -> None:
        self._rpc("session-set", {"alt-speed-enabled": not self.get_speed_limits_mode()})

    def set_global_download_limit(self, limit_bytes_per_sec: int) -> None:
        kb = max(0, int(limit_bytes_per_sec)) // 1024
        self._rpc("session-set", {"speed-limit-down-enabled": kb > 0, "speed-limit-down": kb})

    def set_global_upload_limit(self, limit_bytes_per_sec: int) -> None:
        kb = max(0, int(limit_bytes_per_sec)) // 1024
        self._rpc("session-set", {"speed-limit-up-enabled": kb > 0, "speed-limit-up": kb})

    def get_torrent_peers(self, torrent_hash: str) -> dict[str, Any]:
        return {}   # capability peer_management is off; the UI does not show this for Transmission

    def ban_peers(self, peers: str | Iterable[str]) -> None:
        return None

    # ---- listing / details ----

    @staticmethod
    def _status_to_state(raw: dict[str, Any]) -> str:
        if raw.get("error", 0):
            return "error"
        status = int(raw.get("status", 0) or 0)
        done = float(raw.get("percentDone", 0.0) or 0.0) >= 1.0
        if status == _TR_STOPPED:
            return "pausedUP" if done else "pausedDL"
        if status in (_TR_CHECK_WAIT, _TR_CHECK):
            return "checkingUP" if done else "checkingDL"
        if status == _TR_DL_WAIT:
            return "queuedDL"
        if status == _TR_DL:
            if raw.get("isStalled") or int(raw.get("rateDownload", 0) or 0) == 0:
                return "stalledDL"
            return "downloading"
        if status == _TR_SEED_WAIT:
            return "queuedUP"
        if status == _TR_SEED:
            if raw.get("isStalled") or int(raw.get("rateUpload", 0) or 0) == 0:
                return "stalledUP"
            return "uploading"
        return "unknown"

    @classmethod
    def _map_torrent(cls, raw: dict[str, Any]) -> dict[str, Any]:
        labels = [str(x) for x in (raw.get("labels") or [])]
        size = int(raw.get("totalSize", 0) or raw.get("sizeWhenDone", 0) or 0)
        return {
            "hash": str(raw.get("hashString", "")),
            "name": str(raw.get("name", "")),
            "size": size,
            "total_size": size,
            "progress": float(raw.get("percentDone", 0.0) or 0.0),
            "amount_left": int(raw.get("leftUntilDone", 0) or 0),
            "completed": float(raw.get("percentDone", 0.0) or 0.0) >= 1.0,
            "state": cls._status_to_state(raw),
            "dlspeed": int(raw.get("rateDownload", 0) or 0),
            "upspeed": int(raw.get("rateUpload", 0) or 0),
            "ratio": float(raw.get("uploadRatio", 0.0) or 0.0),
            "uploaded": int(raw.get("uploadedEver", 0) or 0),
            "added_on": int(raw.get("addedDate", 0) or 0),
            "last_activity": int(raw.get("activityDate", 0) or 0),
            "completion_on": int(raw.get("doneDate", 0) or 0),
            "seeding_time": int(raw.get("secondsSeeding", 0) or 0),
            "time_active": int(raw.get("secondsDownloading", 0) or 0) + int(raw.get("secondsSeeding", 0) or 0),
            "eta": int(raw.get("eta", 0) or 0) if int(raw.get("eta", -1) or -1) >= 0 else 8640000,
            "save_path": str(raw.get("downloadDir", "")),
            "category": labels[0] if labels else "",
            "tags": ", ".join(labels),
            "num_seeds": int(raw.get("peersSendingToUs", 0) or 0),
            "num_leechs": int(raw.get("peersGettingFromUs", 0) or 0),
            "num_peers": int(raw.get("peersConnected", 0) or 0),
            "priority": int(raw.get("queuePosition", 0) or 0),
            "_id": int(raw.get("id", 0) or 0),
        }

    def _all_torrents(self) -> list[dict[str, Any]]:
        raw = self._rpc("torrent-get", {"fields": _TORRENT_FIELDS}).get("torrents", [])
        return [self._map_torrent(t) for t in raw]

    def get_torrents(self, filter_state: str | None = None, category: str | None = None,
                     sort: str = "added_on", reverse: bool = True,
                     hashes: str | Iterable[str] | None = None) -> list[dict[str, Any]]:
        if hashes is not None:
            args = {"fields": _TORRENT_FIELDS, "ids": self._ids(hashes)}
            items = [self._map_torrent(t) for t in self._rpc("torrent-get", args).get("torrents", [])]
        else:
            items = self._all_torrents()
        items = [t for t in items if _passes_filter(t, filter_state)]
        if category not in (None, "", "all"):
            items = [t for t in items if t["category"] == category]
        items.sort(key=lambda t: t.get(sort, 0) if isinstance(t.get(sort), (int, float)) else 0, reverse=reverse)
        return items

    def get_torrent(self, torrent_hash: str) -> dict[str, Any] | None:
        cleaned = str(torrent_hash or "").strip()
        if not cleaned:
            return None
        items = self._rpc("torrent-get", {"fields": _TORRENT_FIELDS, "ids": [cleaned]}).get("torrents", [])
        return self._map_torrent(items[0]) if items else None

    def get_torrent_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        args = {"fields": ["trackerStats"], "ids": [torrent_hash.strip()]}
        items = self._rpc("torrent-get", args).get("torrents", [])
        if not items:
            return []
        out = []
        for ts in items[0].get("trackerStats", []) or []:
            out.append({
                "url": ts.get("announce", ""),
                "status": 2 if ts.get("lastAnnounceSucceeded") else 1,
                "msg": ts.get("lastAnnounceResult", ""),
                "num_seeds": int(ts.get("seederCount", -1) or -1),
                "num_peers": int(ts.get("leecherCount", -1) or -1),
                "tier": int(ts.get("tier", 0) or 0),
            })
        return out

    def get_torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        args = {"fields": ["files", "fileStats"], "ids": [torrent_hash.strip()]}
        items = self._rpc("torrent-get", args).get("torrents", [])
        if not items:
            return []
        files = items[0].get("files", []) or []
        stats = items[0].get("fileStats", []) or []
        out = []
        for idx, f in enumerate(files):
            length = int(f.get("length", 0) or 0)
            done = int(f.get("bytesCompleted", 0) or 0)
            st = stats[idx] if idx < len(stats) else {}
            wanted = st.get("wanted", True)
            tr_prio = int(st.get("priority", 0) or 0)   # -1 low, 0 normal, 1 high
            out.append({
                "index": idx,
                "name": f.get("name", ""),
                "size": length,
                "progress": (done / length) if length else 1.0,
                "priority": 0 if not wanted else (7 if tr_prio > 0 else (1 if tr_prio < 0 else 4)),
            })
        return out

    # ---- categories / tags (Transmission uses labels) ----

    def get_categories(self) -> dict[str, Any]:
        return {}

    def create_category(self, name: str, save_path: str = "") -> None:
        return None

    def edit_category(self, name: str, save_path: str = "") -> None:
        return None

    def remove_categories(self, names: str | Iterable[str]) -> None:
        return None

    def get_tags(self) -> list[str]:
        tags: set[str] = set()
        for t in self._all_torrents():
            for label in str(t.get("tags", "")).split(","):
                if label.strip():
                    tags.add(label.strip())
        return sorted(tags)

    # ---- add ----

    def _add(self, args: dict[str, Any], save_path: str, category: str, paused: bool) -> bool:
        if save_path.strip():
            args["download-dir"] = save_path.strip()
        if category.strip():
            args["labels"] = [category.strip()]
        if paused:
            args["paused"] = True
        res = self._rpc("torrent-add", args)
        return bool(res.get("torrent-added") or res.get("torrent-duplicate"))

    def add_magnet(self, urls: str, save_path: str = "", category: str = "", paused: bool = False,
                   sequential: bool = False, first_last_piece_prio: bool = False) -> bool:
        added = False
        for url in [u.strip() for u in urls.splitlines() if u.strip()]:
            added = self._add({"filename": url}, save_path, category, paused) or added
        return added

    def add_torrent_file(self, filename: str, content: bytes, save_path: str = "", category: str = "",
                         paused: bool = False, sequential: bool = False,
                         first_last_piece_prio: bool = False) -> bool:
        meta = base64.b64encode(content).decode("ascii")
        return self._add({"metainfo": meta}, save_path, category, paused)

    # ---- control ----

    def pause_torrents(self, hashes: str | Iterable[str]) -> None:
        self._rpc("torrent-stop", {"ids": self._ids(hashes)})

    def resume_torrents(self, hashes: str | Iterable[str]) -> None:
        self._rpc("torrent-start", {"ids": self._ids(hashes)})

    def delete_torrents(self, hashes: str | Iterable[str], delete_files: bool = False) -> None:
        self._rpc("torrent-remove", {"ids": self._ids(hashes), "delete-local-data": bool(delete_files)})

    def recheck_torrents(self, hashes: str | Iterable[str]) -> None:
        self._rpc("torrent-verify", {"ids": self._ids(hashes)})

    def reannounce_torrents(self, hashes: str | Iterable[str]) -> None:
        self._rpc("torrent-reannounce", {"ids": self._ids(hashes)})

    def force_start_torrents(self, hashes: str | Iterable[str], value: bool = True) -> None:
        # Transmission's "start now" bypasses the queue, the closest thing to force-start.
        self._rpc("torrent-start-now" if value else "torrent-start", {"ids": self._ids(hashes)})

    def rename_torrent(self, torrent_hash: str, name: str) -> None:
        current = self.get_torrent(torrent_hash)
        old = current.get("name", "") if current else ""
        self._rpc("torrent-rename-path", {"ids": [torrent_hash.strip()], "path": old, "name": name.strip()})

    def set_location(self, hashes: str | Iterable[str], location: str) -> None:
        self._rpc("torrent-set-location", {"ids": self._ids(hashes), "location": location.strip(), "move": True})

    def set_category(self, hashes: str | Iterable[str], category: str) -> None:
        self._rpc("torrent-set", {"ids": self._ids(hashes), "labels": [category.strip()] if category.strip() else []})

    def add_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        new = self._ids(tags) if not isinstance(tags, str) else [t.strip() for t in tags.split(",") if t.strip()]
        for tid in self._ids(hashes):
            cur = self.get_torrent(tid)
            labels = [x for x in str(cur.get("tags", "")).split(", ") if x] if cur else []
            merged = sorted(set(labels) | set(new))
            self._rpc("torrent-set", {"ids": [tid], "labels": merged})

    def remove_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        drop = set(self._ids(tags) if not isinstance(tags, str) else [t.strip() for t in tags.split(",") if t.strip()])
        for tid in self._ids(hashes):
            cur = self.get_torrent(tid)
            labels = [x for x in str(cur.get("tags", "")).split(", ") if x] if cur else []
            self._rpc("torrent-set", {"ids": [tid], "labels": [x for x in labels if x not in drop]})

    def top_priority(self, hashes: str | Iterable[str]) -> None:
        self._rpc("queue-move-top", {"ids": self._ids(hashes)})

    def bottom_priority(self, hashes: str | Iterable[str]) -> None:
        self._rpc("queue-move-bottom", {"ids": self._ids(hashes)})

    def increase_priority(self, hashes: str | Iterable[str]) -> None:
        self._rpc("queue-move-up", {"ids": self._ids(hashes)})

    def decrease_priority(self, hashes: str | Iterable[str]) -> None:
        self._rpc("queue-move-down", {"ids": self._ids(hashes)})

    def set_file_priority(self, torrent_hash: str, file_ids: Iterable[int], priority: int) -> None:
        ids = [int(f) for f in file_ids]
        if int(priority) == 0:
            self._rpc("torrent-set", {"ids": [torrent_hash], "files-unwanted": ids})
            return
        key = "priority-high" if int(priority) >= 6 else ("priority-low" if int(priority) <= 1 else "priority-normal")
        self._rpc("torrent-set", {"ids": [torrent_hash], "files-wanted": ids, key: ids})

    def set_torrent_download_limit(self, hashes: str | Iterable[str], limit_bytes_per_sec: int) -> None:
        kb = max(0, int(limit_bytes_per_sec)) // 1024
        self._rpc("torrent-set", {"ids": self._ids(hashes), "downloadLimited": kb > 0, "downloadLimit": kb})

    def set_torrent_upload_limit(self, hashes: str | Iterable[str], limit_bytes_per_sec: int) -> None:
        kb = max(0, int(limit_bytes_per_sec)) // 1024
        self._rpc("torrent-set", {"ids": self._ids(hashes), "uploadLimited": kb > 0, "uploadLimit": kb})

    def free_space(self, path: str) -> int:
        return int(self._rpc("free-space", {"path": path}).get("size-bytes", -1) or -1)

    # ---- features Transmission lacks (gated by capabilities; raise if reached) ----

    def export_torrent(self, torrent_hash: str) -> bytes:
        raise QBittorrentError("Transmission cannot export a .torrent file")

    def add_trackers(self, torrent_hash: str, urls: Iterable[str]) -> None:
        cleaned = [str(u).strip() for u in urls if str(u).strip()]
        if cleaned:
            self._rpc("torrent-set", {"ids": [torrent_hash.strip()], "trackerAdd": cleaned})

    def _unsupported(self, feature: str) -> QBittorrentError:
        return QBittorrentError(f"Transmission does not support {feature}")

    def get_rss_items(self, with_data: bool = False) -> dict[str, Any]:
        raise self._unsupported("native RSS")

    def get_rss_rules(self) -> dict[str, Any]:
        raise self._unsupported("native RSS")

    def get_search_plugins(self) -> list[dict[str, Any]]:
        raise self._unsupported("native search")


def _passes_filter(t: dict[str, Any], filter_state: str | None) -> bool:
    """Match qBittorrent's info filters closely enough for qBot's lists."""
    if filter_state in (None, "", "all"):
        return True
    state = t["state"]
    if filter_state == "downloading":
        return state in ("downloading", "stalledDL", "queuedDL", "metaDL", "pausedDL", "checkingDL")
    if filter_state == "seeding":
        return state in ("uploading", "stalledUP", "queuedUP", "forcedUP")
    if filter_state in ("paused", "stopped"):
        return state in ("pausedUP", "pausedDL")
    if filter_state == "completed":
        return bool(t["completed"])
    if filter_state == "errored":
        return state in ("error", "missingFiles")
    if filter_state == "active":
        return int(t["dlspeed"]) > 0 or int(t["upspeed"]) > 0
    if filter_state in ("stalled", "stalled_uploading", "stalled_downloading"):
        return "stalled" in state
    return True
