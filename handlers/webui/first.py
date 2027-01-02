"""The page after the very first sign-in: looks at the device, proposes one plan, carries it out and shows how
far it is. The work goes on without the page and is taken up again after a power cut."""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from api.qbittorrent import QBittorrentError
from core import clock, qr
from core.auth import Role
from core.config import ConfigError
from core.file_scope import upwards
from core.miniapp_auth import AppSession
from core.net import tls
from handlers.features.filemanager import _clean_storage_name
from handlers.features.setup_wizard import LOW_RAM, SetupError
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes
from monitor.entware_ops import opkg_available
from monitor.system_info import _read_meminfo, collect_system_snapshot, discover_storage_mounts
from telegram.client import TelegramAPIError, TelegramClient, TelegramError

if TYPE_CHECKING:
    from handlers.router import BotRouter

STATE_KEY = "first_run"
SWAP_MB = 512
SWAP_SCRIPT = Path("/opt/etc/init.d/S01qbotswap")
STEPS = ("swap", "qbt", "path", "prot", "goals", "report", "check")
TG_WAIT_SEC = 300.0
_NATIVE = {"ext2", "ext3", "ext4", "f2fs"}   # a swap file needs a Linux file system


def _keenetic(what: str) -> dict[str, Any]:
    """KeeneticOS answers programs on the device itself here, without a password. Elsewhere there is nothing."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:79/rci/show/{what}", timeout=2) as resp:
            data = json.loads(resp.read(65536).decode("utf-8", "replace"))
    except (OSError, ValueError, http.client.HTTPException):
        return {}
    return data if isinstance(data, dict) else {}


def keendns_name(data: dict[str, Any]) -> str:
    """"name.keenetic.pro" from what the router says about KeenDNS, "" while no name is booked."""
    name, domain = str(data.get("name") or ""), str(data.get("domain") or "")
    full = f"{name}.{domain}".lower()
    return full if name and domain and re.fullmatch(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){2,4}", full) else ""


class FirstMixin:
    FIRST_ROUTES: Routes = {("GET", "firstrun"): (Role.ADMIN, "_first_view"), ("POST", "firstrun"): (Role.ADMIN, "_first_set")}
    _r: BotRouter
    _audit: Callable[..., None]
    _thread: Callable[..., None]
    _owner_only: Callable[[AppSession], None]
    _need_pin: Callable[[AppSession], None]
    _store: Callable[..., None]
    _restart_self: Callable[[], None]
    _plain: Callable[[str], str]
    _lock: threading.Lock

    def _init_first(self) -> None:
        self._first_run = threading.Lock()      # one worker at a time
        self._first_seen: dict[str, Any] = {}   # what was found, kept for a minute
        self._tg_new: dict[str, Any] = {}       # a Telegram bot that waits for its owner's /start
        if any(s["s"] in ("wait", "run") for s in self._first_state().get("steps") or []):   # a power cut in the middle
            timer = threading.Timer(8.0, self._first_go_on)
            timer.daemon = True
            timer.start()

    def _first_state(self) -> dict[str, Any]:
        raw = self._r._state.get(STATE_KEY) if self._r._state is not None else None
        return raw if isinstance(raw, dict) else {}

    def _first_save(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            now = {**self._first_state(), **changes}
            if self._r._state is not None:
                self._r._state.set(STATE_KEY, now, durable=True)
        return now

    @property
    def first_open(self) -> bool:
        return bool(self._first_state().get("on"))

    def _first_begin(self, uid: int, lang: str, zone: str) -> None:
        """The first account has just been made: take over its browser's language and time zone."""
        self._first_save(on=True, uid=uid, steps=[])
        if lang:
            self._r._choose_language(uid, lang, True)
        if self._r._state is not None:
            self._r._state.set("language_selected", True, durable=True)
        if zone and clock.supported() and not self._r._tz_setting():
            try:
                self._store({("bot", "timezone"): clock.normalize(zone)})
            except ValueError:
                LOG.info("The browser's time zone %r is not known here.", zone)

    # ---- what is there, and what is proposed ----

    def _first_look(self) -> dict[str, Any]:
        seen = self._first_seen
        if seen and time.monotonic() - seen["at"] < 60:
            return dict(seen["data"])
        r, mem = self._r, _read_meminfo()
        snap = collect_system_snapshot(skip_standby=True)
        router, state = _keenetic("version"), r._setup_qbt_state()
        names = {os.path.realpath(str(s.get("path") or "/")): _clean_storage_name(s) for s in r._fm_storages()}
        disks = []
        for f in r._setup_folders():   # a disk's mount folder is a long number to its owner: say its name instead
            base = next((b for b in upwards(os.path.realpath(f["path"])) if b in names and b != "/"), "")
            disks.append({"n": names.get(base) or os.path.dirname(f["path"]) or "/", "p": f["path"], "free": f["free"],
                          "s": f"{names[base]} › {os.path.relpath(os.path.realpath(f['path']), base)}" if base else f["path"]})
        data = {"model": str(router.get("description") or router.get("model") or snap.get("os_name") or snap.get("hostname") or ""),
                "ram": int(mem.get("MemTotal", 0)), "swap": int(mem.get("SwapTotal", 0)), "disks": disks, "qbt": state, "opkg": opkg_available(),
                "ver": self._first_version() if state == "connected" else "", "dns": keendns_name(_keenetic("ndns")),
                "room": bool(r._setup_free() >= 150 * 1024 * 1024)}
        self._first_seen = {"at": time.monotonic(), "data": data}
        return dict(data)

    def _first_version(self) -> str:
        try:
            return str(self._r._qbt.get_app_version())
        except QBittorrentError:
            return ""

    def _first_plan(self, seen: dict[str, Any]) -> list[dict[str, Any]]:
        """The proposal: {"k", "on": ticked, "no": why it cannot be done}. Only what makes sense here is listed."""
        plan: list[dict[str, Any]] = []
        if self._swap_place(seen):
            plan.append({"k": "swap", "on": True})
        if seen["qbt"] in ("missing", "fresh", "temp", "stopped"):
            plan.append({"k": "qbt", "on": True, "no": "" if seen["room"] or seen["qbt"] != "missing" else "space"})
        elif seen["qbt"] in ("login", "unsupported"):
            plan.append({"k": "login", "on": False, "no": seen["qbt"]})
        if not self._r._default_save_path and seen["disks"]:
            plan.append({"k": "path", "on": True})
        if not self._r._setup_protected():
            plan.append({"k": "prot", "on": True})
        if not self._r._flows.busy():
            plan.append({"k": "goals", "on": True})
        if not self._r._cfg_section("digest").get("enabled"):
            plan.append({"k": "report", "on": True})
        return plan

    def _swap_place(self, seen: dict[str, Any]) -> str:
        """Where a swap file could go, "" when none is needed or possible: a small device without any swap."""
        if not seen["ram"] or seen["ram"] >= LOW_RAM or seen["swap"] or not opkg_available() or SWAP_SCRIPT.exists() or os.geteuid() != 0:
            return ""
        try:
            kinds = {line.split()[1]: line.split()[2] for line in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines() if len(line.split()) > 2}
        except OSError:
            return ""
        rows = [m for m in discover_storage_mounts() if kinds.get(str(m["path"]).replace(" ", "\\040")) in _NATIVE and int(m.get("free") or 0) > 8 * SWAP_MB * 1024 * 1024]
        rows.sort(key=lambda m: -int(m["free"]))
        return str(rows[0]["path"]) if rows else ""

    def _first_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._owner_only(sess)
        state = self._first_state()
        out: Reply = {"on": bool(state.get("on")), "steps": state.get("steps") or [], "part": "", "tg": self._first_tg_view(), "new": self._first_new(state)}
        job = self._r._setup_data()["job"]
        if job["running"]:
            out["part"] = str(job["phase"])
        if args.get("live"):
            return out
        seen, web = self._first_look(), self._r._cfg_section("web")
        bot = self._r._tg_health
        return {**out, "seen": seen, "plan": self._first_plan(seen), "path": str(self._r._default_save_path or ""), "zone": self._r._tz_setting() or clock.now_label(),
                "url": str(web.get("public_url") or ""), "lan": str(web.get("lan_url") or ""), "port": int(web.get("port") or 7268),
                "bot": str(bot[1]) if bot[0] else ""}

    def _first_new(self, state: dict[str, Any]) -> dict[str, str]:
        """The sign-in of a qBittorrent this page has installed, for the owner and until the page is finished
        (also when the device restarted in between)."""
        if not state.get("on") or not any(s["k"] == "qbt" and s["s"] == "ok" for s in state.get("steps") or []):
            return {}
        cfg = self._r._cfg_section("qbittorrent")
        return {"user": str(cfg.get("username") or ""), "password": str(cfg.get("password") or "")}

    # ---- doing it ----

    def _first_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._owner_only(sess)
        act = args.get("a")
        if act == "tg":
            return self._first_tg(sess, str(args.get("token") or "").strip())
        if act == "tgstop":
            self._tg_new = {}
            return {"ok": True}
        if act == "url":
            return self._first_url(sess, str(args.get("url") or ""))
        if act == "end":
            self._first_save(on=False)
            if self._tg_new.get("got"):
                self._thread(self._restart_self)
                return {"ok": True, "restart": True}
            return {"ok": True}
        if act != "go":
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        picks, path = args.get("picks"), str(args.get("path") or "")
        if not isinstance(picks, list) or any(p not in STEPS for p in picks):
            raise ApiError(400, "bad_request")
        if path and path not in [f["path"] for f in self._r._setup_folders()]:   # only the places the page offered
            raise ApiError(400, "field", field="path")
        if self._first_run.locked():
            raise ApiError(409, "busy")
        steps = [{"k": k, "s": "wait", "m": ""} for k in STEPS if k in picks or k == "check"]
        self._first_save(on=True, uid=sess.uid, path=path, steps=steps)
        self._audit(sess, "setup-first", detail=",".join(picks))
        self._thread(self._first_go_on)
        return {"ok": True}

    def _first_go_on(self) -> None:
        """Carry out what is still waiting. One step that fails does not stop those that do not need it."""
        if not self._first_run.acquire(blocking=False):
            return
        try:
            state = self._first_state()
            steps = [dict(s) for s in state.get("steps") or []]
            for step in steps:
                if step["s"] not in ("wait", "run") or self._r._shutdown_event.is_set():
                    continue
                step.update(s="run", m="")
                self._first_save(steps=steps)
                try:
                    step.update(s="ok", m=str(getattr(self, f"_do_{step['k']}")(state) or ""))
                except (SetupError, OSError, ValueError, ConfigError, QBittorrentError, subprocess.SubprocessError) as exc:
                    step.update(s="bad", m=str(exc)[:240] or type(exc).__name__)
                except Exception as exc:
                    LOG.exception("First setup step %s failed", step["k"])
                    step.update(s="bad", m=str(exc)[:240] or type(exc).__name__)
                if self._r._shutdown_event.is_set() and step["s"] == "bad":
                    step.update(s="wait", m="")   # the bot is stopping: it goes on when it is back
                self._first_save(steps=steps)
            self._first_seen = {}
        finally:
            self._first_run.release()

    def _do_swap(self, state: dict[str, Any]) -> str:
        self._first_seen = {}
        place = self._swap_place(self._first_look())
        if not place:
            return ""
        file = Path(place) / ".qbot.swap"
        try:
            with file.open("wb") as fh:   # written in full: a swap file must not have holes
                os.chmod(file, 0o600)
                block = b"\0" * (1 << 20)
                for _ in range(SWAP_MB):
                    if self._r._shutdown_event.is_set():
                        raise SetupError("stopped")
                    fh.write(block)
                fh.flush()
                os.fsync(fh.fileno())
            for cmd in (["mkswap", str(file)], ["swapon", str(file)]):
                done = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
                if done.returncode:
                    raise SetupError((done.stderr or done.stdout or cmd[0]).strip()[:200])
        except (OSError, SetupError, subprocess.SubprocessError):
            file.unlink(missing_ok=True)
            raise
        SWAP_SCRIPT.write_text('#!/bin/sh\n# Made by qBot: the swap file of this device. Delete this script and the file to undo it.\n'
                               f'FILE="{file}"\ncase "$1" in\n    start) i=0; while [ "$i" -lt 60 ] && [ ! -f "$FILE" ]; do sleep 1; i=$((i+1)); done; swapon "$FILE" ;;\n'
                               '    stop) swapoff "$FILE" ;;\n    check) grep -q "$FILE" /proc/swaps && echo alive || echo dead ;;\nesac\n', encoding="utf-8")
        os.chmod(SWAP_SCRIPT, 0o755)   # noqa: S103 - a service script must be executable
        return f"{SWAP_MB} MB"

    def _do_qbt(self, state: dict[str, Any]) -> str:
        r = self._r
        if not r._setup_begin("qbt"):
            raise SetupError(r._tr.t("su_busy"))
        uid, path = int(state.get("uid") or 0), str(state.get("path") or "")
        with r._tr.for_user(uid):
            job = r._setup_work(uid, lambda phase: r._setup_qbt(uid, path or (r._setup_folders() or [{"path": ""}])[0]["path"], "", phase))
        if not job["ok"]:
            raise SetupError(str(job["error"]))
        return self._first_version()

    def _do_path(self, state: dict[str, Any]) -> str:
        r = self._r
        path = str(r._default_save_path or state.get("path") or "") or (r._setup_folders() or [{"path": ""}])[0]["path"]
        if not path:
            raise SetupError(r._tr.t("su_folder_pick"))
        r._setup_set_folder(path)
        return path

    def _do_prot(self, state: dict[str, Any]) -> str:
        self._r._setup_protect()
        return ""

    def _do_goals(self, state: dict[str, Any]) -> str:
        """The goals that are of use on every device. They ask before they delete or update anything."""
        goals = self._r._flows.config()["goals"]
        self._store({("flows", "goals"): {k: {**v, "on": v["on"] or k in ("disk", "repair", "night")} for k, v in goals.items()}})
        return ""

    def _do_report(self, state: dict[str, Any]) -> str:
        self._store({("digest", "enabled"): True})
        return ""

    def _do_check(self, state: dict[str, Any]) -> str:
        """The last look: qBittorrent answers, and files can be written where they will be downloaded to."""
        r = self._r
        try:
            version = r._qbt.get_app_version()
        except QBittorrentError as exc:
            login = r._setup_qbt_state() == "login"
            raise SetupError(self._plain(r._tr.t("su_q_login") if login else r._tr.t("su_err_connect", error=str(exc)[:120]))) from exc
        path = str(r._default_save_path or "")
        if path:
            probe = Path(path) / f".qbot-{secrets.token_hex(4)}"
            probe.write_bytes(b"ok")
            probe.unlink()
        return f"qBittorrent {version}"

    # ---- the address for everywhere ----

    def _first_url(self, sess: AppSession, url: str) -> Reply:
        """Save the address for everywhere once this very bot has answered there."""
        self._need_pin(sess)
        url = url.strip().rstrip("/")
        parts = urlsplit(url if "://" in url else f"https://{url}")
        if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username or parts.path.strip("/"):
            raise ApiError(400, "field", field="url")
        url = f"https://{parts.netloc}"
        req = urllib.request.Request(f"{url}/ui/api/words?l=tr", headers={"X-QBot": "1", "User-Agent": "qBot"})
        try:
            with urllib.request.urlopen(req, timeout=12, context=tls()) as resp:
                run, body = resp.headers.get("X-Run", ""), resp.read(64)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            code = getattr(exc, "code", 0)
            raise ApiError(502, "url_closed" if code in (401, 403) else "url_down", msg=str(exc)[:120]) from exc
        if run != getattr(self, "boot", "") or not body.startswith(b"{"):
            raise ApiError(502, "url_other")
        self._store({("web", "public_url"): url})
        self._audit(sess, "web-url", detail=url)
        return {"url": url}

    # ---- Telegram, for those who want it ----

    def _first_tg_view(self) -> dict[str, Any]:
        new = self._tg_new
        if not new:
            return {}
        if not new.get("got") and time.monotonic() > new["until"]:
            self._tg_new = {}
            return {"late": True}
        return {k: new.get(k) for k in ("bot", "url", "size", "path", "got")}

    def _first_tg(self, sess: AppSession, token: str) -> Reply:
        """A bot token; its owner is whoever opens the link and presses Start."""
        self._need_pin(sess)
        if not re.fullmatch(r"\d{5,20}:[\w-]{20,80}", token):
            raise ApiError(400, "field", field="token")
        self._r._mask_secret(token)
        client = TelegramClient(bot_token=token, user_agent=f"qBot/{self._r._app_version}")
        try:
            name = str(client.get_me().get("username") or "")
        except TelegramAPIError as exc:
            raise ApiError(400, "field", field="token") from exc
        except TelegramError as exc:
            raise ApiError(502, "tg_reach") from exc
        code = secrets.token_hex(8)
        url = f"https://t.me/{name}?start={code}"
        size, dark = qr.path(url)
        new = self._tg_new = {"bot": name, "url": url, "size": size, "path": dark, "got": "", "until": time.monotonic() + TG_WAIT_SEC}
        self._thread(self._first_tg_wait, client, token, code, new)
        self._audit(sess, "telegram-token", detail=name)
        return self._first_tg_view()

    def _first_tg_wait(self, client: TelegramClient, token: str, code: str, new: dict[str, Any]) -> None:
        offset: int | None = None
        while self._tg_new is new and time.monotonic() < new["until"] and not self._r._shutdown_event.is_set():
            try:
                updates = client.get_updates(offset=offset, timeout=10)
            except TelegramError:
                time.sleep(3)
                continue
            for update in updates:
                offset = int(update["update_id"]) + 1
                msg = update.get("message") or {}
                who = msg.get("from") or {}
                if (msg.get("chat") or {}).get("type") != "private" or who.get("is_bot") or type(who.get("id")) is not int or str(msg.get("text") or "").strip() != f"/start {code}":
                    continue
                self._store({("telegram", "bot_token"): token, ("telegram", "admin_ids"): [who["id"]]})
                new["got"] = str(who.get("first_name") or who.get("username") or who["id"])
                try:
                    client.get_updates(offset=offset, timeout=0)   # taken: the bot must not meet it again
                except TelegramError:
                    pass
                return
