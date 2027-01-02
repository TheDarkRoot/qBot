"""Mini App: backups: downloading them, restoring one and the weekly encrypted backup.

Deriving a key takes a router many seconds, so everything with a password runs as a job the page follows.
A chosen file stays in memory until it is restored, given up or half an hour old."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.automation_parts.backup import kept_backups
from core.backup_crypto import MIN_PASSWORD_LEN, BackupCryptoError, InsufficientMemoryError, describe_kdf, make_key_record, parse_key_record
from core.miniapp_auth import AppSession
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int
from handlers.miniapp.prefs import is_time
from monitor.backup_ops import (
    build_encrypted_backup,
    build_full_bot_backup,
    decrypt_backup_document,
    parse_backup_document,
    restore_full_bot_backup,
    restore_torrents_from_backup,
)
from monitor.maintenance import build_export_backup

if TYPE_CHECKING:
    from handlers.router import BotRouter

BACKUP_MAX = 4 * 1024 * 1024
PENDING_SEC = 1800.0
PASSWORD_TRIES = 5


class BackupSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "backup"): (Role.ADMIN, "_backup_view"),
        ("POST", "backup"): (Role.ADMIN, "_backup_make"),
        ("POST", "backupfile"): (Role.ADMIN, "_backup_open"),
        ("POST", "backupunlock"): (Role.ADMIN, "_backup_unlock"),
        ("POST", "backuprestore"): (Role.ADMIN, "_backup_restore"),
        ("POST", "autobackup"): (Role.ADMIN, "_auto_backup"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._bk: dict[str, Any] = {"running": "", "id": 0}      # the job, as the page sees it
        self._bk_file: dict[str, Any] | None = None              # the file somebody wants to restore

    @property
    def _config(self) -> Path:
        return Path(self._r._config_path or "config.json")

    def _backup_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        cfg = self._r._ab_cfg()
        try:
            key = describe_kdf(parse_key_record(cfg["key"])[0]) if cfg["key"] else ""
        except BackupCryptoError:
            key = ""
        last = str(self._r._state.get("auto_backup_last_sent") or "") if self._r._state is not None else ""
        with self._lock:
            job = dict(self._bk)
        store = self._r._accounts
        return {"job": job, "file": self._file_info(sess), "min": MIN_PASSWORD_LEN,
                "accounts": None if store is None or store.empty else self._r._backs_up_accounts(),
                "kept": [{"n": p.name, "z": p.stat().st_size, "t": int(p.stat().st_mtime)} for p in kept_backups(self._config)],
                "auto": {"enabled": bool(cfg["enabled"] and cfg["key"]), "weekday": int(cfg["weekday"]) % 7, "time": cfg["time"], "key": key, "last": last}}

    def _start(self, name: str, work: Callable[[], dict[str, Any]]) -> Reply:
        """Run `work` on its own; what it returns (or why it failed) is shown by the page."""
        with self._lock:
            if self._bk["running"]:
                raise ApiError(409, "busy")
            job = self._bk = {"running": name, "id": int(self._bk["id"]) + 1}

        def run() -> None:
            out: dict[str, Any] = {"error": "failed"}
            try:
                out = work()
            except InsufficientMemoryError:
                out = {"error": "backup_memory"}
            except ApiError as exc:
                out = dict(exc.body)
            except Exception as exc:
                LOG.warning("Mini App backup job %s failed: %s", name, exc)
                out = {"error": "failed", "msg": str(exc)[:160]}
            finally:
                with self._lock:
                    self._bk = {"running": "", "id": job["id"], "did": name, **out}
        self._thread(run)
        return {"id": job["id"]}

    # ---- making one ----

    def _backup_make(self, sess: AppSession, role: Role, args: Args) -> Reply:
        kind, cfg = args.get("kind"), self._config
        if kind == "torrents":
            name, content, count = build_export_backup(self._r._qbt)
            if not count:
                raise ApiError(404, "no_torrents")
            self._audit(sess, "backup-torrents", detail=f"{count} torrents")
            return {"url": self._share(content, name)}
        if kind == "masked":
            name, content = build_full_bot_backup(cfg, cfg.parent / "state.json", app_version=self._r._app_version, masked=True)
            self._audit(sess, "backup-masked")
            return {"url": self._share(content, name)}
        if kind in ("kept", "use", "drop"):
            return self._backup_kept(sess, str(kind), str(args.get("name") or ""))
        if kind != "encrypted":
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        password = self._password(args)

        def work() -> dict[str, Any]:
            name, content = build_encrypted_backup(cfg, cfg.parent / "state.json", password, app_version=self._r._app_version)
            self._audit(sess, "backup-encrypted")
            return {"url": self._share(content, name)}
        return self._start("encrypt", work)

    def _backup_kept(self, sess: AppSession, what: str, name: str) -> Reply:
        """One of the weekly backups on the device: download it, take it for restoring or delete it."""
        path = next((p for p in kept_backups(self._config) if p.name == name), None)
        if path is None:
            raise ApiError(404, "backup_gone")
        if what == "drop":
            path.unlink(missing_ok=True)
            self._audit(sess, "backup-drop", detail=name)
            return {"ok": True}
        content = path.read_bytes()
        if what == "use":
            return self._backup_open(sess, Role.ADMIN, {"content": content, "name": name})
        self._audit(sess, "backup-kept", detail=name)
        return {"url": self._share(content, name)}

    @staticmethod
    def _password(args: Args) -> str:
        password = args.get("password")
        if not isinstance(password, str) or not MIN_PASSWORD_LEN <= len(password) <= 200:
            raise ApiError(400, "field", field="password")
        return password

    # ---- restoring one ----

    def _pending(self, sess: AppSession) -> dict[str, Any] | None:
        f = self._bk_file
        if f is not None and time.monotonic() - f["at"] > PENDING_SEC:
            f = self._bk_file = None
        return f if f is not None and f["uid"] == sess.uid else None

    def _file_info(self, sess: AppSession) -> dict[str, Any] | None:
        f = self._pending(sess)
        if f is None:
            return None
        p = f["parsed"]
        return {"name": f["name"], "kind": p["kind"], "date": str(p.get("exported_at") or ""), "version": str(p.get("app_version") or ""),
                "count": int(p.get("count") or 0), "masked": bool(p.get("masked")), "tries": f["tries"],
                "accounts": [u["name"] for u in p.get("accounts") or []] if self._r._accounts is not None else []}

    def _backup_open(self, sess: AppSession, role: Role, args: Args) -> Reply:
        parsed = parse_backup_document(args["content"])
        if parsed["kind"] == "invalid":
            raise ApiError(400, "backup_bad")
        self._bk_file = {"uid": sess.uid, "name": Path(str(args.get("name") or "")).name[:120] or "backup.json", "parsed": parsed, "tries": PASSWORD_TRIES,
                         "at": time.monotonic()}
        return {"file": self._file_info(sess)}

    def _need_file(self, sess: AppSession, *kinds: str) -> dict[str, Any]:
        f = self._pending(sess)
        if f is None or f["parsed"]["kind"] not in kinds:
            raise ApiError(404, "backup_gone")
        return f

    def _backup_unlock(self, sess: AppSession, role: Role, args: Args) -> Reply:
        f, password = self._need_file(sess, "bot_encrypted"), str(args.get("password") or "")[:200]
        if not password:
            raise ApiError(400, "field", field="password")

        def work() -> dict[str, Any]:
            try:
                f["parsed"] = decrypt_backup_document(f["parsed"], password)
            except InsufficientMemoryError:   # not a wrong password: no attempt is used up
                raise
            except ValueError as exc:
                f["tries"] -= 1
                if f["tries"] <= 0:
                    self._bk_file = None
                raise ApiError(403, "backup_password", left=f["tries"]) from exc
            f["at"] = time.monotonic()
            return {"ok": True}
        return self._start("unlock", work)

    def _backup_restore(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if args.get("cancel") is True:
            self._need_file(sess, "bot_encrypted", "torrents_export", "bot_full")
            self._bk_file = None
            return {"ok": True}
        f = self._need_file(sess, "torrents_export", "bot_full")
        parsed = f["parsed"]
        if parsed["kind"] == "torrents_export":
            paused = args.get("paused") is True

            def work() -> dict[str, Any]:
                self._bk_file = None
                res = restore_torrents_from_backup(self._r._qbt, parsed, default_save_path=self._r._default_save_path, start_paused=paused)
                self._audit(sess, "restore-torrents", detail=f"{res['added']} added")
                self._stale("torrents")
                return {"added": res["added"], "skipped": res["skipped"], "failed": res["failed"], "errors": [str(e)[:160] for e in res["errors"][:10]]}
            return self._start("import", work)
        self._need_pin(sess)
        cfg = self._config
        home = str(self._r._cfg_section("web").get("lan_url") or "")
        res = restore_full_bot_backup(parsed, cfg, cfg.parent / "state.json", requester_id=sess.uid if sess.uid > 0 else None, home_url=home)
        self._audit(sess, "restore-full", bool(res["ok"]))
        if not res["ok"]:
            raise ApiError(409, "failed", msg=str(res["error"])[:200])
        self._bk_file = None
        self._r._keep_restored_state(parsed)
        if args.get("accounts") is True:
            self._r._restore_accounts(parsed, self._asking_session())
            self._audit(sess, "restore-accounts", detail=str(len(parsed.get("accounts") or [])))
        self._thread(self._restart_self)   # the restored settings count from the next start
        return {"restart": True}

    @staticmethod
    def _restart_self() -> None:
        from monitor.entware_ops import control_entware_service
        time.sleep(1.0)   # the answer goes out first
        if Path("/opt/etc/init.d/S99qbot").exists():
            control_entware_service("S99qbot", "restart")
            return
        logging.shutdown()   # no service script: the same process begins anew
        os.execv(sys.executable, [sys.executable, *sys.argv])   # noqa: S606 - our own command line

    def _asking_session(self) -> str:
        """The WebUI session this request came with; none in the Mini App."""
        return ""

    # ---- the weekly one ----

    def _auto_backup(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        if "password" in args:   # only the key made from it is kept
            self._need_pin(sess)
            password = self._password(args)

            def work() -> dict[str, Any]:
                record = make_key_record(password)
                self._store({("auto_backup", "key"): record, ("auto_backup", "enabled"): True})
                self._audit(sess, "autobackup-key")
                return {"ok": True}
            return self._start("key", work)
        if args.get("now") is True:
            auto = r._automation
            if auto is None or not r._ab_cfg()["key"]:
                raise ApiError(400, "need_setup")

            def send() -> dict[str, Any]:
                if not auto.send_auto_backup_now(chat_id=self._chat_of(sess)):
                    raise ApiError(502, "failed")
                return {"ok": True}
            return self._start("send", send)
        if "accounts" in args:
            self._need_pin(sess)
        if args.get("enabled") is True and not r._ab_cfg()["key"]:
            raise ApiError(400, "need_setup")
        self._store_checked("auto_backup", args, {"enabled": is_bool, "weekday": is_int(0, 6), "time": is_time, "accounts": is_bool})
        self._audit(sess, "autobackup-set")
        return {"ok": True}
