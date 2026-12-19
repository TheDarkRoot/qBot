"""Optional web File Manager (v2.35), reached from outside through KeenDNS.

Zero-dependency (stdlib http.server). It binds locally (127.0.0.1 by default) and KeenDNS proxies the
public HTTPS domain to it, so the box is never directly exposed. Security is built in, not optional:

* it refuses to start without a password;
* access needs a session cookie issued only after a correct password; the cookie is HttpOnly + SameSite=Strict;
* every mutating request carries a CSRF token that is embedded in the authed page and thus unreadable
  cross-origin, so a hostile site cannot forge writes;
* failed logins are rate-limited per client address with a lockout;
* all filesystem work goes through core.filemanager.FileManager, which confines paths to the roots and
  blocks symlink escapes.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from core.filemanager import FileManager, FileManagerError

_SESSION_COOKIE = "qbot_session"
_LOGIN_WINDOW_SEC = 300.0
_UPLOAD_MAX_BYTES = 2 * 1024 * 1024 * 1024   # 2 GiB cap for a single uploaded file


class _Sessions:
    """Opaque session tokens with an expiry and a per-session CSRF token."""

    def __init__(self, ttl_sec: float) -> None:
        self._ttl = ttl_sec
        self._lock = threading.Lock()
        self._store: dict[str, dict[str, Any]] = {}

    def create(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        with self._lock:
            self._store[token] = {"csrf": csrf, "expires": time.monotonic() + self._ttl}
        return token, csrf

    def get(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        with self._lock:
            data = self._store.get(token)
            if not data:
                return None
            if data["expires"] < time.monotonic():
                self._store.pop(token, None)
                return None
            return dict(data)

    def drop(self, token: str) -> None:
        with self._lock:
            self._store.pop(token, None)


class _LoginLimiter:
    """Rate-limits failed logins per client address."""

    def __init__(self, max_attempts: int, window_sec: float = _LOGIN_WINDOW_SEC) -> None:
        self._max = max(1, max_attempts)
        self._window = window_sec
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}

    def blocked(self, addr: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._fails.get(addr, []) if now - t < self._window]
            self._fails[addr] = hits
            return len(hits) >= self._max

    def record_fail(self, addr: str) -> None:
        with self._lock:
            self._fails.setdefault(addr, []).append(time.monotonic())

    def reset(self, addr: str) -> None:
        with self._lock:
            self._fails.pop(addr, None)


class WebFileServer:
    """Starts/stops the threaded HTTP server and holds the shared state the handler uses."""

    def __init__(self, cfg: dict[str, Any], filemanager: FileManager, logger: logging.Logger) -> None:
        self.cfg = cfg
        self.fm = filemanager
        self.logger = logger
        self.password = str(cfg.get("password") or "")
        self.allow_write = bool(cfg.get("allow_write", True)) and filemanager.allow_write
        self.sessions = _Sessions(float(cfg.get("session_ttl_min", 60)) * 60.0)
        self.limiter = _LoginLimiter(int(cfg.get("max_login_attempts", 8)))
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if not self.password:
            self.logger.error("Web File Manager not started: no password set (web.password).")
            return False
        host = str(self.cfg.get("host") or "127.0.0.1")
        port = int(self.cfg.get("port") or 7268)
        try:
            self._httpd = _QBotHTTPServer((host, port), _Handler)
        except OSError as exc:
            self.logger.error("Web File Manager could not bind %s:%s: %s", host, port, exc)
            return False
        self._httpd.app = self
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="qbot-web", daemon=True)
        self._thread.start()
        self.logger.info("Web File Manager listening on %s:%s (write=%s)", host, port, self.allow_write)
        return True

    def join(self, timeout: float | None = None) -> None:
        self.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def shutdown(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except OSError:
                pass
            self._httpd = None

    def check_password(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(given, self.password)


class _QBotHTTPServer(ThreadingHTTPServer):
    """A ThreadingHTTPServer that carries the WebFileServer so the handler can reach shared state."""

    app: WebFileServer
    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    server_version = "qBot"
    protocol_version = "HTTP/1.1"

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

    def _session(self) -> dict[str, Any] | None:
        return self.app.sessions.get(self._cookies().get(_SESSION_COOKIE, ""))

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8",
              extra: list[tuple[str, str]] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def _redirect(self, location: str, extra: list[tuple[str, str]] | None = None) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return b""
        if length <= 0 or length > _UPLOAD_MAX_BYTES:
            return b""
        return self.rfile.read(length)

    def _form(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(self._body().decode("utf-8", errors="replace")).items()}

    def _check_csrf(self, sess: dict[str, Any], given: str) -> bool:
        return bool(given) and hmac.compare_digest(str(given), str(sess.get("csrf", "")))

    # ---- routing ----
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path
        sess = self._session()
        if route in ("/", "/index.html"):
            if sess is None:
                self._send(200, _login_page().encode("utf-8"))
            else:
                self._send(200, _app_page(sess["csrf"], self.app.allow_write).encode("utf-8"))
            return
        if route == "/api/list":
            if sess is None:
                self._json(401, {"error": "auth"})
                return
            self._api_list(parse_qs(parsed.query).get("path", [self.app.fm.default_dir()])[0])
            return
        if route == "/api/download":
            if sess is None:
                self._send(401, b"auth required")
                return
            self._api_download(parse_qs(parsed.query).get("path", [""])[0])
            return
        self._send(404, b"not found")

    def do_POST(self) -> None:
        route = urlparse(self.path).path
        if route == "/login":
            self._do_login()
            return
        sess = self._session()
        if sess is None:
            self._json(401, {"error": "auth"})
            return
        if route == "/logout":
            self.app.sessions.drop(self._cookies().get(_SESSION_COOKIE, ""))
            self._redirect("/", [("Set-Cookie", f"{_SESSION_COOKIE}=; Path=/; Max-Age=0")])
            return
        if route in ("/api/rename", "/api/move", "/api/delete", "/api/mkdir", "/api/upload"):
            if not self.app.allow_write:
                self._json(403, {"error": "readonly"})
                return
            self._mutate(route, sess)
            return
        self._json(404, {"error": "not_found"})

    # ---- auth ----
    def _do_login(self) -> None:
        addr = self._client()
        if self.app.limiter.blocked(addr):
            self._send(429, _login_page(error="locked").encode("utf-8"))
            return
        if not self.app.check_password(self._form().get("password", "")):
            self.app.limiter.record_fail(addr)
            self._send(401, _login_page(error="bad").encode("utf-8"))
            return
        self.app.limiter.reset(addr)
        token, _csrf = self.app.sessions.create()
        ttl = int(self.app.sessions._ttl)
        cookie = f"{_SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={ttl}"
        self._redirect("/", [("Set-Cookie", cookie)])

    # ---- read API ----
    def _api_list(self, path: str) -> None:
        try:
            real, entries = self.app.fm.list_dir(path)
        except FileManagerError as exc:
            self._json(400, {"error": exc.code})
            return
        self._json(200, {"dir": real, "parent": self.app.fm.parent_of(real),
                         "entries": [e.as_dict() for e in entries], "write": self.app.allow_write})

    def _api_download(self, path: str) -> None:
        try:
            real, size = self.app.fm.open_for_download(path)
        except FileManagerError as exc:
            self._send(404 if exc.code == "not_found" else 400, exc.code.encode("utf-8"))
            return
        name = os.path.basename(real) or "download"
        try:
            fh = open(real, "rb")
        except OSError:
            self._send(500, b"io error")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    chunk = fh.read(262144)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (OSError, ConnectionError):
            pass
        finally:
            fh.close()

    # ---- write API ----
    def _mutate(self, route: str, sess: dict[str, Any]) -> None:
        if route == "/api/upload":
            self._api_upload(sess)
            return
        form = self._form()
        if not self._check_csrf(sess, form.get("csrf", "")):
            self._json(403, {"error": "csrf"})
            return
        path = form.get("path", "")
        try:
            if route == "/api/rename":
                self.app.fm.rename(path, form.get("name", ""))
            elif route == "/api/move":
                self.app.fm.move(path, form.get("dest", ""))
            elif route == "/api/delete":
                self.app.fm.delete(path, recursive=form.get("recursive") == "1")
            elif route == "/api/mkdir":
                self.app.fm.make_dir(path, form.get("name", ""))
        except FileManagerError as exc:
            self._json(400, {"error": exc.code})
            return
        self._json(200, {"ok": True})

    def _api_upload(self, sess: dict[str, Any]) -> None:
        # Query params for dir + csrf, the raw body as the file (one per request), name in a header: no
        # multipart parser to get wrong.
        q = parse_qs(urlparse(self.path).query)
        if not self._check_csrf(sess, q.get("csrf", [""])[0]):
            self._json(403, {"error": "csrf"})
            return
        dest_dir = q.get("path", [""])[0]
        name = unquote(self.headers.get("X-Filename", ""))
        try:
            safe = self.app.fm.make_upload_target(dest_dir, name)
        except FileManagerError as exc:
            self._json(400, {"error": exc.code})
            return
        data = self._body()
        try:
            with open(safe, "xb") as fh:   # x: never overwrite
                fh.write(data)
        except FileExistsError:
            self._json(400, {"error": "exists"})
        except OSError:
            self._json(500, {"error": "io_error"})
        else:
            self._json(200, {"ok": True})


def _login_page(error: str = "") -> str:
    msg = {"bad": "Wrong password.", "locked": "Too many attempts. Try again later."}.get(error, "")
    err_html = f'<p class="err">{html.escape(msg)}</p>' if msg else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>qBot File Manager</title><style>
body{{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
.card{{background:#191c22;padding:28px;border-radius:12px;width:280px;box-shadow:0 8px 30px rgba(0,0,0,.4)}}
h1{{font-size:18px;margin:0 0 16px}}input{{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #333;background:#0f1115;color:#e6e6e6;margin-bottom:12px}}
button{{width:100%;padding:10px;border:0;border-radius:8px;background:#3b82f6;color:#fff;font-weight:600;cursor:pointer}}
.err{{color:#f87171;font-size:13px;margin:0 0 10px}}</style></head>
<body><form class="card" method="POST" action="/login">
<h1>🔒 qBot File Manager</h1>{err_html}
<input type="password" name="password" placeholder="Password" autofocus autocomplete="current-password">
<button type="submit">Sign in</button></form></body></html>"""


def _app_page(csrf: str, write: bool) -> str:
    return _APP_HTML.replace("__CSRF__", html.escape(csrf)).replace("__WRITE__", "true" if write else "false")


_APP_HTML = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>qBot File Manager</title><style>
:root{color-scheme:dark}
body{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;margin:0}
header{display:flex;gap:8px;align-items:center;padding:12px 16px;background:#191c22;position:sticky;top:0;flex-wrap:wrap}
header b{font-size:16px}#path{font-family:monospace;color:#9ca3af;font-size:13px;word-break:break-all;flex:1 1 100%}
button,a.btn{background:#262a33;color:#e6e6e6;border:0;border-radius:8px;padding:7px 10px;cursor:pointer;font-size:13px;text-decoration:none;display:inline-block}
button.primary{background:#3b82f6;color:#fff}button.danger{background:#b91c1c;color:#fff}
table{width:100%;border-collapse:collapse}td{padding:9px 12px;border-bottom:1px solid #222}
tr:hover{background:#171a20}.name{cursor:pointer}.dir{color:#60a5fa;font-weight:600}
.size{color:#9ca3af;text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.acts{text-align:right;white-space:nowrap}.acts button{padding:4px 8px;margin-left:4px}
#msg{padding:8px 16px;color:#f87171;min-height:18px}
</style></head><body>
<header>
<b>📁 qBot</b>
<button onclick="up()">⬆️ Up</button>
<button onclick="load(cur)">🔄</button>
<span id="wtools"></span>
<form method="POST" action="/logout" style="margin-left:auto"><button>Sign out</button></form>
<div id="path"></div>
</header>
<div id="msg"></div>
<table><tbody id="rows"></tbody></table>
<script>
const CSRF="__CSRF__", WRITE=__WRITE__;
let cur="";
function esc(s){return s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function hsize(n){if(n<1024)return n+" B";let u=["KB","MB","GB","TB"],i=-1;do{n/=1024;i++}while(n>=1024&&i<3);return n.toFixed(1)+" "+u[i];}
function msg(t){document.getElementById("msg").textContent=t||"";}
async function load(path){
 msg("");
 let r=await fetch("/api/list?path="+encodeURIComponent(path));
 if(r.status===401){location.reload();return;}
 let d=await r.json();
 if(d.error){msg("Error: "+d.error);return;}
 cur=d.dir;document.getElementById("path").textContent=d.dir;
 let rows="";
 for(const e of d.entries){
  const nm=esc(e.name);
  const icon=e.is_dir?"📁":(e.is_link?"🔗":"📄");
  const cls=e.is_dir?"name dir":"name";
  const open=e.is_dir?`load(${JSON.stringify(e.path)})`:`dl(${JSON.stringify(e.path)})`;
  let acts="";
  if(!e.is_dir)acts+=`<button onclick='dl(${JSON.stringify(e.path)})'>⬇️</button>`;
  if(WRITE){
   acts+=`<button onclick='rn(${JSON.stringify(e.path)},${JSON.stringify(e.name)})'>✏️</button>`;
   acts+=`<button onclick='mv(${JSON.stringify(e.path)})'>📦</button>`;
   acts+=`<button class="danger" onclick='del(${JSON.stringify(e.path)},${e.is_dir})'>🗑</button>`;
  }
  rows+=`<tr><td class="${cls}" onclick='${open}'>${icon} ${nm}</td><td class="size">${e.is_dir?"":hsize(e.size)}</td><td class="acts">${acts}</td></tr>`;
 }
 document.getElementById("rows").innerHTML=rows||"<tr><td>(empty)</td></tr>";
 window._parent=d.parent;
}
function up(){if(window._parent)load(window._parent);}
function dl(p){location.href="/api/download?path="+encodeURIComponent(p);}
async function post(url,fields){
 const b=new URLSearchParams({csrf:CSRF,...fields});
 let r=await fetch(url,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body:b});
 let d=await r.json().catch(()=>({error:"http "+r.status}));
 if(d.error){msg("Error: "+d.error);return false;}
 load(cur);return true;
}
function rn(path,name){let n=prompt("New name:",name);if(n)post("/api/rename",{path:path,name:n});}
function del(path,isdir){if(confirm("Delete? This cannot be undone."+(isdir?" (folder and contents)":"")))post("/api/delete",{path:path,recursive:isdir?"1":"0"});}
let moveSrc="";
function mv(path){moveSrc=path;msg("Moving — open a folder and press Paste.");renderTools();}
function paste(){if(moveSrc)post("/api/move",{path:moveSrc,dest:cur}).then(()=>{moveSrc="";renderTools();});}
function mkd(){let n=prompt("New folder name:");if(n)post("/api/mkdir",{path:cur,name:n});}
function upl(){document.getElementById("f").click();}
async function doUpload(ev){
 const f=ev.target.files[0];if(!f)return;msg("Uploading "+f.name+"…");
 let r=await fetch("/api/upload?path="+encodeURIComponent(cur)+"&csrf="+encodeURIComponent(CSRF),
   {method:"POST",headers:{"X-Filename":encodeURIComponent(f.name)},body:f});
 let d=await r.json().catch(()=>({error:"http "+r.status}));
 if(d.error)msg("Error: "+d.error);else{msg("");load(cur);}
 ev.target.value="";
}
function renderTools(){
 let h="";
 if(WRITE){h+=`<button onclick="mkd()">➕ New folder</button> <button onclick="upl()">⬆️ Upload</button> <input id="f" type="file" style="display:none" onchange="doUpload(event)">`;
  if(moveSrc)h+=` <button class="primary" onclick="paste()">📥 Paste here</button> <button onclick="moveSrc='';renderTools();msg('')">✖️</button>`;}
 document.getElementById("wtools").innerHTML=h;
}
renderTools();load("");
</script></body></html>"""
