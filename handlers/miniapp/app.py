"""The Mini App itself: the page, sign-in and the way from a request to its section."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import secrets
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core.auth import Role
from core.config import ConfigError
from core.filemanager import FileManagerError
from core.i18n import is_supported_language
from core.miniapp_auth import AppSession, AppSessions, validate_init_data
from core.security import hash_pin, is_valid_pin_format
from handlers.miniapp.access import AccessSection
from handlers.miniapp.adding import AddSection
from handlers.miniapp.backups import BACKUP_MAX, BackupSection
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes
from handlers.miniapp.computer import ComputerSection
from handlers.miniapp.disks import DiskSection
from handlers.miniapp.divoom import DivoomSection
from handlers.miniapp.downloads import DownloadSection
from handlers.miniapp.extras import ExtrasSection
from handlers.miniapp.feeds import FeedSection
from handlers.miniapp.files import UPLOAD_CHUNK
from handlers.miniapp.finder import FinderSection
from handlers.miniapp.flows import FlowSection
from handlers.miniapp.network import NetworkSection
from handlers.miniapp.people import PeopleSection
from handlers.miniapp.phone import PhoneSection
from handlers.miniapp.prefs import PrefsSection
from handlers.miniapp.setup import SetupSection
from handlers.miniapp.speed import SpeedSection
from handlers.miniapp.system import SystemSection
from handlers.miniapp.terminal import TerminalSection
from handlers.miniapp.today import TodaySection
from handlers.miniapp.torrents import TorrentSection
from handlers.miniapp.updates import UpdateSection

if TYPE_CHECKING:
    from handlers.router import BotRouter

PAGE_DIR = Path(__file__).resolve().parent.parent.parent / "webapp"
_PART = re.compile(r"/\*@(\S+)\*/|<!--@(\S+)-->")
NOTE = re.compile(r"^/\*(?:(?!\*/).)*\*/\n", re.MULTILINE)   # a line that is nothing but a comment


class Page:
    """A page as it is sent: compressed once and kept only like that, with the hash its script is allowed by.
    A browser that has it already gets "not modified", which saves a router and a KeenDNS link 120 KB each time."""

    def __init__(self, html: str, csp: str) -> None:
        script = re.compile(r'<script nonce="__NONCE__">(.*?)</script>', re.S)
        hashes = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(m.encode("utf-8")).digest()).decode() + "'" for m in script.findall(html))
        raw = html.replace(' nonce="__NONCE__"', "").encode("utf-8")
        self.body = gzip.compress(raw, 6)
        policy = csp.replace("SCRIPTS", hashes)
        self.headers = [("Content-Security-Policy", policy), ("ETag", '"' + hashlib.sha256(raw + policy.encode()).hexdigest()[:24] + '"')]


def load_page() -> str:
    """index.html with the style, icon and script files it names put in place: one request, one answer. Lines that only hold
    a comment stay at home."""
    def part(match: re.Match[str]) -> str:
        return NOTE.sub("", (PAGE_DIR / (match[1] or match[2])).read_text(encoding="utf-8"))
    return _PART.sub(part, (PAGE_DIR / "index.html").read_text(encoding="utf-8"))


def load_words(code: str) -> Reply:
    """The page is written in Turkish; webapp/lang/<code>.json maps its texts to another language."""
    lang = code if is_supported_language(code) else "en"
    path = PAGE_DIR / "lang" / f"{lang}.json"
    return {"lang": lang, "words": json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}}


_SECTIONS = (ComputerSection, TerminalSection, TorrentSection, FinderSection, PrefsSection, PeopleSection, PhoneSection, AccessSection, BackupSection, FeedSection, DownloadSection, SystemSection,
             SpeedSection, NetworkSection, UpdateSection, SetupSection, ExtrasSection, DivoomSection, FlowSection, TodaySection)


class MiniApp(ComputerSection, TerminalSection, TorrentSection, FinderSection, PrefsSection, PeopleSection, PhoneSection, AccessSection, BackupSection, FeedSection, DownloadSection, SystemSection,
              SpeedSection, NetworkSection, UpdateSection, SetupSection, ExtrasSection, DivoomSection, FlowSection, TodaySection):
    MAX_BODY = {"login": 16 * 1024, "addfile": 10 * 1024 * 1024, "upchunk": UPLOAD_CHUNK, "filetext": 600 * 1024, "backupfile": BACKUP_MAX}
    RAW = {"addfile", "upchunk", "backupfile"}   # the body is the content itself; everything else is in the query
    DEFAULT_BODY = 64 * 1024
    ROUTES: Routes = {**{k: v for section in (*_SECTIONS, DiskSection, AddSection) for k, v in section.ROUTES.items()},
                      ("POST", "pin"): (Role.OPERATOR, "_pin"), ("GET", "session"): (Role.USER, "_session"), ("POST", "pinset"): (Role.ADMIN, "_pin_set")}

    def __init__(self, router: BotRouter, bot_token: str) -> None:
        super().__init__(router)
        self._token = bot_token
        self.boot = secrets.token_hex(6)   # tells an open page that the bot has restarted
        self.sessions = AppSessions()

    # ---- entry points for the web server ----

    @staticmethod
    @cache
    def page() -> Page:
        return Page(load_page(), (
               "default-src 'none'; script-src SCRIPTS; style-src 'unsafe-inline'; img-src 'self' data: https://static.tvmaze.com https://upload.wikimedia.org; media-src 'self' blob:; "
               "connect-src 'self'; base-uri 'none'; form-action 'none'; "
               "frame-ancestors https://web.telegram.org https://webk.telegram.org https://webz.telegram.org"))

    def handle(self, method: str, name: str, query: dict[str, str], token: str, body: bytes) -> tuple[int, dict[str, Any]]:
        try:
            if method == "POST" and name == "login":
                return 200, self._login(self._json(body))
            if method == "GET" and name == "words":   # the texts of the page are no secret: also for its first message
                return 200, load_words(query.get("l", ""))
            sess = self.sessions.get(token)
            if sess is None:
                raise ApiError(401, "auth")
            if self._r._auth.get_role(sess.uid) is Role.UNAUTHORIZED:   # asked every time: a removed user is out at once
                self.sessions.drop(token)
                raise ApiError(403, "forbidden")
        except ApiError as exc:
            return exc.status, exc.body
        return self.run(method, name, query, sess, body)

    def _role_for(self, sess: AppSession, method: str, name: str) -> Role:
        """This person's level for this request; the WebUI decides by section."""
        return self._r._auth.get_role(sess.uid)

    def run(self, method: str, name: str, query: dict[str, str], sess: AppSession, body: bytes) -> tuple[int, dict[str, Any]]:
        """Answer the request of somebody who has signed in."""
        try:
            role = self._role_for(sess, method, name)
            route = self.ROUTES.get((method, name))
            if route is None:
                raise ApiError(404, "not_found")
            need, func = route[0], getattr(self, route[1])
            if (need is Role.ADMIN and role is not Role.ADMIN) or (need is Role.OPERATOR and not role.can_control):
                raise ApiError(403, "forbidden")
            if query.pop("fresh", ""):   # the refresh button wants what is true now
                self._forget()
            raw = method == "POST" and name in self.RAW
            self._seen_now(sess.uid)
            args: Args = query if method == "GET" or raw else self._json(body)
            if raw:
                args = {**query, "content": body}
            return 200, self._as_user(sess, lambda: func(sess, role, args))
        except ApiError as exc:
            return exc.status, exc.body
        except QBittorrentError as exc:
            return 502, {"error": "qbt", "msg": str(exc)[:160]}
        except FileManagerError as exc:
            return 400, {"error": "file", "code": exc.code}
        except Exception as exc:
            LOG.exception("Mini App request %s failed: %s", name, exc)
            return 500, {"error": "server"}

    def _as_user(self, sess: AppSession, fn: Callable[[], Reply]) -> Reply:
        viewer = self._r._viewer
        prev = getattr(viewer, "uid", 0)
        viewer.uid = sess.uid
        try:
            with self._r._tr.using(sess.lang):
                return fn()
        finally:
            viewer.uid = prev

    @staticmethod
    def _json(body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            raise ApiError(400, "bad_request")
        return data

    # ---- session ----

    def _login(self, args: Args) -> Reply:
        user = validate_init_data(str(args.get("init") or ""), self._token)
        if user is None:
            raise ApiError(401, "init")
        role = self._r._auth.get_role(user["id"])
        if role is Role.UNAUTHORIZED:
            raise ApiError(403, "forbidden")
        self._r._remember_profile(user)   # someone who only opens the app writes nothing in the chat
        lang = self._r._language_for(user)
        return self._welcome(self.sessions.create(user["id"], lang), user["id"], role, lang)

    def _session(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The page was loaded again (its language changed) while it still had a session."""
        return self._welcome("", sess.uid, role, sess.lang)

    def _welcome(self, token: str, uid: int, role: Role, lang: str) -> Reply:
        return {"token": token, "role": role.value, "lang": lang, "boot": self.boot,
                "look": self._look(uid), "pin": role.can_control and self._r._pin.asks(uid), "pw": self._r._pin.by_password(uid),
                "control": role.can_control, "ex": self._extras_on(role), "add": self._r._may_add(role), "version": self._r._app_version,
                "files": role is Role.ADMIN and self._r._fm_enabled}

    def _status(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The figures, and with them what a page would otherwise ask for by itself: news and what is happening."""
        out = super()._status(sess, role, args)
        if "after" in args:
            out["nt"] = self._notices(sess, role, args)
        if args.get("now"):
            out["now"] = self._now(sess, role, args)
        return out

    def _pin(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._check_pin(sess, args, "app")
        return {"ok": True}

    def _pin_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Choose a PIN; changing one asks for the present PIN first, as in the chat."""
        pin = str(args.get("pin") or "").strip()
        self._need_pin(sess)
        if not is_valid_pin_format(pin):
            raise ApiError(400, "pin_format")
        try:
            self._r._settings.save({("security", "pin_hash"): hash_pin(pin)})
        except ConfigError as exc:
            raise ApiError(500, "save_failed") from exc
        self._r._pin.grant(sess.uid)
        if self._r._state is not None:
            self._r._state.set("pin_is_short", False)
        self._r._audit.record(sess.uid, "pin", "set", "app")
        return {"ok": True}
