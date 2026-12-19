from __future__ import annotations

import http.cookiejar
import json
import logging
import mimetypes
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterable
from typing import Any

from core.backends import QBITTORRENT_CAPS, Capabilities


def add_succeeded(raw: bytes) -> bool:
    """Whether torrents/add added something. Up to qBittorrent 5.1 the answer is "Ok." or "Fails.";
    from 5.2 on it is JSON with counters such as success_count / failure_count and added_torrent_ids."""
    text = raw.decode("utf-8", errors="replace").strip()
    if text == "Ok.":
        return True
    if text == "Fails." or not text.startswith("{"):
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    ids = data.get("added_torrent_ids")
    if isinstance(ids, list) and ids:
        return True
    counts = [data.get(k) for k in ("success_count", "pending_count") if k in data]
    if counts:
        return any(isinstance(c, (int, float)) and c > 0 for c in counts)
    return "failure_count" not in data or not data.get("failure_count")


class QBittorrentError(Exception):
    """Base exception for qBittorrent API errors."""


class QBittorrentAuthError(QBittorrentError):
    """Raised when authentication fails or IP is temporarily banned."""


class QBittorrentBannedError(QBittorrentAuthError):
    """qBittorrent answered the login with HTTP 403: the client IP is banned for now."""


class QBittorrentConnectionError(QBittorrentError):
    """Raised when qBittorrent server cannot be reached."""


# After a failed login no new login is attempted for a while, so the bot's background polling
# cannot keep qBittorrent's failed-login counter (and with it an IP ban) going.
LOGIN_PAUSE_WRONG_PASSWORD = 3600.0
LOGIN_PAUSE_BANNED = 300.0


def _parse_version(version_str: str) -> tuple[int, ...]:
    parts: list[int] = []
    for token in version_str.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        if digits:
            parts.append(int(digits))
        else:
            break
    return tuple(parts) if parts else (0, 0, 0)


def _encode_multipart_formdata(
    fields: dict[str, str],
    files: list[tuple[str, str, bytes]],
) -> tuple[bytes, str]:
    boundary = f"----qbot{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        chunks.append(f"{value}\r\n".encode())

    for field_name, filename, content in files:
        safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
        content_type = (
            mimetypes.guess_type(safe_name)[0] or "application/x-bittorrent"
        )
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{safe_name}"\r\n'
            ).encode()
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        chunks.append(content)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _join_hashes(hashes: str | Iterable[str]) -> str:
    return hashes if isinstance(hashes, str) else "|".join(hashes)


class QBittorrentClient:
    """Zero-dependency, thread-safe qBittorrent WebUI API v2 client."""

    BACKEND_NAME = "qbittorrent"
    CAPABILITIES = QBITTORRENT_CAPS

    @property
    def capabilities(self) -> Capabilities:
        return self.CAPABILITIES

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        verify_ssl: bool = True,
        timeout: int = 15,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._verify_ssl = verify_ssl
        self._timeout = timeout
        self._logger = logging.getLogger("qbot.api")

        # The lock guards the connection settings and serialises logins. HTTP requests run
        # outside it, so a slow call does not hold up the other threads.
        self._lock = threading.RLock()
        self._cookie_jar = http.cookiejar.CookieJar()
        self._webapi_version: tuple[int, ...] | None = None
        self._session_gen = 0
        self._login_paused_until = 0.0
        self._login_pause_reason = ""   # "" | "wrong_password" | "banned"
        self._opener = self._build_opener(self._base_url, self._cookie_jar, self._verify_ssl)

    @staticmethod
    def _build_opener(
        base_url: str, cookie_jar: http.cookiejar.CookieJar, verify_ssl: bool
    ) -> urllib.request.OpenerDirector:
        handlers: list[urllib.request.BaseHandler] = [
            urllib.request.HTTPCookieProcessor(cookie_jar)
        ]
        if base_url.lower().startswith("https://"):
            ssl_context = (
                ssl.create_default_context()
                if verify_ssl
                else ssl._create_unverified_context()  # noqa: S323 - only when the user turned it off for their own server
            )
            handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
        return urllib.request.build_opener(*handlers)

    def get_connection_info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "url": self._base_url,
                "username": self._username,
                "has_password": bool(self._password),
                "verify_ssl": self._verify_ssl,
            }

    def test_and_update_credentials(
        self,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        verify_ssl: bool | None = None,
    ) -> str:
        with self._lock:
            new_url = (base_url if base_url is not None else self._base_url).strip().rstrip("/")
            new_user = username if username is not None else self._username
            new_pass = password if password is not None else self._password
            new_ssl = self._verify_ssl if verify_ssl is None else bool(verify_ssl)
            timeout = self._timeout

        probe = QBittorrentClient(
            base_url=new_url,
            username=new_user,
            password=new_pass,
            verify_ssl=new_ssl,
            timeout=timeout,
        )
        probe.login()
        app_ver = probe.get_app_version()

        with self._lock:
            self._base_url = probe._base_url
            self._username = probe._username
            self._password = probe._password
            self._verify_ssl = probe._verify_ssl
            self._cookie_jar = probe._cookie_jar
            self._opener = probe._opener
            self._webapi_version = probe._webapi_version
            self._session_gen += 1
            self._login_paused_until = 0.0
            self._login_pause_reason = ""

        self._logger.info("Updated qBittorrent connection credentials live (%s).", self._base_url)
        return app_ver

    @property
    def is_v5(self) -> bool:
        if self._webapi_version is None:
            try:
                ver_str = self.get_webapi_version()
                self._webapi_version = _parse_version(ver_str)
            except QBittorrentError:
                self._webapi_version = (2, 0, 0)
        return self._webapi_version >= (2, 11, 0)

    def _request(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: list[tuple[str, str, bytes]] | None = None,
        allow_relogin: bool = True,
    ) -> bytes:
        with self._lock:
            base_url = self._base_url
            opener = self._opener
            timeout = self._timeout
            session_gen = self._session_gen

        url = f"{base_url}{endpoint}"
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None}
            if clean_params:
                url = f"{url}?{urllib.parse.urlencode(clean_params)}"

        headers = {
            "Origin": base_url,
            "Referer": f"{base_url}/",
            "User-Agent": "qBot",
        }
        body: bytes | None = None

        if method.upper() == "POST":
            if files:
                str_fields = {k: str(v) for k, v in (data or {}).items() if v is not None}
                body, content_type = _encode_multipart_formdata(str_fields, files)
                headers["Content-Type"] = content_type
            else:
                clean_data = {k: v for k, v in (data or {}).items() if v is not None}
                body = urllib.parse.urlencode(clean_data).encode("utf-8")
                headers["Content-Type"] = "application/x-www-form-urlencoded"

        req = urllib.request.Request(url=url, data=body, headers=headers, method=method.upper())

        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 403 and allow_relogin and endpoint != "/api/v2/auth/login":
                self._relogin_if_stale(session_gen)
                return self._request(
                    method=method,
                    endpoint=endpoint,
                    params=params,
                    data=data,
                    files=files,
                    allow_relogin=False,
                )
            if exc.code == 403:
                raise QBittorrentAuthError(
                    "qBittorrent authentication failed or IP is banned (HTTP 403)."
                ) from exc
            raise QBittorrentError(
                f"qBittorrent API error {exc.code} on {endpoint}: {exc.reason}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise QBittorrentConnectionError(
                f"Cannot reach qBittorrent at {base_url}: {exc}"
            ) from exc

    def _relogin_if_stale(self, session_gen: int) -> None:
        """Log in again after a 403, unless another thread already did since the request started."""
        with self._lock:
            if self._session_gen != session_gen:
                return
            self._logger.info("qBittorrent session expired (403); re-authenticating...")
            self.login()

    def _get_json(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        raw = self._request("GET", endpoint, params=params)
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise QBittorrentError(f"Invalid JSON response from {endpoint}") from exc

    def _get_text(self, endpoint: str, params: dict[str, Any] | None = None) -> str:
        raw = self._request("GET", endpoint, params=params)
        return raw.decode("utf-8", errors="replace").strip()

    # ---- Authentication and application info ----

    def login(self) -> None:
        with self._lock:
            left = self._login_paused_until - time.monotonic()
            if left > 0:
                if self._login_pause_reason == "banned":
                    raise QBittorrentBannedError(
                        f"qBittorrent banned this IP (HTTP 403); next login attempt in {int(left)}s."
                    )
                raise QBittorrentAuthError(
                    f"qBittorrent rejected the password; logins are paused for {int(left)}s "
                    "(fix the password in the bot's settings)."
                )
            self._cookie_jar.clear()
            try:
                raw = self._request(
                    "POST",
                    "/api/v2/auth/login",
                    data={"username": self._username, "password": self._password},
                    allow_relogin=False,
                )
            except QBittorrentAuthError as exc:
                self._pause_logins("banned", LOGIN_PAUSE_BANNED)
                raise QBittorrentBannedError(
                    "qBittorrent banned this IP after failed logins (HTTP 403)."
                ) from exc
            result = raw.decode("utf-8", errors="replace").strip()
            if result != "Ok.":
                self._pause_logins("wrong_password", LOGIN_PAUSE_WRONG_PASSWORD)
                raise QBittorrentAuthError(
                    f"Login rejected by qBittorrent (response: {result or 'empty'})."
                )
            self._login_paused_until = 0.0
            self._login_pause_reason = ""
            self._session_gen += 1
            self._logger.debug("Successfully authenticated with qBittorrent.")
            try:
                raw_ver = self._request("GET", "/api/v2/app/webapiVersion", allow_relogin=False)
                self._webapi_version = _parse_version(raw_ver.decode("utf-8", errors="replace"))
            except QBittorrentError:
                self._webapi_version = (2, 0, 0)

    def _pause_logins(self, reason: str, seconds: float) -> None:
        self._login_paused_until = time.monotonic() + seconds
        self._login_pause_reason = reason
        self._logger.warning("qBittorrent login failed (%s); no new login for %ds.", reason, int(seconds))

    def login_pause(self) -> tuple[str, int]:
        """("wrong_password" | "banned" | "", seconds left) — why logins are paused right now."""
        with self._lock:
            left = int(self._login_paused_until - time.monotonic())
            return (self._login_pause_reason, left) if left > 0 else ("", 0)

    def retry_login(self) -> str:
        """Clear the login pause and log in now (the "Try again" button). Returns the app version."""
        with self._lock:
            self._login_paused_until = 0.0
            self._login_pause_reason = ""
            self.login()
        return self.get_app_version()

    def get_app_version(self) -> str:
        return self._get_text("/api/v2/app/version")

    def get_webapi_version(self) -> str:
        return self._get_text("/api/v2/app/webapiVersion")

    def get_preferences(self) -> dict[str, Any]:
        return self._get_json("/api/v2/app/preferences")

    def set_preferences(self, prefs: dict[str, Any]) -> None:
        if prefs:
            self._request("POST", "/api/v2/app/setPreferences", data={"json": json.dumps(prefs)})

    def get_main_log(
        self,
        normal: bool = True,
        info: bool = True,
        warning: bool = True,
        critical: bool = True,
        last_known_id: int = -1,
    ) -> list[dict[str, Any]]:
        params = {
            "normal": "true" if normal else "false",
            "info": "true" if info else "false",
            "warning": "true" if warning else "false",
            "critical": "true" if critical else "false",
            "last_known_id": int(last_known_id),
        }
        res = self._get_json("/api/v2/log/main", params=params)
        return res if isinstance(res, list) else []

    # ---- Transfer, speed limits and peer banning ----

    def get_transfer_info(self) -> dict[str, Any]:
        return self._get_json("/api/v2/transfer/info")

    def get_speed_limits_mode(self) -> bool:
        return self._get_text("/api/v2/transfer/speedLimitsMode") == "1"

    def toggle_speed_limits_mode(self) -> None:
        self._request("POST", "/api/v2/transfer/toggleSpeedLimitsMode")

    def set_global_download_limit(self, limit_bytes_per_sec: int) -> None:
        self._request(
            "POST",
            "/api/v2/transfer/setDownloadLimit",
            data={"limit": max(0, int(limit_bytes_per_sec))},
        )

    def set_global_upload_limit(self, limit_bytes_per_sec: int) -> None:
        self._request(
            "POST",
            "/api/v2/transfer/setUploadLimit",
            data={"limit": max(0, int(limit_bytes_per_sec))},
        )

    def get_torrent_peers(self, torrent_hash: str) -> dict[str, Any]:
        res = self._get_json("/api/v2/sync/torrentPeers", params={"hash": torrent_hash.strip()})
        return res if isinstance(res, dict) else {}

    def ban_peers(self, peers: str | Iterable[str]) -> None:
        peer_str = peers if isinstance(peers, str) else "|".join(str(p).strip() for p in peers if str(p).strip())
        if not peer_str:
            return
        self._request("POST", "/api/v2/transfer/banPeers", data={"peers": peer_str})

    # ---- Torrent listing, details and categories ----

    def get_torrents(
        self,
        filter_state: str | None = None,
        category: str | None = None,
        sort: str = "added_on",
        reverse: bool = True,
        hashes: str | Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        if filter_state == "paused" and self.is_v5:
            filter_state = "stopped"
        elif filter_state == "stopped" and not self.is_v5:
            filter_state = "paused"

        params: dict[str, Any] = {
            "filter": filter_state,
            "category": category,
            "sort": sort,
            "reverse": "true" if reverse else "false",
        }
        if hashes is not None:
            params["hashes"] = _join_hashes(hashes)
        return self._get_json("/api/v2/torrents/info", params=params) or []

    def sync_maindata(self, rid: int = 0) -> dict[str, Any]:
        """Incremental state since response `rid` (0 = everything): /api/v2/sync/maindata.

        The answer holds only what changed: "torrents" {hash: changed fields}, "torrents_removed",
        "full_update" and the next "rid". core/torrent_sync.py merges it into a full torrent list.
        """
        data = self._get_json("/api/v2/sync/maindata", params={"rid": max(0, int(rid))})
        return data if isinstance(data, dict) else {}

    def get_torrent(self, torrent_hash: str) -> dict[str, Any] | None:
        cleaned = str(torrent_hash or "").strip()
        if not cleaned:
            return None
        items = self._get_json("/api/v2/torrents/info", params={"hashes": cleaned}) or []
        return items[0] if items else None

    def get_torrent_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self._get_json("/api/v2/torrents/trackers", params={"hash": torrent_hash}) or []

    def get_torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self._get_json("/api/v2/torrents/files", params={"hash": torrent_hash}) or []

    def get_categories(self) -> dict[str, Any]:
        return self._get_json("/api/v2/torrents/categories") or {}

    def create_category(self, category: str, save_path: str = "") -> None:
        self._request(
            "POST",
            "/api/v2/torrents/createCategory",
            data={"category": category.strip(), "savePath": save_path.strip()},
        )

    def edit_category(self, category: str, save_path: str) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/editCategory",
            data={"category": category.strip(), "savePath": save_path.strip()},
        )

    def remove_categories(self, categories: str | Iterable[str]) -> None:
        cat_str = (
            categories.strip()
            if isinstance(categories, str)
            else "\n".join(str(c).strip() for c in categories if str(c).strip())
        )
        if not cat_str:
            return
        self._request(
            "POST",
            "/api/v2/torrents/removeCategories",
            data={"categories": cat_str},
        )

    def get_tags(self) -> list[str]:
        res = self._get_json("/api/v2/torrents/tags")
        return [str(x) for x in res] if isinstance(res, list) else []

    # ---- Adding torrents ----

    def _build_add_fields(
        self,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
        sequential: bool = False,
        first_last_piece_prio: bool = False,
    ) -> dict[str, str]:
        fields: dict[str, str] = {}
        if save_path:
            fields["savepath"] = save_path
        if category:
            fields["category"] = category
        if paused:
            fields["stopped" if self.is_v5 else "paused"] = "true"
        if sequential:
            fields["sequentialDownload"] = "true"
        if first_last_piece_prio:
            fields["firstLastPiecePrio"] = "true"
        return fields

    def add_magnet(
        self,
        urls: str,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
        sequential: bool = False,
        first_last_piece_prio: bool = False,
    ) -> bool:
        fields = self._build_add_fields(
            save_path=save_path,
            category=category,
            paused=paused,
            sequential=sequential,
            first_last_piece_prio=first_last_piece_prio,
        )
        fields["urls"] = urls
        raw = self._request("POST", "/api/v2/torrents/add", data=fields)
        return add_succeeded(raw)

    def add_torrent_file(
        self,
        filename: str,
        content: bytes,
        save_path: str = "",
        category: str = "",
        paused: bool = False,
        sequential: bool = False,
        first_last_piece_prio: bool = False,
    ) -> bool:
        fields = self._build_add_fields(
            save_path=save_path,
            category=category,
            paused=paused,
            sequential=sequential,
            first_last_piece_prio=first_last_piece_prio,
        )
        raw = self._request(
            "POST",
            "/api/v2/torrents/add",
            data=fields,
            files=[("torrents", filename, content)],
        )
        return add_succeeded(raw)

    # ---- Torrent control, rename, location, category/tags, queue and trackers ----

    def pause_torrents(self, hashes: str | Iterable[str]) -> None:
        endpoint = "/api/v2/torrents/stop" if self.is_v5 else "/api/v2/torrents/pause"
        self._request("POST", endpoint, data={"hashes": _join_hashes(hashes)})

    def resume_torrents(self, hashes: str | Iterable[str]) -> None:
        endpoint = "/api/v2/torrents/start" if self.is_v5 else "/api/v2/torrents/resume"
        self._request("POST", endpoint, data={"hashes": _join_hashes(hashes)})

    def delete_torrents(
        self, hashes: str | Iterable[str], delete_files: bool = False
    ) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/delete",
            data={
                "hashes": _join_hashes(hashes),
                "deleteFiles": "true" if delete_files else "false",
            },
        )

    def recheck_torrents(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/recheck", data={"hashes": _join_hashes(hashes)})

    def export_torrent(self, torrent_hash: str) -> bytes:
        """.torrent export (qBittorrent 4.5+, WebAPI 2.8.14+).

        qBittorrent answers 409 while the metadata is not there yet (magnet still resolving).
        """
        data = self._request("GET", "/api/v2/torrents/export", params={"hash": torrent_hash.strip()})
        if not data or not data.startswith(b"d"):
            raise QBittorrentError("Export returned no torrent data")
        return data

    def reannounce_torrents(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/reannounce", data={"hashes": _join_hashes(hashes)})

    def force_start_torrents(
        self, hashes: str | Iterable[str], value: bool = True
    ) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/setForceStart",
            data={"hashes": _join_hashes(hashes), "value": "true" if value else "false"},
        )

    def rename_torrent(self, torrent_hash: str, name: str) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/rename",
            data={"hash": torrent_hash.strip(), "name": name.strip()},
        )

    def set_location(self, hashes: str | Iterable[str], location: str) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/setLocation",
            data={"hashes": _join_hashes(hashes), "location": location.strip()},
        )

    def set_category(self, hashes: str | Iterable[str], category: str) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/setCategory",
            data={"hashes": _join_hashes(hashes), "category": category.strip()},
        )

    def add_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        tag_str = tags if isinstance(tags, str) else ",".join(str(t).strip() for t in tags if str(t).strip())
        self._request(
            "POST",
            "/api/v2/torrents/addTags",
            data={"hashes": _join_hashes(hashes), "tags": tag_str},
        )

    def remove_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        tag_str = tags if isinstance(tags, str) else ",".join(str(t).strip() for t in tags if str(t).strip())
        self._request(
            "POST",
            "/api/v2/torrents/removeTags",
            data={"hashes": _join_hashes(hashes), "tags": tag_str},
        )

    def top_priority(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/topPrio", data={"hashes": _join_hashes(hashes)})

    def bottom_priority(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/bottomPrio", data={"hashes": _join_hashes(hashes)})

    def increase_priority(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/increasePrio", data={"hashes": _join_hashes(hashes)})

    def decrease_priority(self, hashes: str | Iterable[str]) -> None:
        self._request("POST", "/api/v2/torrents/decreasePrio", data={"hashes": _join_hashes(hashes)})

    def add_trackers(self, torrent_hash: str, urls: Iterable[str]) -> None:
        cleaned = [str(u).strip() for u in urls if str(u).strip()]
        if not cleaned:
            return
        self._request(
            "POST",
            "/api/v2/torrents/addTrackers",
            data={"hash": torrent_hash.strip(), "urls": "\n".join(cleaned)},
        )

    def set_file_priority(
        self, torrent_hash: str, file_ids: Iterable[int], priority: int
    ) -> None:
        joined_ids = "|".join(str(fid) for fid in file_ids)
        self._request(
            "POST",
            "/api/v2/torrents/filePrio",
            data={"hash": torrent_hash, "id": joined_ids, "priority": int(priority)},
        )

    def set_torrent_download_limit(
        self, hashes: str | Iterable[str], limit_bytes_per_sec: int
    ) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/setDownloadLimit",
            data={"hashes": _join_hashes(hashes), "limit": max(0, int(limit_bytes_per_sec))},
        )

    def set_torrent_upload_limit(
        self, hashes: str | Iterable[str], limit_bytes_per_sec: int
    ) -> None:
        self._request(
            "POST",
            "/api/v2/torrents/setUploadLimit",
            data={"hashes": _join_hashes(hashes), "limit": max(0, int(limit_bytes_per_sec))},
        )

    # ---- RSS feeds and auto-download rules ----

    def get_rss_items(self, with_data: bool = False) -> dict[str, Any]:
        return (
            self._get_json(
                "/api/v2/rss/items",
                params={"withData": "true" if with_data else "false"},
            )
            or {}
        )

    def add_rss_feed(self, url: str, path: str = "") -> None:
        self._request("POST", "/api/v2/rss/addFeed", data={"url": url, "path": path})

    def remove_rss_item(self, path: str) -> None:
        self._request("POST", "/api/v2/rss/removeItem", data={"path": path})

    def get_rss_rules(self) -> dict[str, Any]:
        res = self._get_json("/api/v2/rss/rules")
        return res if isinstance(res, dict) else {}

    def set_rss_rule(self, rule_name: str, rule_def: dict[str, Any]) -> None:
        self._request(
            "POST",
            "/api/v2/rss/setRule",
            data={
                "ruleName": rule_name.strip(),
                "ruleDef": json.dumps(rule_def, ensure_ascii=False),
            },
        )

    def remove_rss_rule(self, rule_name: str) -> None:
        self._request("POST", "/api/v2/rss/removeRule", data={"ruleName": rule_name.strip()})

    # ---- qBittorrent's built-in search engine API ----

    def get_search_plugins(self) -> list[dict[str, Any]]:
        res = self._get_json("/api/v2/search/plugins")
        return res if isinstance(res, list) else []

    def start_search(
        self, pattern: str, plugins: str = "enabled", category: str = "all"
    ) -> int:
        raw = self._request(
            "POST",
            "/api/v2/search/start",
            data={"pattern": pattern.strip(), "plugins": plugins, "category": category},
        )
        data = json.loads(raw.decode("utf-8"))
        return int(data["id"])

    def get_search_status(self, job_id: int) -> list[dict[str, Any]]:
        res = self._get_json("/api/v2/search/status", params={"id": int(job_id)})
        return res if isinstance(res, list) else []

    def get_search_results(
        self, job_id: int, limit: int = 30, offset: int = 0
    ) -> dict[str, Any]:
        res = self._get_json(
            "/api/v2/search/results",
            params={"id": int(job_id), "limit": int(limit), "offset": int(offset)},
        )
        return res if isinstance(res, dict) else {"results": [], "status": "Stopped", "total": 0}

    def stop_search(self, job_id: int) -> None:
        self._request("POST", "/api/v2/search/stop", data={"id": int(job_id)})

    def delete_search(self, job_id: int) -> None:
        self._request("POST", "/api/v2/search/delete", data={"id": int(job_id)})
