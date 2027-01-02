"""The WebUI: sign-in, accounts, sessions, the bell and personal looks.

Everything else is the Mini App's: its sections answer here too, so both can do the same. What differs is
who is asking. A cookie names the session, the session names an account (core/webui_store.py), and the
account's sections decide what is open to it. Nothing here needs Telegram, and Telegram cannot change it.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any

from core import notices
from core.applink import AppLinks
from core.auth import Role
from core.config import ConfigError
from core.file_scope import open_folders
from core.filemanager import FileManager, FileManagerError
from core.first_run import FirstRun, at_home
from core.i18n import is_supported_language
from core.miniapp_auth import AppSession
from core.notify_buttons import with_app
from core.webpush import WebPush
from core.webui_store import SECTIONS, WebUiStore
from handlers.miniapp.access import AccessSection
from handlers.miniapp.app import NOTE, PAGE_DIR, MiniApp, Page, load_words
from handlers.miniapp.backups import BackupSection
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes, is_bool, one_of
from handlers.miniapp.computer import ComputerSection
from handlers.miniapp.disks import DiskSection
from handlers.miniapp.extras import ExtrasSection
from handlers.miniapp.files import FileSection
from handlers.miniapp.flows import FlowSection
from handlers.miniapp.network import NetworkSection
from handlers.miniapp.prefs import PrefsSection
from handlers.miniapp.setup import SetupSection
from handlers.miniapp.speed import SpeedSection
from handlers.miniapp.system import SystemSection
from handlers.miniapp.terminal import TerminalSection
from handlers.miniapp.updates import UpdateSection
from handlers.webui.android import AndroidMixin
from handlers.webui.first import FirstMixin
from handlers.webui.steps import StepMixin
from telegram.client import TelegramAPIError, TelegramClient, TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.router import BotRouter

UI_DIR = PAGE_DIR.parent / "webui"
_PART = re.compile(r"/\*@(\S+)\*/|<!--@(\S+)-->")
_OWNERS = {"files": (FileSection, ExtrasSection), "sys": (SystemSection, SpeedSection, NetworkSection, DiskSection), "pc": (ComputerSection,), "term": (TerminalSection,),
           "set": (PrefsSection, AccessSection, BackupSection, UpdateSection, SetupSection, FlowSection)}
SECTION_OF = {route: key for key, parts in _OWNERS.items() for part in parts for route in part.ROUTES}
SECTION_OF.update({("POST", "gatecolor"): "sys", ("POST", "hold"): "set", ("GET", "people"): "set", ("POST", "people"): "set", ("POST", "person"): "set"})

COLUMNS = ("p", "z", "d", "u", "e", "r", "c", "a", "s", "l")
LOOKS: dict[str, Callable[[Any], bool]] = {
    "theme": one_of("auto", "light", "dark"), "accent": one_of("violet", "blue", "teal", "green", "amber", "rose"),
    "bar": one_of("glow", "wave", "color", "stripe", "plain"), "ring": one_of("halo", "water", "plain"),
    "list": one_of("wide", "dense", "cards"), "motion": one_of("full", "less", "off"),
    "cols": lambda v: isinstance(v, list) and len(v) == len(set(map(str, v))) and all(c in COLUMNS for c in v),
    "mute": lambda v: isinstance(v, list) and len(v) < 4 and all(c in ("tor", "sys", "crit") for c in v),
    "slim": is_bool, "box": is_bool, "desk": is_bool, "bell": is_bool, "sound": is_bool,
}
# Doors to everything else on the device: a shell, the backups with every password, who else gets in, what is
# installed and run. Whatever sections an account has, these are the owner's.
OWNER_ONLY = {(m, n) for n in ("backup", "backupfile", "backupunlock", "backuprestore", "autobackup", "people", "person", "secure", "pinset", "pinoff", "onepass",
                               "qbtconn", "watchdog", "servers", "webset", "setup", "firstrun", "opkg", "memory", "flows", "flowparts", "flowgoal", "flowrule", "flowtest", "flowask", "flowlog", "flownow",
                               "extras", "extrakit", "timesgate", "timesframe", "shows", "showfind", "showpick", "movies") for m in ("GET", "POST")} - {("GET", "memory")}
WRONG_PER_BROWSER, WRONG_PER_ADDRESS, WRONG_ALL, WINDOW_SEC = 8, 8, 40, 600.0
MAX_ENTRY_BODY = 4096


MANIFEST = json.dumps({
    "id": "/", "name": "qBot", "short_name": "qBot", "start_url": "/", "scope": "/", "display": "standalone",
    "background_color": "#080c1c", "theme_color": "#080c1c", "categories": ["utilities"],
    "icons": [{"src": "/ui/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "/ui/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
              {"src": "/ui/icons/mask-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    # a link shared from another app, or a magnet link clicked on a computer, opens "add a torrent"
    "share_target": {"action": "/", "method": "GET", "enctype": "application/x-www-form-urlencoded", "params": {"title": "title", "text": "text", "url": "url"}},
    "protocol_handlers": [{"protocol": "magnet", "url": "/?text=%s"}]}, separators=(",", ":"))


def load_page() -> str:
    """webui/index.html with its own parts and those it shares with the Mini App ("app:..." names) put in place."""
    def part(match: re.Match[str]) -> str:
        name = match[1] or match[2]
        folder = PAGE_DIR if name.startswith("app:") else UI_DIR
        return NOTE.sub("", (folder / name.removeprefix("app:")).read_text(encoding="utf-8"))
    return _PART.sub(part, (UI_DIR / "index.html").read_text(encoding="utf-8"))


class ShutFileManager(FileManager):
    """The files of an account that is not the owner's: its folders and nothing around them."""

    def default_dir(self) -> str:
        return self.roots[0]


@dataclass
class Visit:
    """What the web server knows about a request."""

    token: str = ""        # the session cookie
    device: str = ""       # the cookie of a browser that signed in before
    addr: str = ""
    agent: str = ""
    base: str = ""         # scheme and host the page was opened at


class _Tries:
    """Failed sign-ins per browser or address and in all, within a time window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}

    def left(self, key: str, limit: int) -> bool:
        now = time.monotonic()
        with self._lock:
            self._fails = {k: kept for k, v in self._fails.items() if (kept := [t for t in v if now - t < WINDOW_SEC])}
            return len(self._fails.get(key, [])) < limit

    def add(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._fails.setdefault(key, []).append(time.monotonic())

    def clear(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._fails.pop(key, None)


class WebUi(StepMixin, FirstMixin, AndroidMixin, MiniApp):
    ENTRY = {"login", "step", "first", "words", "logout"}   # open to somebody who has not signed in
    ROUTES: Routes = {**MiniApp.ROUTES, **StepMixin.STEP_ROUTES, **FirstMixin.FIRST_ROUTES,
                      ("POST", "looks"): (Role.USER, "_looks_set"), ("POST", "account"): (Role.USER, "_account_set"),
                      ("GET", "logins"): (Role.USER, "_logins"), ("POST", "logins"): (Role.USER, "_login_close"),
                      ("GET", "accounts"): (Role.ADMIN, "_accounts"), ("POST", "accounts"): (Role.ADMIN, "_account_action"),
                      ("GET", "push"): (Role.USER, "_push"), ("POST", "push"): (Role.USER, "_push_set"), ("POST", "pushnews"): (Role.USER, "_push_news"), ("POST", "applink"): (Role.USER, "_app_link"),
                      ("GET", "telegram"): (Role.ADMIN, "_telegram"), ("POST", "telegram"): (Role.ADMIN, "_telegram_set")}

    def __init__(self, router: BotRouter, store: WebUiStore, first: FirstRun | None = None) -> None:
        super().__init__(router, "")
        self.store = store
        router._accounts = store
        router._pin.attach(store.proof)
        self._tries = _Tries()
        self._hashing = threading.Lock()   # one password check at a time: each keeps a small router busy for a second
        self._who = threading.local()
        self.first = first
        self._init_steps()
        self._init_first()
        self.push = WebPush(store, self._push_rows, self._push_quiet)
        self.apps = AppLinks(store, self._push_rows, self._push_quiet, router._shutdown_event.is_set)
        notices.LOG.on_new = self._new_notice
        self._init_android()
        self.sync()

    def sync(self) -> None:
        """Tell the rest of the bot who the accounts are: their level, and their name for the audit log."""
        self._r._auth.set_web(self.store.roles())
        profiles = self._r.__dict__.setdefault("_profiles", {})
        for user in self.store.users():
            profiles[user["id"]] = {"first_name": user["name"]}

    def _new_notice(self) -> None:
        self.push.wake()
        self.apps.wake()

    # ---- entry points for the web server ----

    @staticmethod
    @cache
    def page() -> Page:
        return Page(load_page(), (
               "default-src 'none'; script-src SCRIPTS; style-src 'unsafe-inline'; img-src 'self' data: blob: https://static.tvmaze.com https://upload.wikimedia.org; media-src 'self' blob:; "
               "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"))

    @staticmethod
    def app_file(route: str) -> tuple[str, bytes] | None:
        """The worker, the manifest and the icons: (type, content) of the few files that are not part of the page."""
        if route == "/sw.js":
            return "text/javascript; charset=utf-8", (UI_DIR / "sw.js").read_bytes()
        if route == "/manifest.webmanifest":
            return "application/manifest+json", MANIFEST.encode("utf-8")
        if re.fullmatch(r"/ui/icons/[a-z]+-\d+\.png", route) and (path := UI_DIR / "icons" / route[10:]).is_file():
            return "image/png", path.read_bytes()
        return None

    @property
    def open_for_setup(self) -> bool:
        """No account yet: the first one can be made with the web password that is already set, or with the
        code the installer has shown."""
        return self.waits_for_code or self.store.empty and bool(self._r._cfg_section("web").get("password"))

    @property
    def waits_for_code(self) -> bool:
        return self.store.empty and self.first is not None and self.first.open

    def signed_in(self, visit: Visit) -> dict[str, Any] | None:
        mark = self.store._mark
        self.store.refresh()
        if self.store._mark != mark:
            self.sync()
        return self.store.session(visit.token, visit.addr) if self.store.active else None

    def answer(self, method: str, name: str, query: dict[str, str], visit: Visit, body: bytes) -> tuple[int, dict[str, Any], dict[str, tuple[str, int]]]:
        """(status, answer, cookies to set as name -> (value, seconds; 0 lasts until the browser closes, -1 deletes))."""
        cookies: dict[str, tuple[str, int]] = {}
        try:
            if method == "GET" and name == "words":
                return 200, load_words(query.get("l", "")), {}
            if method == "POST" and name in ("login", "step", "first"):
                args = self._json(body)
                entry = {"login": self._sign_in, "step": self._second, "first": self._first}[name]
                obj = entry(args, visit, cookies)
                return 200, obj, cookies
            row = self.signed_in(visit)
            if method == "POST" and name == "logout":
                if row is not None:
                    self.store.close_sessions(lambda s: s["id"] == row["id"])
                return 200, {"ok": True}, {"session": ("", -1)}
            if row is None:
                raise ApiError(401, "auth", setup=self._setup_way())
        except ApiError as exc:
            return exc.status, exc.body, cookies
        self._who.row, self._who.agent = row, visit.agent
        lang = self._r._tr.user_language(row["uid"])
        now = time.monotonic()
        code, obj = self.run(method, name, query, AppSession(row["uid"], lang, now, now, visit.base), body)
        return code, obj, cookies

    def _user(self, uid: int) -> dict[str, Any]:
        user = self.store.user(uid)
        if user is None:
            raise ApiError(401, "auth")
        if not self._is_owner(uid):
            user["sections"] = [s for s in user["sections"] if s != "term"]   # a shell on the device: the owner's
        return user

    def _role_for(self, sess: AppSession, method: str, name: str) -> Role:
        user, section = self._user(sess.uid), SECTION_OF.get((method, name), "")
        if name in ("pin", "bio"):   # everybody has something behind it, if only their own open sessions
            return Role.ADMIN
        if not section:
            return self.store.role(user)
        if section in user["sections"]:
            return Role.ADMIN
        return Role.OPERATOR if user["manage"] else Role.USER

    def _share(self, text: str | bytes, filename: str) -> str:
        return "/ui/s/" + super()._share(text, filename).rsplit("/", 1)[1]

    # ---- signing in ----

    def _guarded(self, visit: Visit, check: Callable[[], bool]) -> bool:
        """Run a password check unless there were too many wrong ones. A browser that signed in before has
        a count of its own, so strangers who keep guessing cannot lock its owner out."""
        known = self.store.known_device(visit.device)
        key, limit = (f"b:{known}", WRONG_PER_BROWSER) if known else (f"a:{visit.addr}", WRONG_PER_ADDRESS if visit.addr else WRONG_ALL // 2)
        if not self._tries.left(key, limit) or not known and not self._tries.left("all", WRONG_ALL):
            raise ApiError(429, "too_many", minutes=int(WINDOW_SEC // 60))
        with self._hashing:
            good = check()
        if good:
            self._tries.clear(key)
            return True
        self._tries.add(key, *([] if known else ["all"]))
        LOG.warning("WebUI: wrong sign-in from %s", visit.addr or "an unnamed address behind the proxy")
        if not self._tries.left(key, limit):
            self._alert("webui_locked", ip=visit.addr or self._r._tr.t("webui_far"))
        return False

    def _alert(self, key: str, **values: Any) -> None:
        """A security notice: to the bell, to ntfy / Gotify and, while it works, to Telegram."""
        text = self._r._tr.t(key, **{k: escape_html(str(v)) for k, v in values.items()})
        auto = self._r._automation
        if auto is not None:
            self._thread(lambda: auto._broadcast(text, critical=True))
        else:
            notices.LOG.add(text, True, "logins")

    def _enter(self, uid: int, remember: bool, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        from core.webui_store import REMEMBER_SEC
        cookies["session"] = (self.store.open_session(uid, remember, visit.agent, visit.addr), int(REMEMBER_SEC) if remember else 0)
        cookies["device"] = (self.store.remember_device(visit.device), 365 * 86400)
        self._r._audit.record(uid, "web:login", "ok", f"{visit.addr} {visit.agent[:40]}")
        return {"ok": True}

    def _sign_in(self, args: Args, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        self.store.refresh()
        if not self.store.active:
            raise ApiError(401, "auth", setup=self._setup_way())
        found: list[int] = []
        name, password = str(args.get("name") or ""), str(args.get("password") or "")

        def check() -> bool:
            found.append(self.store.check(name, password))
            return bool(found[0])
        if not self._guarded(visit, check):
            raise ApiError(403, "wrong")
        self.sync()
        remember = args.get("remember") is True
        return self._step_ask(found[0], remember) or self._welcome_in(found[0], remember, visit, cookies)

    def _second(self, args: Args, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        row = self._step_answer(args)
        return self._welcome_in(row["uid"], row["remember"], visit, cookies)

    def _welcome_in(self, uid: int, remember: bool, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        known = bool(self.store.known_device(visit.device))
        out = self._enter(uid, remember, visit, cookies)
        if not known:
            self._alert("webui_new_login", name=self._user(uid)["name"], ip=visit.addr or self._r._tr.t("webui_far"))
        return out

    def _first(self, args: Args, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        """Make the owner's account. The web password proves that this is somebody who already runs the bot."""
        if not self.open_for_setup:
            raise ApiError(409, "failed")
        if self.waits_for_code:
            return self._first_code(args, visit, cookies)
        want = str(self._r._cfg_section("web").get("password") or "").encode("utf-8")
        if not self._guarded(visit, lambda: secrets.compare_digest(str(args.get("web") or "").encode("utf-8"), want)):
            raise ApiError(403, "wrong")
        uid = self._changed(lambda: self.store.add(str(args.get("name") or "").strip(), str(args.get("password") or "")))
        return self._enter(uid, args.get("remember") is True, visit, cookies)

    def _setup_way(self) -> str:
        """How the first account can be made: "code", "web" (the web password), or not at all."""
        return "code" if self.waits_for_code else "web" if self.open_for_setup else ""

    def _first_code(self, args: Args, visit: Visit, cookies: dict[str, tuple[str, int]]) -> Reply:
        """The installer's code, from the home network only: the device may already be reachable from outside."""
        first = self.first
        if first is None or not at_home(visit.addr):
            raise ApiError(403, "far")
        if not first.check(str(args.get("code") or "")):
            raise ApiError(403, "wrong" if first.open else "code_gone")
        if args.get("try") is True:   # the page asks before it shows the rest of the form
            return {"ok": True}
        uid = self._changed(lambda: self.store.add(str(args.get("name") or "").strip(), str(args.get("password") or "")))
        first.close()
        lang = str(args.get("lang") or "")
        self._first_begin(uid, lang if is_supported_language(lang) else "", str(args.get("zone") or "")[:60])
        return self._enter(uid, args.get("remember") is True, visit, cookies)

    def _changed(self, change: Callable[[], Any]) -> Any:
        """Run a change of the accounts; a refused value is told as a field."""
        try:
            out = change()
        except ValueError as exc:
            raise ApiError(400, "field", field=str(exc)) from exc
        except OSError as exc:
            raise ApiError(500, "save_failed") from exc
        self.sync()
        return out

    def _welcome(self, token: str, uid: int, role: Role, lang: str) -> Reply:
        user = self._user(uid)
        base = super()._welcome("", uid, self.store.role(user), lang)
        return {**base, "role": "admin" if user["sections"] else base["role"], "control": user["manage"] or "set" in user["sections"], "web": 1, "name": user["name"], "app": self._app_newest(),
                "sec": user["sections"], "ex": self._extras_on(Role.ADMIN) if self._is_owner(uid) else {k: v for k, v in self._extras_on(Role.ADMIN).items() if k in ("unpack", "convert") and "files" in user["sections"]}, **({"first": 1} if self._is_owner(uid) and self.first_open else {}), "owner": self._is_owner(uid), "ui": user.get("prefs") or {}, "files": "files" in user["sections"] and self._r._fm_enabled}

    def _is_owner(self, uid: int) -> bool:
        owner = self.store.owner()
        return owner is not None and owner["id"] == uid

    def _asking_session(self) -> str:
        return str(self._who.row["id"])

    def _owner_only(self, sess: AppSession) -> None:
        if not self._is_owner(sess.uid):
            raise ApiError(403, "forbidden")

    def _sees(self, sess: AppSession, section: str) -> bool:
        return section in self._user(sess.uid)["sections"]

    def _decides(self, sess: AppSession) -> bool:
        return self._is_owner(sess.uid)

    def _pass_on(self, sess: AppSession, text: str, page: str) -> None:
        """To the bell; the owner is the bot's first admin and reads it in the chat as well."""
        notices.LOG.add(text, False, page)
        admins = self._r._auth.list_admins() if self._is_owner(sess.uid) else []
        if admins:
            try:
                self._r._send_msg(admins[0], text, reply_markup=with_app(self._r._tr, page))
            except TelegramError as exc:
                LOG.info("A finished job could not be reported: %s", exc)

    # ---- notifications while the browser is closed (core/webpush.py) ----

    def _push_rows(self, uid: int, after: int) -> list[dict[str, Any]]:
        """The alerts an account would see on its bell, without the kinds it does not want to be called for."""
        user = self.store.user(uid)
        if user is None:
            return []
        now, mute = time.monotonic(), (user.get("prefs") or {}).get("mute") or []
        rows: list[dict[str, Any]] = self._notices(AppSession(uid, self._r._tr.user_language(uid), now, now), self.store.role(user), {"after": str(after)})["list"]
        return [r for r in rows if ("crit" if r["c"] else "tor" if re.match(r"tor-|list|asks|rss|cats|watch", str(r["p"])) else "sys") not in mute]

    def _push_quiet(self) -> bool:
        auto = self._r._automation
        return auto is not None and bool(auto.is_quiet_now())

    def _push(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"key": self.push.public_key()}

    def _push_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        act, url = args.get("a"), str(args.get("url") or "")
        if act == "on":
            newest = notices.LOG.rows()
            self._changed(lambda: self.push.add(sess.uid, str(self._who.row["id"]), url, newest[-1]["id"] if newest else 0))
        elif not self.push.on(sess.uid, url):
            return {"on": False}
        elif act == "off":
            self.push.drop(url)
            return {"on": False}
        elif act == "test":
            return {"on": True, "r": self.push.test(url, str(args.get("text") or ""))}
        elif act != "ask":
            raise ApiError(400, "bad_request")
        return {"on": True}

    def _push_news(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"list": self.push.take(sess.uid, str(args.get("url") or ""))}

    # ---- what an account other than the owner's may reach ----

    def _limited(self) -> dict[str, Any] | None:
        """The account of this request when it is not the owner's."""
        row = getattr(self._who, "row", None)
        user = self.store.user(row["uid"]) if row else None
        return user if user is not None and not self._is_owner(user["id"]) else None

    def _open_dirs(self, user: dict[str, Any]) -> list[str]:
        """The folders of an account: those the owner chose, else every disk without the system or the bot on it
        (and the download folder, when that is on such a disk)."""
        chosen = user.get("dirs") or []
        found = chosen or [str(s.get("path") or "") for s in self._r._fm_storages()] + [str(self._r._default_save_path or "")]
        return open_folders(found, self._bot_dir())

    def _may_move(self, sess: AppSession, path: str) -> bool:
        return self._limited() is not None or super()._may_move(sess, path)   # for a limited account run() has looked at every path

    def _fm(self, write: bool = False) -> FileManager:
        fm, user = super()._fm(write), self._limited()
        if user is None:
            return fm
        dirs = [d for d in self._open_dirs(user) if fm._within_roots(d)]
        if not dirs:
            raise ApiError(403, "no_dirs")
        return ShutFileManager(dirs, fm.allow_write)

    def _cached(self, key: str, ttl: float, make: Callable[[], Any]) -> Any:
        user = self._limited() if key == "drives" else None   # everybody sees disks of their own
        return super()._cached(f"{key}:{user['id']}" if user else key, ttl, make)

    def _trash_items(self) -> list[dict[str, Any]]:
        if self._limited() is None:
            return super()._trash_items()
        fm = self._fm()
        return fm.list_trash(fm.roots)

    def _trash_roots(self) -> list[str] | None:
        return super()._trash_roots() if self._limited() is None else self._fm().roots

    def _check_paths(self, value: Any) -> None:
        """Any folder an account names anywhere (where a torrent is moved to, a category's folder) must be open to it."""
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            for item in value:
                self._check_paths(item)
        elif isinstance(value, str) and value.strip().startswith("/"):
            self._fm().resolve(value.strip())

    def run(self, method: str, name: str, query: dict[str, str], sess: AppSession, body: bytes) -> tuple[int, dict[str, Any]]:
        if self._limited() is not None:
            if (method, name) in OWNER_ONLY or SECTION_OF.get((method, name)) == "term":
                return 403, {"error": "forbidden"}
            if query or (method == "POST" and body):   # refused before a PIN is asked for
                try:
                    self._check_paths(query)
                    if method == "POST" and name not in self.RAW and body:
                        self._check_paths(self._json(body))
                except ApiError as exc:
                    return exc.status, exc.body
                except FileManagerError as exc:
                    return 403, {"error": "file", "code": exc.code}
        return super().run(method, name, query, sess, body)

    # ---- the bell and the looks ----

    def _looks_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if not args or any(k not in LOOKS or not LOOKS[k](v) for k, v in args.items()):
            raise ApiError(400, "bad_request")
        looks = {**(self._user(sess.uid).get("prefs") or {}), **args}
        self._changed(lambda: self.store.change(sess.uid, prefs=looks))
        return {"ui": looks}

    # ---- one's own account and the open sessions ----

    def _account_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """A new name or password, after the present password. A new password ends every other session."""
        name, new = args.get("name"), args.get("password")
        user, row = self._user(sess.uid), self._who.row
        with self._hashing:
            good = self._tries.left(f"u:{sess.uid}", WRONG_PER_BROWSER) and self.store.check(user["name"], str(args.get("old") or "")) == sess.uid
        if not good:
            self._tries.add(f"u:{sess.uid}")
            raise ApiError(403, "wrong")
        self._changed(lambda: self.store.change(sess.uid, name=str(name).strip() if name else None, password=str(new) if new else None))
        closed = self.store.close_sessions(lambda s: s["uid"] == sess.uid and s["id"] != row["id"], str(row["id"])) if new else 0
        self._audit(sess, "account", detail="password" if new else "name")
        return {"closed": closed}

    def _logins(self, sess: AppSession, role: Role, args: Args) -> Reply:
        names = {u["id"]: u["name"] for u in self.store.users()}
        rows = self.store.sessions(None if self._is_owner(sess.uid) else sess.uid)
        return {"list": [{"id": s["id"], "name": names.get(s["uid"], ""), "mine": s["uid"] == sess.uid, "here": s["id"] == self._who.row["id"],
                          "agent": s["agent"], "ip": "" if s["ip"] in ("127.0.0.1", "::1") else s["ip"], "at": int(s["at"]), "seen": int(s["seen"]), "keep": s["remember"]} for s in rows]}

    def _login_close(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """End other sessions. The PIN is asked so that a stranger's session cannot throw the owner out."""
        self._need_pin(sess)
        here, everybody = self._who.row["id"], self._is_owner(sess.uid)
        wanted, others = str(args.get("id") or ""), args.get("a") == "others"
        count = self.store.close_sessions(lambda s: s["id"] != here and (s["uid"] == sess.uid if others else s["id"] == wanted and (everybody or s["uid"] == sess.uid)), here)
        if not count and not others:
            raise ApiError(404, "no_record")
        self._audit(sess, "web-session-close", detail=str(count))
        return {"count": count}

    # ---- the other accounts: the owner's business only ----

    def _accounts(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._owner_only(sess)
        last: dict[int, int] = {}
        for s in self.store.sessions():
            last[s["uid"]] = max(last.get(s["uid"], 0), int(s["seen"]))
        return {"list": [{"id": u["id"], "name": u["name"], "manage": u["manage"], "sections": u["sections"], "owner": u["id"] == sess.uid, "two": bool(u.get("step")), "seen": last.get(u["id"], 0), "dirs": u.get("dirs") or [], "tg": u.get("tg") or 0}
                         for u in self.store.users()], "folders": self._folder_choices(), "all": [s for s in SECTIONS if s != "term"], "people": self._linkable(), "one": self._r._pin.one}

    def _linkable(self) -> list[dict[str, Any]]:
        """Those who can press critical buttons in Telegram, for "whose account is this"."""
        auth = self._r._auth
        ids = [*auth.list_admins(), *auth.list_operators()]
        self._ask_names(ids)
        return [self._names(uid) for uid in dict.fromkeys(ids)]

    def _folder_choices(self) -> list[dict[str, str]]:
        """The folders an account can be limited to: the first level of every disk, without those of the system.
        On a device with one disk for everything the bot is on it too, so each folder is looked at by itself."""
        out: list[dict[str, str]] = []
        names = {d["p"]: str(d["n"]) for d in self._cached("drives", 10, self._storage_roots)}
        for top in dict.fromkeys([*(p for p in names if p != "/"), *self._open_dirs({})]):
            try:
                _real, entries = FileManager([top]).list_dir(top)
            except FileManagerError:
                continue
            shown = [e for e in entries if e.is_dir and not e.is_link and e.name[0] != "." and e.name != "lost+found"][:120]
            good = set(open_folders([e.path for e in shown], self._bot_dir()))
            out += [{"n": e.name, "d": names.get(top, os.path.basename(top)), "p": e.path} for e in shown if os.path.realpath(e.path) in good]
        return out[:120]

    def _account_dirs(self, value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > 40 or any(not isinstance(p, str) for p in value):
            raise ApiError(400, "bad_request")
        good = open_folders(value, self._bot_dir())
        if len(good) != len(value):
            raise ApiError(400, "field", field="dirs")
        return good

    def _account_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._owner_only(sess)
        act, uid, sections = args.get("a"), args.get("id"), args.get("sections", [])
        if act not in ("add", "edit", "remove") or not isinstance(sections, list) or any(s not in SECTIONS for s in sections) or not is_bool(args.get("manage", True)):
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        name, password, manage = str(args.get("name") or "").strip(), str(args.get("password") or ""), bool(args.get("manage", True))
        dirs, person = self._account_dirs(args.get("dirs", [])), args.get("tg")
        if person is not None and (type(person) is not int or person and person not in [p["id"] for p in self._linkable()]):
            raise ApiError(400, "bad_request")
        if act == "add":
            uid = self._changed(lambda: self.store.add(name, password, manage, sections, dirs))
        else:
            if type(uid) is not int or self._is_owner(uid) or self.store.user(uid) is None:
                raise ApiError(404, "no_record")
            if act == "remove":
                self._changed(lambda: self.store.remove(uid))
            else:
                self._changed(lambda: self.store.change(uid, name=name, password=password or None, manage=manage, sections=sections, dirs=dirs))
                if password:   # also the way back in for somebody who lost the phone with the codes
                    self.store.set_step(uid, None)
                    self.store.close_sessions(lambda s: s["uid"] == uid)
        if act != "remove" and person is not None:
            self._changed(lambda: self.store.link(uid, person))
        self._audit(sess, f"web-account-{act}", detail=name or str(uid))
        return {"ok": True}

    # ---- the connection to Telegram ----

    def _telegram(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._owner_only(sess)
        r = self._r
        ok, bot = r._tg_health
        token = str(r._cfg_section("telegram").get("bot_token") or "")
        return {"ok": bool(ok), "bot": str(bot), "id": token.split(":", 1)[0], "admins": len(r._auth.list_admins()),
                "mini": bool(r._cfg_section("web").get("enabled") and r._cfg_section("web").get("mini_app"))}

    def _telegram_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Another bot token: Telegram must accept it, then the bot starts again with it."""
        self._owner_only(sess)
        self._need_pin(sess)
        if is_bool(args.get("mini")):
            return self._mini_switch(sess, args["mini"])
        token = str(args.get("token") or "").strip()
        if not re.fullmatch(r"\d{5,20}:[\w-]{20,80}", token):
            raise ApiError(400, "field", field="token")
        self._r._secrets.append(token)
        try:
            bot = TelegramClient(bot_token=token, user_agent=f"qBot/{self._r._app_version}").get_me()
        except TelegramAPIError as exc:
            raise ApiError(400, "field", field="token") from exc
        except TelegramError as exc:
            raise ApiError(502, "tg_reach") from exc
        try:
            self._r._settings.save({("telegram", "bot_token"): token})
        except ConfigError as exc:
            raise ApiError(500, "save_failed") from exc
        self._audit(sess, "telegram-token", detail=str(bot.get("username") or ""))
        self._thread(self._restart_self)
        return {"bot": str(bot.get("username") or ""), "restart": True}

    def _mini_switch(self, sess: AppSession, on: bool) -> Reply:
        """The Mini App needs an https address and the web password; the WebUI itself does not depend on it."""
        web = self._r._cfg_section("web")
        if on and (not web.get("password") or not str(web.get("public_url") or "").startswith("https://")):
            raise ApiError(400, "field", field="mini")
        self._store({("web", "mini_app"): on, **({("web", "enabled"): True} if on else {})})
        self._audit(sess, "mini-app", detail="on" if on else "off")
        self._thread(self._web_restart, True)
        return {"ok": True}
