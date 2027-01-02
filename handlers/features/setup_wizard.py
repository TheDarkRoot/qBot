"""First-time setup from Telegram: a checklist (`/setup`) whose steps install and connect what is missing.

The Mini App shows the same checklist (handlers/miniapp/setup.py), so everything that decides or changes
something is here once. A qBittorrent that already has a password is never changed.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import qbt_setup
from core.config import ConfigError
from core.formatters import format_size
from handlers.features._shared import FeatureBase
from monitor.entware_ops import control_entware_service, install_opkg_packages, opkg_available
from monitor.system_info import _read_meminfo, _read_process_rss, discover_storage_mounts
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

SSH_PACKAGES = ["openssh-client", "openssh-keygen"]
NEED_FREE = 150 * 1024 * 1024        # qBittorrent with the Qt and libtorrent packages it needs
MIN_STORAGE = 1024 ** 3              # smaller places are the router's own flash, not somewhere to download to
LOW_RAM = 400 * 1024 * 1024
PACKAGES_SEC = 1500                  # a slow USB stick and a slow line
CONNECT_SEC = 150
PASSWORD_SHOWN_SEC = 300
PHASES = ("packages", "settings", "start", "connect")


class SetupError(Exception):
    """A step that did not work; the text is for the person who started it."""


class SetupWizardMixin(FeatureBase):
    # ---- what is there ----

    def _setup_data(self) -> dict[str, Any]:
        """The running or last job, the choices made so far and the password to show once."""
        with self._lock:
            if not hasattr(self, "_setup_state"):
                self._setup_state: dict[str, Any] = {"job": {"what": "", "running": False, "phase": "", "error": "", "ok": None}, "picks": {}, "shown": {}}
            return self._setup_state

    def _setup_qbt_state(self) -> str:
        """connected | login (answers, but not to our password) | temp (runs, no password of its own) |
        stopped (has a password, does not run) | fresh (installed, never set up) | missing | unsupported."""
        try:
            if self._qbt.get_app_version():
                return "connected"
        except QBittorrentError:
            pass
        service = qbt_setup.find_service()
        running = _read_process_rss("qbittorrent") > 0
        if service is None:
            return "login" if running else "missing" if opkg_available() and not qbt_setup.installed() else "unsupported"
        try:
            protected = service.conf is None or qbt_setup.has_password(service.conf_text())
        except (OSError, ValueError):
            protected = True
        if running:
            return "login" if protected else "temp"
        return "stopped" if protected else "fresh"

    def _setup_folders(self) -> list[dict[str, Any]]:
        """Places for the download folder, the one with the most room first."""
        now = str(self._default_save_path or "")
        try:
            found = discover_storage_mounts(explicit_paths=[now] if now else None, preferred_path=now)
        except OSError:
            found = []
        rows = [s for s in found if int(s.get("total") or 0) >= MIN_STORAGE]
        rows.sort(key=lambda s: -int(s.get("free") or 0))
        out: list[dict[str, Any]] = []
        for s in rows[:8]:
            base = str(s["path"]).rstrip("/")
            inside = bool(now) and (now == base or now.startswith(base + "/"))
            out.append({"path": now if inside else f"{base}/Downloads", "free": int(s.get("free") or 0)})
        if now:
            out.sort(key=lambda s: s["path"] != now)
        return out

    def _setup_pick(self, uid: int) -> dict[str, str]:
        """This person's choices for the installation: folder and, if they typed one, the password."""
        picks: dict[int, dict[str, str]] = self._setup_data()["picks"]
        folders = self._setup_folders()
        return picks.setdefault(uid, {"path": folders[0]["path"] if folders else "", "password": ""})

    def _setup_protected(self) -> bool:
        return all(bool(self._cfg_section(s).get("enabled")) for s in ("auto_recover", "disk_guard", "wan_monitor")) and \
            (bool(self._cfg_section("watchdog").get("enabled")) or qbt_setup.find_service() is None)

    def _setup_steps(self, state: str = "") -> list[tuple[bool, str, str]]:
        """Each step as (done, label key, button). The Mini App opens its own pages for the same keys."""
        return [
            (True, "setup_step_lang", "ln:open"),
            ((state or self._setup_qbt_state()) == "connected", "setup_step_clients", "su:q"),
            (bool(self._default_save_path), "setup_step_path", "su:d"),
            (bool(self._computer.ssh.backend()), "btn_computer", "su:c"),
            (bool(self._terminal.enabled), "btn_terminal", "sh:m"),
            (self._setup_protected(), "su_step_protect", "su:p"),
        ]

    # ---- jobs ----

    def _setup_begin(self, what: str) -> bool:
        data = self._setup_data()
        with self._lock:
            if data["job"]["running"]:
                return False
            data["job"] = {"what": what, "running": True, "phase": "", "error": "", "ok": None}
            return True

    def _setup_work(self, uid: int, work: Callable[[Callable[[str], None]], None], on_phase: Callable[[str], None] | None = None) -> dict[str, Any]:
        """Run a job that _setup_begin has claimed; the outcome stays readable in its state."""
        job = self._setup_data()["job"]

        def phase(name: str) -> None:
            job["phase"] = name
            if on_phase is not None:
                on_phase(name)
        error = ""
        try:
            work(phase)
        except SetupError as exc:
            error = str(exc)
        except (OSError, ValueError, ConfigError, QBittorrentError) as exc:
            error = str(exc)[:240] or type(exc).__name__
        except Exception as exc:
            self._logger.exception("Setup step %s failed", job["what"])
            error = str(exc)[:240] or type(exc).__name__
        finally:
            job.update(running=False, error=error, ok=not error)
        self._audit.record(uid, f"setup:{job['what']}", "fail" if error else "ok", error[:80])
        return job

    def _setup_ssh(self, phase: Callable[[str], None]) -> None:
        phase("packages")
        done = install_opkg_packages(SSH_PACKAGES, timeout=PACKAGES_SEC)
        if not self._computer.ssh.backend():
            raise SetupError(str(done.get("error") or "ssh")[:240])

    def _setup_free(self) -> int:
        try:
            return shutil.disk_usage("/opt").free
        except OSError:
            return 0

    def _setup_qbt(self, uid: int, path: str, password: str, phase: Callable[[str], None]) -> None:
        """Install qBittorrent if needed, give it a password before it starts, start it and connect the bot."""
        t = self._tr.t
        state = self._setup_qbt_state()
        if state == "connected":
            return
        if state in ("login", "unsupported"):
            raise SetupError(t("su_q_login" if state == "login" else "su_q_unsup"))
        if state == "missing":
            if self._setup_free() < NEED_FREE:
                raise SetupError(t("su_low_space", need=format_size(NEED_FREE)))
            phase("packages")
            done = install_opkg_packages(["qbittorrent"], timeout=PACKAGES_SEC)
            if not done.get("ok"):
                raise SetupError(str(done.get("error"))[:240])
        service = qbt_setup.find_service()
        if service is None or service.conf is None:
            raise SetupError(t("su_err_script"))
        phase("settings")
        cfg = self._cfg_section("qbittorrent")
        saved = str(cfg.get("password") or "")
        user = qbt_setup.username_of(service.conf_text())
        if qbt_setup.has_password(service.conf_text()):   # stopped: start it again and use what is known
            password = password or saved
            if not password:
                raise SetupError(t("su_q_login"))
        else:
            password = password or qbt_setup.make_password()
            if not qbt_setup.valid_password(password):
                raise SetupError(t("su_pw_bad"))
            if path:
                self._setup_make_folder(path)
            if state == "temp":
                self._setup_stop(service)
            self._mask_secret(password)
            user = qbt_setup.write_first_settings(service, password, path)
            # Known to the bot before the start: if a later part fails, trying again goes on from here.
            values: dict[tuple[str, str], Any] = {("qbittorrent", "url"): service.url, ("qbittorrent", "username"): user, ("qbittorrent", "password"): password}
            if path:
                values["qbittorrent", "default_save_path"] = path
            if not str(self._cfg_section("watchdog").get("restart_command") or ""):
                values["watchdog", "restart_command"] = f"{service.script} restart"
            self._save_cfg(values)
            self._setup_data()["shown"] = {"uid": uid, "user": user, "password": password, "until": time.monotonic() + PASSWORD_SHOWN_SEC}
            self._setup_wait_disk(path)
        phase("start")
        ok, said = control_entware_service(service.script.name, "start", init_dir=service.script.parent)
        if not ok:
            raise SetupError(t("su_err_start", error=said[:160]))
        phase("connect")
        self._setup_connect(service.url, user, password)

    def _setup_make_folder(self, path: str) -> None:
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
            if not os.access(path, os.W_OK):
                raise PermissionError(path)
        except OSError as exc:
            raise SetupError(self._tr.t("su_err_folder", path=path)) from exc

    def _setup_stop(self, service: qbt_setup.Service) -> None:
        control_entware_service(service.script.name, "stop", init_dir=service.script.parent)
        end = time.monotonic() + 30
        while _read_process_rss("qbittorrent") > 0:
            if time.monotonic() > end:
                raise SetupError(self._tr.t("su_err_stop"))
            time.sleep(1)

    def _setup_wait_disk(self, path: str) -> None:
        """At boot qBittorrent waits for a download disk that is mounted late (as the console installer sets up)."""
        import setup
        try:
            setup.apply_wait_mount(path)
        except OSError as exc:
            self._logger.warning("The service script could not be extended: %s", exc)

    def _setup_connect(self, url: str, user: str, password: str) -> None:
        end, last = time.monotonic() + CONNECT_SEC, ""
        while True:
            try:
                self._qbt.test_and_update_credentials(base_url=url, username=user, password=password)
                return
            except QBittorrentError as exc:
                last = str(exc)
            if time.monotonic() > end:
                raise SetupError(self._tr.t("su_err_connect", error=last[:160]))
            time.sleep(3)

    def _mask_secret(self, secret: str) -> None:
        if secret and secret not in self._secrets:
            self._secrets.append(secret)   # masked in logs from now on

    def _setup_set_folder(self, path: str) -> None:
        self._setup_make_folder(path)
        self._save_cfg({("qbittorrent", "default_save_path"): path})

    def _setup_protect(self) -> None:
        """The protections the console installer recommends, plus the internet watch."""
        values: dict[tuple[str, str], Any] = {("auto_recover", "enabled"): True, ("oom_guardian", "enabled"): True, ("wan_monitor", "enabled"): True,
                                              ("auto_tasks", "qbot_update_enabled"): True, ("disk_guard", "enabled"): True}
        service = qbt_setup.find_service()
        command = str(self._cfg_section("watchdog").get("restart_command") or "") or (f"{service.script} restart" if service else "")
        if command:
            values["watchdog", "restart_command"], values["watchdog", "enabled"] = command, True
        if self._default_save_path and not str(self._cfg_section("disk_guard").get("path") or ""):
            values["disk_guard", "path"] = str(self._default_save_path)
        self._save_cfg(values)

    def _setup_shown(self, uid: int) -> dict[str, str]:
        """The new sign-in, for the person who started the installation and only for some minutes."""
        data = self._setup_data()
        shown = data["shown"]
        if not shown or shown["until"] < time.monotonic():
            data["shown"] = {}
            return {}
        return {"user": shown["user"], "password": shown["password"]} if shown["uid"] == uid else {}

    # ---- texts both surfaces use (Telegram HTML) ----

    def _setup_qbt_text(self, state: str) -> str:
        t = self._tr.t
        if state == "connected":
            return t("su_q_ok")
        text = t({"login": "su_q_login", "temp": "su_q_temp", "stopped": "su_q_stopped", "fresh": "su_q_temp", "missing": "su_q_missing", "unsupported": "su_q_unsup"}[state])
        if state == "missing":
            mem = _read_meminfo()
            free, total = self._setup_free(), int(mem.get("MemTotal", 0))
            text += "\n\n" + t("su_space", free=format_size(free), ram=format_size(total))
            if free < NEED_FREE:
                text += "\n⚠️ " + t("su_low_space", need=format_size(NEED_FREE))
            if total and total < LOW_RAM and not mem.get("SwapTotal", 0):
                text += "\n⚠️ " + t("su_low_ram")
        return text

    def _setup_protect_items(self) -> list[str]:
        t = self._tr.t
        names = [t("setup_p_watchdog"), t("setup_p_auto_recover"), t("setup_p_disk_guard"), t("setup_p_oom_guardian"), t("su_p_wan"), t("setup_p_update_notify")]
        return [n[:1].upper() + n[1:] for n in names]

    # ---- panels in the chat ----

    def _render_setup_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        steps = self._setup_steps()
        done = sum(1 for s in steps if s[0])
        lines = [*([banner, ""] if banner else []), t("setup_title"), t("setup_progress", done=done, total=len(steps)), "", t("setup_intro")]
        rows: list[list[dict[str, str]]] = [[{"text": f"{'✅' if ok else '⬜'} {t(label)}", "callback_data": target}] for ok, label, target in steps]
        if done >= len(steps):
            lines.append("\n" + t("setup_all_done"))
        rows.append([self._btn_refresh("su:r"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_setup_qbt(self, uid: int, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        job, rows = self._setup_data()["job"], []
        head = ("" if not banner else banner + "\n\n") + f"⬇️ <b>{t('setup_step_clients')}</b>\n\n"
        if job["running"]:
            return head + self._setup_phase_text(job), {"inline_keyboard": [[self._btn_refresh("su:q"), self._btn_back("su:r")]]}
        state = self._setup_qbt_state()
        text = head + self._setup_qbt_text(state)
        if state in ("missing", "fresh", "temp"):
            pick = self._setup_pick(uid)
            if pick["path"]:
                text += "\n\n" + t("setup_save", path=escape_html(pick["path"]))
                rows.append([{"text": f"📁 {t('su_btn_folder')}", "callback_data": "su:qf"}])
            text += "\n" + t("su_pw_own" if pick["password"] else "su_pw_auto") + "\n\n<i>" + t("su_notice") + "</i>"
            rows.append([{"text": f"🔑 {t('su_btn_pw')}", "callback_data": "su:pw"}])
            rows.insert(0, [{"text": f"✅ {t('su_btn_install' if state == 'missing' else 'su_btn_fix')}", "callback_data": "su:go:q"}])
        elif state == "stopped":
            rows.append([{"text": f"▶️ {t('su_btn_start')}", "callback_data": "su:go:q"}])
        if state != "connected":
            rows.append([{"text": f"🔐 {t('su_btn_creds')}", "callback_data": "cf:sec"}])
        rows.append([self._btn_refresh("su:q"), self._btn_back("su:r"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _setup_phase_text(self, job: dict[str, Any]) -> str:
        """The parts of the job, the finished ones ticked."""
        at = PHASES.index(job["phase"]) if job["phase"] in PHASES else 0
        names = PHASES if job["what"] == "qbt" else PHASES[:1]
        return "\n".join(f"{'✅' if i < at else '⏳' if i == at else '▫️'} {self._tr.t('su_ph_' + p)}" for i, p in enumerate(names))

    def _render_setup_folders(self, back: str, kind: str) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        rows = [[{"text": f"{f['path']} ({format_size(f['free'])})", "callback_data": f"su:{kind}:{i}"}] for i, f in enumerate(self._setup_folders())]
        text = t("su_folder_pick")
        if kind == "ds":
            if self._default_save_path:
                text = t("setup_save", path=escape_html(str(self._default_save_path))) + "\n\n" + text
            rows.append([{"text": f"✏️ {t('btn_set_path')}", "callback_data": "cf:in:path"}])
        rows.append([self._btn_back(back), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _render_setup_ssh(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t, job = self._tr.t, self._setup_data()["job"]
        rows: list[list[dict[str, str]]] = []
        if job["running"]:
            text = self._setup_phase_text(job)
        elif self._computer.ssh.backend():
            text = t("su_pc_done")
            rows.append([{"text": f"💻 {t('btn_computer')}", "callback_data": "pc:m"}])
        elif opkg_available():
            text = t("su_pc_need")
            rows.append([{"text": f"📦 {t('su_btn_ssh')}", "callback_data": "su:go:c"}])
        else:
            text = t("pc_client_missing")
        rows.append([self._btn_refresh("su:c"), self._btn_back("su:r"), self._btn_home()])
        return (banner + "\n\n" if banner else "") + text, {"inline_keyboard": rows}

    def _render_setup_protect(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        done = self._setup_protected()
        text = t("su_prot_on" if done else "su_prot_intro") + "\n\n" + "\n".join("• " + x for x in self._setup_protect_items())
        rows = [] if done else [[{"text": f"🛡 {t('su_btn_prot')}", "callback_data": "su:go:p"}]]
        return text, {"inline_keyboard": [*rows, [self._btn_back("su:r"), self._btn_home()]]}

    # ---- buttons ----

    def _cb_su(self, ctx: CallbackCtx) -> None:
        sub, arg = (ctx.parts[1] if len(ctx.parts) > 1 else "r"), (ctx.parts[2] if len(ctx.parts) > 2 else "")
        if sub == "go":
            self._setup_go(ctx, arg)
            return
        toast: str | None = None
        if sub == "x":
            self._setup_data()["shown"] = {}
        if sub in ("qs", "ds"):
            folders = self._setup_folders()
            if arg.isdigit() and int(arg) < len(folders):
                path = folders[int(arg)]["path"]
                if sub == "qs":
                    self._setup_pick(ctx.user_id)["path"] = path
                else:
                    try:
                        self._setup_set_folder(path)
                        toast = self._tr.t("settings_saved")
                    except SetupError as exc:
                        self._ack(ctx.cb_id, str(exc)[:190], alert=True)
                        return
        if sub in ("q", "qs"):
            text, markup = self._render_setup_qbt(ctx.user_id)
        elif sub == "qf":
            text, markup = self._render_setup_folders("su:q", "qs")
        elif sub == "d":
            text, markup = self._render_setup_folders("su:r", "ds")
        elif sub == "c":
            text, markup = self._render_setup_ssh()
        elif sub == "p":
            text, markup = self._render_setup_protect()
        elif sub == "pw":
            self._set_pending(ctx.chat_id, ctx.user_id, "su:pw", ctx.msg_id, {"uid": ctx.user_id})
            text, markup = self._tr.t("su_pw_prompt"), {"inline_keyboard": [[self._btn_cancel("su:q")]]}
        else:
            text, markup = self._render_setup_panel()
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id, toast)

    def _setup_go(self, ctx: CallbackCtx, what: str) -> None:
        t = self._tr.t
        if what == "p":
            self._setup_protect()
            self._audit.record(ctx.user_id, "setup:protect", "ok", "")
            text, markup = self._render_setup_panel()
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            self._ack(ctx.cb_id, t("settings_saved"))
            return
        if what not in ("q", "c"):
            self._ack(ctx.cb_id)
            return
        if not self._setup_begin("qbt" if what == "q" else "ssh"):
            self._ack(ctx.cb_id, t("su_busy"), alert=True)
            return
        self._ack(ctx.cb_id)
        self._run_bg(self._setup_bg, ctx.chat_id, ctx.msg_id, ctx.user_id, what)

    def _setup_bg(self, chat_id: int, msg_id: int, uid: int, what: str) -> None:
        def show(_phase: str) -> None:
            text, markup = self._render_setup_qbt(uid) if what == "q" else self._render_setup_ssh()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        if what == "c":
            job = self._setup_work(uid, self._setup_ssh, show)
        else:
            pick = dict(self._setup_pick(uid))
            job = self._setup_work(uid, lambda phase: self._setup_qbt(uid, pick["path"], pick["password"], phase), show)
        if not job["ok"]:
            banner = "❌ " + self._tr.t("su_fail", error=escape_html(job["error"]))
            text, markup = self._render_setup_qbt(uid, banner) if what == "q" else self._render_setup_ssh(banner)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        if what == "c":
            text, markup = self._render_setup_ssh()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        self._setup_data()["picks"].pop(uid, None)
        self._setup_finish_chat(chat_id, msg_id, uid)

    def _setup_finish_chat(self, chat_id: int, msg_id: int, uid: int) -> None:
        t, new = self._tr.t, self._setup_shown(uid)
        ready = "🎉 " + t("su_done")
        if not new:
            text, markup = self._render_setup_panel(ready)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        text = ready + "\n\n" + t("su_pw_show", user=escape_html(new["user"]), password=escape_html(new["password"]), minutes=PASSWORD_SHOWN_SEC // 60)
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": [[{"text": f"✅ {t('su_btn_saved')}", "callback_data": "su:x"}]]})

        def hide() -> None:
            if self._setup_data()["shown"]:   # not already closed with the button
                self._setup_data()["shown"] = {}
                panel, buttons = self._render_setup_panel(ready)
                self._update_msg(chat_id, msg_id, panel, reply_markup=buttons)
        timer = threading.Timer(PASSWORD_SHOWN_SEC, self._lang_bound(hide))
        timer.daemon = True
        timer.start()

    def _input_su(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        uid = int(meta.get("uid") or 0)
        if not cancelled:
            if not qbt_setup.valid_password(val):
                raise ValueError(self._tr.t("su_pw_bad"))
            self._mask_secret(val)
            self._setup_pick(uid)["password"] = val
        text, markup = self._render_setup_qbt(uid)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
