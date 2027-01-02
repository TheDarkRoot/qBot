"""The bot's web server: the WebUI, the Telegram Mini App and time-limited download links.

Zero-dependency (stdlib http.server). It binds locally (127.0.0.1 by default) and KeenDNS proxies the
public HTTPS domain to it, so the box is never directly exposed.

* `/` and `/ui/...`: the WebUI (handlers/webui). A session cookie, HttpOnly and SameSite=Strict, names who is
  asking; every request also carries a header that a page of another site cannot send.
* `/app...`: the Mini App (handlers/miniapp). Telegram's signature opens a session that lives in the page.
* `/d/<token>`: one file or folder behind a signed link that runs out. FileManager confines it to its roots.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import ParseResult, parse_qs, quote, unquote, urlparse

from core.filemanager import FileManager, FileManagerError
from core.net import Once
from core.notify_buttons import set_web_url

if TYPE_CHECKING:
    from handlers.miniapp.app import Page


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_download_token(secret: str, path: str, expires_at: int) -> str:
    """A compact, URL-safe, passwordless download token: HMAC-SHA256 over the file path and its expiry.

    Format: ``<b64url(exp:path)>.<b64url(sig[:18])>``. The signature covers both the path and the expiry,
    so a link cannot be pointed at another file or kept alive past its deadline without the secret."""
    payload = _b64u(f"{int(expires_at)}:{path}".encode())
    sig = _b64u(hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).digest()[:18])
    return f"{payload}.{sig}"


# What a browser may show itself (the router has no mime.types file to ask).
_MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
          ".avif": "image/avif", ".heic": "image/heic", ".heif": "image/heif", ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
          ".mkv": "video/x-matroska", ".webm": "video/webm", ".3gp": "video/3gpp", ".ts": "video/mp2t", ".avi": "video/x-msvideo",
          ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}


def byte_range(header: str, size: int) -> tuple[int, int] | None:
    """(first, last) of a "bytes=a-b" header; None: send everything; (-1, -1): outside the file."""
    m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", header.strip())
    if m is None or not (m[1] or m[2]):
        return None
    if not m[1]:
        first, last = max(0, size - int(m[2])), size - 1
    else:
        first, last = int(m[1]), min(int(m[2] or size - 1), size - 1)
    return (first, last) if first <= last else (-1, -1)


def verify_download_token(secret: str, token: str, now: float) -> str | None:
    """Return the path a token grants, or None when the signature is wrong, malformed or expired."""
    if not secret or "." not in token or not token.isascii():
        return None
    payload, _, sig = token.partition(".")
    expect = _b64u(hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).digest()[:18])
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        exp_s, path = _b64u_dec(payload).decode().split(":", 1)
        if now > int(exp_s):
            return None
    except (ValueError, UnicodeDecodeError, base64.binascii.Error):  # type: ignore[attr-defined]
        return None
    return path

_SESSION_COOKIE = "qbot_ui"
_DEVICE_COOKIE = "qbot_dev"
_UI_HEADER = "X-QBot"            # set by the WebUI's own scripts; a form or a link on another site cannot add it


class WebFileServer:
    """Starts/stops the threaded HTTP server and holds the shared state the handler uses."""

    def __init__(self, cfg: dict[str, Any], filemanager: FileManager, logger: logging.Logger) -> None:
        self.cfg = cfg
        self.fm = filemanager
        self.logger = logger
        self.link_secret = str(cfg.get("link_secret") or "")
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lan_httpd: ThreadingHTTPServer | None = None   # second listener, only with a local address
        self.lan_error = ""
        self.once = Once()
        self.links = True       # /d/ links; off together with the File Manager
        self.mini: Any = None   # handlers.miniapp.MiniApp when web.mini_app is on
        self.ui: Any = None     # handlers.webui.WebUi

    def start(self) -> bool:
        host = str(self.cfg.get("host") or "127.0.0.1")
        port = int(self.cfg.get("port") or 7268)
        try:
            self._httpd = _QBotHTTPServer((host, port), _Handler)
        except OSError as exc:
            self.logger.error("Web server could not bind %s:%s: %s", host, port, exc)
            return False
        self._httpd.app = self
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="qbot-web", daemon=True)
        self._thread.start()
        self.logger.info("Web server listening on %s:%s", host, port)
        self._start_lan(host, port)
        return True

    def _start_lan(self, host: str, port: int) -> None:
        """Also listen on the router's own LAN address when web.lan_url names one (v2.43.2).

        The main listener stays on loopback, which a phone on the home network can never reach. Only that
        one private address is added, never 0.0.0.0, so the server does not appear on the WAN side."""
        lan = lan_bind_address(self.cfg, port)
        if lan is None or host not in ("127.0.0.1", "localhost"):
            return
        try:
            self._lan_httpd = _QBotHTTPServer(lan, _Handler)
        except OSError as exc:
            self.lan_error = f"{lan[0]}:{lan[1]}: {exc}"
            self.logger.error("Web server could not bind the LAN address %s", self.lan_error)
            return
        self._lan_httpd.app = self
        threading.Thread(target=self._lan_httpd.serve_forever, name="qbot-web-lan", daemon=True).start()
        self.logger.info("Web server also listening on %s:%s", *lan)

    def join(self, timeout: float | None = None) -> None:
        self.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def shutdown(self) -> None:
        for httpd in (self._httpd, self._lan_httpd):
            if httpd is not None:
                try:
                    httpd.shutdown()
                    httpd.server_close()
                except OSError:
                    pass
        self._httpd = self._lan_httpd = None


class WebController:
    """Starts, stops and restarts the web server while qBot runs (v2.43.2), so a change made in the
    settings menu works at once instead of after a restart."""

    def __init__(self, section: Callable[[], dict[str, Any]], filemanager: FileManager, logger: logging.Logger,
                 save_secret: Callable[[str], None]) -> None:
        self._section, self._fm, self._logger, self._save_secret = section, filemanager, logger, save_secret
        self._lock = threading.Lock()
        self.server: WebFileServer | None = None
        self.links = True
        self.mini: Any = None   # attached by main.py; served only while web.mini_app is on
        self.ui: Any = None     # attached by main.py; runs on its own accounts, whatever web.enabled says

    @property
    def running(self) -> bool:
        return self.server is not None

    @property
    def lan_error(self) -> str:
        return self.server.lan_error if self.server is not None else ""

    def apply(self) -> bool:
        """Bring the server in line with the settings; True when it is running afterwards."""
        with self._lock:
            if self.server is not None:
                self.server.shutdown()
                self.server = None
            cfg = self._section()
            wanted = bool(cfg.get("enabled") and cfg.get("password"))
            own = self.ui is not None and (self.ui.store.active or self.ui.waits_for_code)
            if not wanted and not own:
                set_web_url("")
                return False
            if not cfg.get("link_secret"):   # mint the shared secret for passwordless links once
                cfg["link_secret"] = secrets.token_urlsafe(32)
                self._save_secret(cfg["link_secret"])
            server = WebFileServer(cfg, self._fm, self._logger)
            server.mini = self.mini if wanted and cfg.get("mini_app") else None
            server.ui = self.ui
            server.links = self.links
            if server.start():
                self.server = server
            set_web_url(str(cfg.get("public_url") or cfg.get("lan_url") or "") if own and self.server is not None else "")
            return self.server is not None

    def join(self, timeout: float | None = None) -> None:
        with self._lock:
            if self.server is not None:
                self.server.join(timeout)
                self.server = None


def lan_bind_address(cfg: dict[str, Any], default_port: int) -> tuple[str, int] | None:
    """(ip, port) of web.lan_url when it is a private IPv4 address, else None."""
    try:
        parts = urlparse(str(cfg.get("lan_url") or ""))
        ip = ipaddress.ip_address(parts.hostname or "")
        port = parts.port or default_port
    except ValueError:
        return None
    if ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_unspecified:
        return None
    return str(ip), port


class _QBotHTTPServer(ThreadingHTTPServer):
    """A ThreadingHTTPServer that carries the WebFileServer so the handler can reach shared state."""

    app: WebFileServer
    daemon_threads = True
    request_queue_size = 32   # a page asks for several things at once; the default of 5 made some of them wait

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A phone that left the page in the middle of an answer is no error worth a traceback."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server_version = "qBot"
    protocol_version = "HTTP/1.1"
    timeout = 120   # a silent connection must not hold a thread (and router memory) for ever; a paused video asks again
    _play = False

    @property
    def app(self) -> WebFileServer:
        return self.server.app  # type: ignore[attr-defined]

    # ---- small helpers ----
    def _client(self) -> str:
        return self.client_address[0] if self.client_address else "?"

    def log_message(self, fmt: str, *args: Any) -> None:  # route to our logger, quietly
        self.app.logger.debug("web %s - %s", self._client(), fmt % args)

    def _cookies(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k] = v
        return out

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8",
              extra: list[tuple[str, str]] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if not any(k == "Content-Security-Policy" for k, _v in (extra or [])):   # the Mini App names its own frames
            self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if not any(k == "Cache-Control" for k, _v in (extra or [])):
            self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ---- routing ----
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path
        if route.startswith("/d/") and self.app.links:   # passwordless, time-limited HMAC link (no session)
            self._play = parsed.query == "play"
            self._api_link_download(route[3:], parsed.query)
            return
        if self._mini_route("GET", parsed) or self._ui_route("GET", parsed):
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if self._mini_route("POST", parsed) or self._ui_route("POST", parsed):
            return
        self._send(404, b"not found", "text/plain; charset=utf-8", [("Connection", "close")])   # the body stays unread

    # ---- WebUI ----
    def _origin(self) -> str:
        """Scheme and host the browser used. KeenDNS and other proxies on this device name them in headers."""
        proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() if self._behind_proxy() else ""
        host = self.headers.get("Host", "").strip()
        return f"{proto if proto in ('http', 'https') else 'http'}://{host}" if re.fullmatch(r"[\w.:\[\]-]{1,255}", host) else ""

    def _behind_proxy(self) -> bool:
        return self._client() in ("127.0.0.1", "::1")

    def _visitor(self) -> str:
        """The visitor's address; "" when a proxy on this device (KeenDNS) does not name it. The proxy adds it as
        the last one, and one that hands requests on may add this device itself after it. Nobody else is believed."""
        if not self._behind_proxy():
            return self._client()
        for seen in [*reversed(self.headers.get("X-Forwarded-For", "").split(",")), self.headers.get("X-Real-IP", "")]:
            try:
                addr = ipaddress.ip_address(seen.strip().strip("[]"))
            except ValueError:
                continue
            if not addr.is_loopback:
                return str(addr)
        return ""

    def _from_own_page(self, base: str) -> bool:
        """The header above already keeps other sites out; this is the second lock. The browser says itself whether
        a request is the page's own, which stays right when a proxy (KeenDNS) replaces the Host header."""
        origin = self.headers.get("Origin", "")
        if not origin or self.headers.get("Sec-Fetch-Site", "") == "same-origin":
            return True
        known = [base, str(self.app.cfg.get("public_url") or ""), str(self.app.cfg.get("lan_url") or "")]
        return urlparse(origin).netloc.lower() in {urlparse(k).netloc.lower() for k in known if k}

    def _ui_route(self, method: str, parsed: ParseResult) -> bool:
        """Answer / and /ui/*; False for every other address (and while the WebUI is switched off)."""
        ui, route = self.app.ui, parsed.path
        if ui is None or not (route in ("/", "/index.html", "/sw.js", "/manifest.webmanifest") or route.startswith("/ui/")):
            return False
        if not ui.store.active and not ui.open_for_setup and not ui.store.empty:   # switched off with webui.py
            return False
        self.close_connection = True
        if route.startswith("/ui/s/"):
            self._send_shared(ui.shared(route[len("/ui/s/"):]), parsed.query == "dl")
            return True
        if (part := ui.app_file(route)) is not None:   # what makes the page an app on a phone
            self._send(200, part[1], part[0], [("Connection", "close"), ("Cache-Control", "no-cache" if route[1:3] != "ui" else "max-age=604800")])
            return True
        if route == "/ui/app":   # the Android app itself, not the page in it: it proves with its own key who it is
            asked = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            code, obj = ui.apps.ask(asked, self.headers.get("Host", "").strip(), self.headers.get("User-Agent", ""), self._visitor()) if ui.store.active else (404, {"error": "gone"})
            self._send_mini(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            return True
        if not route.startswith("/ui/api/"):
            self._send_page(ui.page())
            return True
        from handlers.webui.app import MAX_ENTRY_BODY, Visit
        name, body, cookies = route[len("/ui/api/"):], b"", self._cookies()
        base = self._origin()
        if self.headers.get(_UI_HEADER) != "1" or not self._from_own_page(base):
            self._send_mini(403, b'{"error": "forbidden"}')
            return True
        visit = Visit(cookies.get(_SESSION_COOKIE, ""), cookies.get(_DEVICE_COOKIE, ""), self._visitor(), self.headers.get("User-Agent", ""), base)
        if method == "POST":
            limit = MAX_ENTRY_BODY
            if name not in ui.ENTRY:
                if ui.signed_in(visit) is None:   # nobody unknown sends us a body
                    self._send_mini(401, b'{"error": "auth"}')
                    return True
                limit = ui.MAX_BODY.get(name, ui.DEFAULT_BODY)
            length = self._length()
            if not 0 <= length <= limit:
                self._send_mini(413, b'{"error": "too_big"}')
                return True
            body = self.rfile.read(length)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        found = self.app.once.run(self._once_key(method, "" if name in ui.ENTRY else visit.token), lambda: ui.answer(method, name, query, visit, body))
        code, obj, jar = found or (409, {"error": "busy"}, {})
        secure = "; Secure" if base.startswith("https:") else ""
        ages = {k: "; Max-Age=0" if age < 0 else f"; Max-Age={age}" if age else "" for k, (_v, age) in jar.items()}
        names = {"session": _SESSION_COOKIE, "device": _DEVICE_COOKIE}
        self._send_mini(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                        extra=[("X-Run", ui.boot), *[("Set-Cookie", f"{names[k]}={v}; Path=/; HttpOnly; SameSite=Strict{ages[k]}{secure}") for k, (v, _age) in jar.items()]])
        return True

    def _length(self) -> int:
        try:
            return int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return -1

    def _send_shared(self, found: tuple[str | bytes, str] | None, download: bool) -> None:
        """A text or file one of the apps offers behind a short-lived link."""
        data, filename = found or (b"", "")
        extra = [("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")] if data and download else []
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._send_mini(200 if raw else 404, raw or b"not found",
                        "text/plain; charset=utf-8" if isinstance(data, str) or not raw else "application/octet-stream", extra)

    # ---- Telegram Mini App ----
    def _mini_route(self, method: str, parsed: ParseResult) -> bool:
        """Answer /app and /app/api/*; False for every other address (and while the Mini App is off)."""
        mini, route = self.app.mini, parsed.path
        if mini is None or not (route in ("/app", "/app/") or route.startswith(("/app/api/", "/app/s/"))):
            return False
        self.close_connection = True   # a proxy that keeps connections open must not hold a thread each
        if route.startswith("/app/s/"):   # a text (set-up script, terminal output) behind a short-lived link
            self._send_shared(mini.shared(route[len("/app/s/"):]), parsed.query == "dl")
            return True
        if not route.startswith("/app/api/"):
            self._send_page(mini.page())
            return True
        name, body = route[len("/app/api/"):], b""
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        token = token if scheme == "Bearer" else ""
        if method == "POST":
            length = self._length()
            if name != "login" and mini.sessions.get(token) is None:   # nobody unknown sends us a body
                self._send_mini(401, b'{"error": "auth"}')
                return True
            if not 0 <= length <= mini.MAX_BODY.get(name, mini.DEFAULT_BODY):
                self._send_mini(413, b'{"error": "too_big"}')
                return True
            body = self.rfile.read(length)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        code, obj = self.app.once.run(self._once_key(method, token), lambda: mini.handle(method, name, query, token, body)) or (409, {"error": "busy"})
        self._send_mini(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), extra=[("X-Run", mini.boot)])
        return True

    def _send_page(self, page: Page) -> None:
        """A whole app: "not modified" when the browser has this very version."""
        headers = [*page.headers, ("Connection", "close"), ("Vary", "Accept-Encoding"), ("Cache-Control", "no-cache")]
        if dict(page.headers)["ETag"] in self.headers.get("If-None-Match", ""):
            self._send(304, b"", "text/html; charset=utf-8", headers)
        elif "gzip" in self.headers.get("Accept-Encoding", ""):
            self._send(200, page.body, "text/html; charset=utf-8", [*headers, ("Content-Encoding", "gzip")])
        else:
            self._send(200, gzip.decompress(page.body), "text/html; charset=utf-8", headers)

    def _once_key(self, method: str, who: str) -> str:
        """The page's key for a request it may send again, tied to the session."""
        key = self.headers.get("X-Once", "")
        return f"{who}:{key}" if method == "POST" and who and re.fullmatch(r"[A-Za-z0-9]{8,40}", key) else ""

    def _send_mini(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
                   extra: list[tuple[str, str]] | None = None) -> None:
        headers = [*(extra or []), ("Connection", "close"), ("Vary", "Accept-Encoding")]
        if len(body) > 1400 and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 4)
            headers.append(("Content-Encoding", "gzip"))
        self._send(code, body, ctype, headers)

    # ---- signed links ----
    def _api_link_download(self, token: str, how: str = "") -> None:
        """Serve a file (or a folder as a zip) named by a valid HMAC link token, no login. Invalid → 403."""
        path = verify_download_token(self.app.link_secret, unquote(token), time.time())
        if path is None:
            self._send(403, b"link invalid or expired")
            return
        try:
            real = self.app.fm.resolve(path)   # validates the path is inside a managed root
        except FileManagerError as exc:
            self._send(404 if exc.code == "not_found" else 400, exc.code.encode("utf-8"))
            return
        if os.path.isdir(real):   # v2.43.1: folder links stream a zip of the folder
            self._stream_zip(real)
            return
        try:
            real, size = self.app.fm.open_for_download(path)
        except FileManagerError as exc:
            self._send(404 if exc.code == "not_found" else 400, exc.code.encode("utf-8"))
            return
        if how in ("vlc", "m3u"):
            self._send_player(real, "/d/" + token, how)
            return
        self._stream_file(real, size)

    def _send_player(self, real: str, rel: str, how: str) -> None:
        """Hand a file over to VLC: Telegram's own window may not open other apps, so this small page does it.
        A computer gets a playlist, which opens in the player."""
        url, name = (str(self.app.cfg.get("public_url") or "").rstrip("/") or self._origin()) + rel, os.path.basename(real)
        if how == "m3u":
            self._send(200, f"#EXTM3U\n#EXTINF:-1,{name}\n{url}\n".encode(), "audio/x-mpegurl; charset=utf-8",
                       [("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}.m3u")])
            return
        agent, (scheme, _, rest) = self.headers.get("User-Agent", ""), url.partition("://")
        if "Android" in agent:
            to = f"intent://{rest}#Intent;scheme={scheme};package=org.videolan.vlc;type=video/*;end"
        elif re.search("iPhone|iPad", agent):
            to = f"vlc-x-callback://x-callback-url/stream?url={quote(url, safe='')}"
        else:
            to = rel + "?m3u"
        page = f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>qBot</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-content:center;gap:14px;padding:24px;box-sizing:border-box;background:#080c1c;color:#eef1fb;font:600 17px system-ui,sans-serif;text-align:center}}
b{{overflow-wrap:anywhere}}a{{display:block;padding:17px 30px;border-radius:18px;text-decoration:none;color:#fff;background:linear-gradient(135deg,#f59e0b,#ea580c)}}a+a{{background:#1a2347}}</style>
<b>{escape(name)}</b><a href="{escape(to)}">&#9654;&#65038; VLC</a><a href="{escape(rel)}">&#8595;</a>"""
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8", [
            ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"), ("Referrer-Policy", "no-referrer")])

    def _stream_zip(self, root: str) -> None:
        """Stream a folder as a zip (v2.43.1). ZIP_STORED keeps CPU low on a weak router; files are read in
        chunks, so the whole tree never sits in RAM. No Content-Length — the connection closes at the end."""
        import zipfile
        base = os.path.basename(root.rstrip("/")) or "folder"
        self.close_connection = True   # streamed body with no Content-Length: signal end by closing
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(base + '.zip')}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command == "HEAD":
                return
            parent = os.path.dirname(root.rstrip("/"))
            with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
                for dirpath, _dirs, files in os.walk(root):
                    for name in files:
                        full = os.path.join(dirpath, name)
                        if not os.path.isfile(full) or os.path.islink(full):
                            continue   # a link could point outside the shared folder; pipes would hang
                        try:
                            zf.write(full, os.path.relpath(full, parent))
                        except OSError:
                            continue
        except (OSError, ConnectionError):
            pass

    def _stream_file(self, real: str, size: int) -> None:
        name = os.path.basename(real) or "download"
        try:
            fh = open(real, "rb")
        except OSError:
            self._send(500, b"io error")
            return
        kind = _MEDIA.get(os.path.splitext(name)[1].lower(), "")
        play = self._play and bool(kind)   # shown by the Mini App itself
        part = byte_range(self.headers.get("Range", ""), size)
        try:
            if part == (-1, -1):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            first, last = part or (0, size - 1)
            left = last - first + 1
            self.send_response(206 if part else 200)
            self.send_header("Content-Type", kind if play else "application/octet-stream")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Accept-Ranges", "bytes")   # seeking in a video, and going on with a broken download
            if part:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.send_header("Content-Length", str(left))
            self.send_header("Content-Disposition", ("inline" if play else "attachment") + f"; filename*=UTF-8''{quote(name)}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                fh.seek(first)
                while left > 0:
                    chunk = fh.read(min(262144, left))
                    if not chunk:
                        self.close_connection = True   # the file got shorter meanwhile
                        break
                    left -= len(chunk)
                    self.wfile.write(chunk)
        except (OSError, ConnectionError):
            pass
        finally:
            fh.close()
