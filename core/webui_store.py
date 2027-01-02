"""Accounts, sign-in sessions and personal choices of the WebUI, in their own file (webui.json, mode 600).

They are kept apart from config.json and state.json on purpose: neither the Telegram chat nor the Mini App
needs them, so the WebUI keeps working, with its own passwords, when Telegram is gone. Restoring an encrypted backup
is the one thing there that can replace them, after the PIN or the password.
Passwords and session tokens are stored only as digests.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from core.auth import Role
from core.fileio import atomic_write_text, load_json_with_backup
from core.release_check import version_key
from core.security import hash_pin, verify_pin
from core.twostep import check_totp, spare_digest

FILE_NAME = "webui.json"
# Numbers for the WebUI's people: far below any Telegram id, and exact in JavaScript.
FIRST_ID = -8_000_000_000_000_000
# What an administrator can open for an account. Torrents are always there; `manage` decides about changing them.
SECTIONS = ("files", "sys", "pc", "term", "set")
IDLE_SEC = 2 * 3600.0              # without "remember me"
REMEMBER_SEC = 30 * 86400.0
SEEN_SAVE_SEC = 3600.0             # how often a remembered session's last use reaches the disk
MAX_ACCOUNTS, MAX_SESSIONS, MAX_DEVICES = 20, 60, 30
_HASH = re.compile(r"pbkdf2_sha256\$(\d{4,7})\$[0-9a-f]{32}\$[0-9a-f]{64}")
_NAME = re.compile(r"[^\s/\\<>\"'&]{2,32}")


def valid_name(name: str) -> bool:
    return _NAME.fullmatch(name) is not None


def valid_password(password: str) -> bool:
    return 8 <= len(password) <= 128 and password == password.strip() and password.isprintable()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _key(name: str) -> str:
    return name.casefold()


def _sound_step(step: Any) -> bool:
    return isinstance(step, dict) and re.fullmatch(r"[A-Z2-7]{16,64}", str(step.get("totp"))) is not None \
        and all(isinstance(step.get(k) or [], list) for k in ("spare", "keys")) \
        and all(isinstance(k, dict) and {"id", "host", "name", "at"} <= k.keys() for k in step.get("keys") or [])


def sound_accounts(raw: Any) -> list[dict[str, Any]]:
    """The accounts out of a backup, the owner first. ValueError when anything about them is not as qBot writes it:
    a half-right list would lock people out."""
    rows = raw.get("users") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ACCOUNTS:
        raise ValueError("accounts")
    out: list[dict[str, Any]] = []
    for row in rows:
        good = isinstance(row, dict) and type(row.get("id")) is int and FIRST_ID - 10 ** 6 <= row["id"] < FIRST_ID \
            and valid_name(str(row.get("name"))) and _HASH.fullmatch(str(row.get("hash"))) is not None \
            and isinstance(row.get("sections"), list) and isinstance(row.get("prefs") or {}, dict) \
            and isinstance(row.get("dirs") or [], list) and all(isinstance(d, str) for d in row.get("dirs") or []) \
            and type(row.get("tg", 1)) is int and type(row.get("made", 0)) is int and ("step" not in row or _sound_step(row["step"]))
        if not good or any(o["id"] == row["id"] or _key(o["name"]) == _key(row["name"]) for o in out):
            raise ValueError("accounts")
        kept = {k: copy.deepcopy(row[k]) for k in ("id", "name", "hash", "prefs", "dirs", "tg", "step") if row.get(k)}
        out.append({**kept, "prefs": row.get("prefs") or {}, "manage": not out or bool(row.get("manage")), "made": row.get("made", 0),
                    "sections": [s for s in SECTIONS if not out or s in row["sections"]]})
    return out


class WebUiStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._mark: tuple[int, int] = (0, 0)
        self._data: dict[str, Any] = {}
        self._short: dict[str, dict[str, Any]] = {}   # sessions without "remember me" live in memory only
        self._dummy = ""
        self._load()

    # ---- file ----

    def _stamp(self) -> tuple[int, int]:
        try:
            st = self.path.stat()
        except OSError:
            return (0, 0)
        return (st.st_mtime_ns, st.st_size)

    def _load(self) -> None:
        try:
            raw, _source = load_json_with_backup(self.path)
        except ValueError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        self._data = {"off": bool(raw.get("off")), "next": int(raw.get("next") or 1),
                      "users": [u for u in raw.get("users") or [] if isinstance(u, dict) and "id" in u and "hash" in u],
                      "sessions": raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {},
                      "devices": raw.get("devices") if isinstance(raw.get("devices"), dict) else {},
                      "push": raw.get("push") if isinstance(raw.get("push"), dict) else {},
                      "apps": raw.get("apps") if isinstance(raw.get("apps"), dict) else {}}
        self._mark = self._stamp()

    def refresh(self) -> None:
        """Take over what the console command (webui.py) wrote meanwhile."""
        with self._lock:
            if self._stamp() != self._mark:
                self._load()

    def _save(self) -> None:
        atomic_write_text(self.path, json.dumps(self._data, ensure_ascii=False, indent=1))
        self._mark = self._stamp()

    # ---- accounts ----

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._data["users"]) and not self._data["off"]

    @property
    def empty(self) -> bool:
        with self._lock:
            return not self._data["users"]

    def switch(self, on: bool) -> None:
        with self._lock:
            self._data["off"] = not on
            self._save()

    def _find(self, uid: int) -> dict[str, Any] | None:
        return next((u for u in self._data["users"] if u["id"] == uid), None)

    def by_name(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            found = next((u for u in self._data["users"] if _key(u["name"]) == _key(name)), None)
            return copy.deepcopy(found)

    def user(self, uid: int) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._find(uid))

    def users(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data["users"])

    def owner(self) -> dict[str, Any] | None:
        """The first account. It cannot be deleted or limited, and only it manages the others."""
        with self._lock:
            return copy.deepcopy(self._data["users"][0]) if self._data["users"] else None

    def add(self, name: str, password: str, manage: bool = True, sections: list[str] | None = None,
            dirs: list[str] | None = None) -> int:
        if not valid_name(name):
            raise ValueError("name")
        if not valid_password(password):
            raise ValueError("password")
        digest = hash_pin(password)        # slow on purpose, so outside the lock
        with self._lock:
            if len(self._data["users"]) >= MAX_ACCOUNTS or any(_key(u["name"]) == _key(name) for u in self._data["users"]):
                raise ValueError("taken")
            first = not self._data["users"]
            uid = FIRST_ID - self._data["next"]
            self._data["next"] += 1
            self._data["users"].append({"id": uid, "name": name, "hash": digest, "manage": first or manage,
                                        "sections": list(SECTIONS) if first else [s for s in SECTIONS if s in (sections or [])],
                                        **({"dirs": dirs} if dirs and not first else {}), "made": int(time.time()), "prefs": {}})
            self._save()
            return uid

    def change(self, uid: int, *, name: str | None = None, password: str | None = None, manage: bool | None = None,
               sections: list[str] | None = None, prefs: dict[str, Any] | None = None, dirs: list[str] | None = None) -> None:
        if name is not None and not valid_name(name):
            raise ValueError("name")
        if password is not None and not valid_password(password):
            raise ValueError("password")
        digest = hash_pin(password) if password is not None else ""
        with self._lock:
            user = self._find(uid)
            if user is None:
                raise ValueError("gone")
            if name is not None:
                if any(_key(u["name"]) == _key(name) and u is not user for u in self._data["users"]):
                    raise ValueError("taken")
                user["name"] = name
            if digest:
                user["hash"] = digest
            if user is not self._data["users"][0]:
                if manage is not None:
                    user["manage"] = manage
                if sections is not None:
                    user["sections"] = [s for s in SECTIONS if s in sections]
                if dirs is not None:
                    user["dirs"] = dirs
            if prefs is not None:
                user["prefs"] = prefs
            self._save()

    # ---- in an encrypted backup (monitor/backup_ops.py): the accounts, never their sessions or the phones' keys ----

    def export(self) -> dict[str, Any]:
        with self._lock:
            return {"users": copy.deepcopy(self._data["users"]), "next": self._data["next"]}

    def replace(self, users: list[dict[str, Any]], keep: str = "") -> None:
        """Put these accounts (sound_accounts) in place of the present ones. Everybody is signed out, because a number
        may be another person's now; only the session `keep` stays, when it is the owner's and the owner has it still."""
        with self._lock:
            old = self._data["users"][0]["id"] if self._data["users"] else 0
            same = bool(users) and users[0]["id"] == old
            stays = next((s for s in [*self._data["sessions"].values(), *self._short.values()] if s["id"] == keep and same and s["uid"] == old), None)
            self._drop(lambda s: s is not stays)
            self._data["users"] = copy.deepcopy(users)
            self._data["next"] = max(self._data["next"], *(FIRST_ID - u["id"] + 1 for u in users))
            self._data["apps"] = {k: a for k, a in self._data["apps"].items() if stays is not None and stays.get("app") == k}
            if self._data["push"].get("subs"):
                self._data["push"]["subs"] = [s for s in self._data["push"]["subs"] if stays is not None and s.get("sid") == stays["id"]]
            self._save()

    # ---- one password for everything (core/security.py) ----

    def proof(self, uid: int) -> tuple[int, str] | None:
        """(account, password hash) of a WebUI account, or of the account a Telegram person belongs to."""
        self.refresh()
        with self._lock:
            user = next((u for u in self._data["users"] if u["id"] == uid or u.get("tg") == uid), None)
            return (int(user["id"]), str(user["hash"])) if user else None

    def link(self, uid: int, person: int) -> None:
        """Whose account this is in Telegram (0: nobody's). A person belongs to one account."""
        with self._lock:
            if self._find(uid) is None:
                raise ValueError("gone")
            for user in self._data["users"]:
                if user["id"] == uid and person:
                    user["tg"] = person
                elif user["id"] == uid or person and user.get("tg") == person:
                    user.pop("tg", None)
            self._save()

    # ---- the second step of signing in (core/twostep.py) ----

    def set_step(self, uid: int, step: dict[str, Any] | None) -> None:
        with self._lock:
            user = self._find(uid)
            if user is None:
                raise ValueError("gone")
            user.pop("step", None)
            if step:
                user["step"] = step
            self._save()

    def use_code(self, uid: int, code: str) -> bool:
        """Whether this six-digit or emergency code is right; it cannot be used again."""
        with self._lock:
            step = (self._find(uid) or {}).get("step")
            if not step:
                return False
            used = check_totp(step["totp"], code, int(step.get("used") or 0))
            if used:
                step["used"] = used
            elif spare_digest(code) in step["spare"]:
                step["spare"].remove(spare_digest(code))
            else:
                return False
            self._save()
            return True

    def remove(self, uid: int) -> bool:
        with self._lock:
            user = self._find(uid)
            if user is None or user is self._data["users"][0]:
                return False
            self._data["users"].remove(user)
            self._drop(lambda s: s["uid"] == uid)
            self._save()
            return True

    def check(self, name: str, password: str) -> int:
        """The account's number, or 0. An unknown name takes as long as a wrong password."""
        user = self.by_name(name[:64])
        if user is None:
            if not self._dummy:
                self._dummy = hash_pin(secrets.token_hex(8))
            verify_pin(password[:256], self._dummy)
            return 0
        return int(user["id"]) if verify_pin(password[:256], user["hash"]) else 0

    @staticmethod
    def role(user: dict[str, Any]) -> Role:
        """The account's level for torrents and everything without a section of its own."""
        if "set" in user["sections"]:
            return Role.ADMIN
        return Role.OPERATOR if user["manage"] else Role.USER

    def roles(self) -> dict[int, Role]:
        with self._lock:
            return {u["id"]: self.role(u) for u in self._data["users"]}

    # ---- sessions ----

    def _drop(self, which: Any) -> int:
        count = 0
        for store in (self._data["sessions"], self._short):
            for key in [k for k, s in store.items() if which(s)]:
                del store[key]
                count += 1
        return count

    def open_session(self, uid: int, remember: bool, agent: str, addr: str) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        row = {"id": secrets.token_hex(6), "uid": uid, "at": now, "seen": now, "agent": agent[:200], "ip": addr[:64]}
        with self._lock:
            store = self._data["sessions"] if remember else self._short
            while len(store) >= MAX_SESSIONS:
                store.pop(min(store, key=lambda k: store[k]["seen"]))
            store[_digest(token)] = row
            if remember:
                self._save()
        return token

    def session(self, token: str, addr: str = "") -> dict[str, Any] | None:
        """The session behind this token, with `remember`; it counts as used now."""
        if not token or len(token) > 100:
            return None
        key, now = _digest(token), time.time()
        with self._lock:
            kept = key in self._data["sessions"]
            store = self._data["sessions"] if kept else self._short
            row = store.get(key)
            if row is None:
                return None
            idle = now - float(row["seen"])
            if idle > (REMEMBER_SEC if kept else IDLE_SEC) or self._find(row["uid"]) is None:
                del store[key]
                if kept:
                    self._save()
                return None
            row["seen"] = now if idle > 0 else row["seen"]     # a clock set back must not end the session
            if addr:
                row["ip"] = addr[:64]
            if kept and now - float(row.get("saved", 0)) > SEEN_SAVE_SEC:
                row["saved"] = now
                self._save()
            return {**row, "remember": kept}

    def sessions(self, uid: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = [{**s, "remember": True} for s in self._data["sessions"].values()] + [{**s, "remember": False} for s in self._short.values()]
        now = time.time()
        rows = [s for s in rows if now - s["seen"] <= (REMEMBER_SEC if s["remember"] else IDLE_SEC) and (uid is None or s["uid"] == uid)]
        return sorted(rows, key=lambda s: -s["seen"])

    def close_sessions(self, which: Any, keep: str = "") -> int:
        """End the sessions `which` picks. An app has one for each of its addresses: they go together, and its key with
        them. `keep` is the session that asks: it and its app stay."""
        with self._lock:
            rows = [*self._data["sessions"].values(), *self._short.values()]
            stays = next((s.get("app") for s in rows if s["id"] == keep), None) if keep else None
            apps = {s["app"] for s in rows if s.get("app") and which(s)} - {stays}
            count = self._drop(lambda s: s["id"] != keep and (which(s) or s.get("app") in apps))
            for app in apps:
                self._data["apps"].pop(app, None)
            if count or apps:
                self._save()
            return count

    # ---- the Android app (core/applink.py) ----

    def app(self, app_id: str) -> dict[str, Any] | None:
        """The app behind this number, as long as one of its sessions is open."""
        with self._lock:
            row = self._data["apps"].get(app_id)
            return dict(row) if row and any(s.get("app") == app_id for s in self.sessions(row["uid"])) else None

    def old_app(self, uid: int | None, newest: str) -> bool:
        """Whether this account (None: any) has the app in a version before `newest`."""
        with self._lock:
            return bool(newest) and any(a.get("v") and version_key(a["v"]) < version_key(newest)
                                        for a in self._data["apps"].values() if uid is None or a["uid"] == uid)

    def pair_app(self, uid: int, session: str, old: str = "", version: str = "") -> dict[str, Any]:
        """The key of the app that shows this session; a new one unless it has one already."""
        with self._lock:
            row = next((s for s in [*self._data["sessions"].values(), *self._short.values()] if s["id"] == session), None)
            if row is None:
                raise ValueError("gone")
            apps, now = self._data["apps"], int(time.time())
            app_id = old if old in apps and apps[old]["uid"] == uid else secrets.token_hex(8)
            if app_id in apps and row.get("app") == app_id:
                if version and apps[app_id].get("v") != version:   # the app was updated
                    apps[app_id]["v"] = version
                    self._save()
                return {"id": app_id, "key": apps[app_id]["key"]}
            row["app"] = app_id
            apps.setdefault(app_id, {"uid": uid, "key": secrets.token_hex(32), "at": now})
            if version:
                apps[app_id]["v"] = version
            open_ones = {s.get("app") for s in self.sessions()}
            for gone in [k for k in apps if k not in open_ones]:
                del apps[gone]
            self._save()
            return {"id": app_id, "key": apps[app_id]["key"]}

    def app_session(self, app_id: str, agent: str, addr: str) -> str:
        """Sign the app in at its other address. One session for each address is enough: the oldest beyond that ends."""
        with self._lock:
            mine = sorted((s["seen"], k) for k, s in self._data["sessions"].items() if s.get("app") == app_id)
            for _seen, key in mine[:-2]:
                del self._data["sessions"][key]
            token = self.open_session(self._data["apps"][app_id]["uid"], True, agent, addr)
            self._data["sessions"][_digest(token)]["app"] = app_id
            self._save()
            return token

    # ---- browsers that get notifications (core/webpush.py): the signing key and their addresses ----

    def push(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data["push"])

    def set_push(self, value: dict[str, Any]) -> None:
        with self._lock:
            self._data["push"] = value
            self._save()

    # ---- known browsers: their failed attempts are counted apart, so a stranger cannot lock the owner out ----

    def known_device(self, token: str) -> str:
        with self._lock:
            return _digest(token)[:32] if token and _digest(token)[:32] in self._data["devices"] else ""

    def remember_device(self, token: str) -> str:
        """The mark of this browser (a new one when it has none yet)."""
        token = token if self.known_device(token) else secrets.token_urlsafe(24)
        with self._lock:
            devices = self._data["devices"]
            fresh = _digest(token)[:32] not in devices
            devices[_digest(token)[:32]] = int(time.time())
            while len(devices) > MAX_DEVICES:
                devices.pop(min(devices, key=lambda k: devices[k]))
            if fresh:
                self._save()
        return token
