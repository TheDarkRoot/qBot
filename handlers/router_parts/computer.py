"""My Computer panel: Wake-on-LAN, shutdown / sleep / restart (v2.17.0), several computers and
scheduled wake / shutdown / sleep (v2.28.0).

The first computer lives in the `computer` config section (as before); up to five more are kept in
`computers.extra`, and the schedules in `computers.schedules`. All computers share the router's SSH key.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any

from core import clock
from core import notify_buttons as nb
from core.computer import (
    ComputerManager,
    local_ip_towards,
    normalize_mac,
    read_arp_table,
    validate_ip,
    validate_user,
    windows_setup_script,
)
from core.config import ConfigError
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import _BASE_DIR
from telegram.client import TelegramError, escape_html

_PC_FIELDS = {"pc_name": "name", "pc_mac": "mac", "pc_ip": "ip", "pc_user": "ssh_user"}
_POWER_LABELS = {"off": "btn_pc_off", "sl": "btn_pc_sleep", "rb": "btn_pc_reboot"}
COMPUTER_NAV = ("💻", "btn_computer", "pc:m")
MAX_EXTRA_PCS = 5
MAX_SCHEDULES = 10
SCHEDULE_ACTIONS = {"wake": ("⚡", "btn_pc_wake"), "off": ("⏻", "btn_pc_off"), "sl": ("😴", "btn_pc_sleep")}
SCHEDULE_DAYS = {"daily": "pc_days_daily", "weekdays": "pc_days_weekdays", "weekend": "pc_days_weekend"}
_SCHEDULE_WINDOW = timedelta(minutes=3)  # a schedule still runs when the check comes a little late


def clean_schedules(raw: Any, pc_count: int) -> list[dict[str, Any]]:
    """Validated schedule list (unknown computers, actions, days or times are dropped)."""
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            pc = int(item.get("pc", 0))
            hh, mm = (int(x) for x in str(item.get("time", "")).split(":"))
        except (TypeError, ValueError):
            continue
        if not (0 <= pc < pc_count and 0 <= hh <= 23 and 0 <= mm <= 59):
            continue
        action, days = str(item.get("action", "")), str(item.get("days", "daily"))
        if action not in SCHEDULE_ACTIONS or days not in SCHEDULE_DAYS:
            continue
        out.append({"pc": pc, "action": action, "time": f"{hh:02d}:{mm:02d}", "days": days, "enabled": bool(item.get("enabled", True))})
        if len(out) >= MAX_SCHEDULES:
            break
    return out


def schedule_matches_day(days: str, weekday: int) -> bool:
    return days == "daily" or (days == "weekdays" and weekday < 5) or (days == "weekend" and weekday >= 5)


class ComputerMixin(RouterContext):
    """My Computer: remote wake-up and power actions."""

    # ---- computers ----
    def _pc_list(self) -> list[ComputerManager]:
        """All computers: the primary one (`computer` section) first, then `computers.extra`."""
        primary = getattr(self, "_computer", None)
        if primary is None:
            return []
        extra = getattr(self, "_extra_computers", None)
        if extra is None:
            extra = []
            for item in self._cfg_section("computers")["extra"][:MAX_EXTRA_PCS]:
                if isinstance(item, dict):
                    mgr = ComputerManager(item, _BASE_DIR)
                    mgr.ssh = primary.ssh  # one SSH key for every computer
                    extra.append(mgr)
            self._extra_computers = extra
        return [primary, *extra]

    def _pc_sel(self) -> int:
        """Index of the computer the panel shows (kept within range)."""
        count = len(self._pc_list())
        idx = int(getattr(self, "_pc_index", 0) or 0)
        return idx if 0 <= idx < count else 0

    def _pc(self, idx: int | None = None) -> ComputerManager | None:
        pcs = self._pc_list()
        if not pcs:
            return None
        i = self._pc_sel() if idx is None else idx
        return pcs[i] if 0 <= i < len(pcs) else None

    def _pc_name(self, idx: int | None = None) -> str:
        pc = self._pc(idx)
        i = self._pc_sel() if idx is None else idx
        default = self._tr.t("btn_computer") if i == 0 else f"{self._tr.t('btn_computer')} {i + 1}"
        return (pc.cfg.get("name") if pc else "") or default

    def _live_computers(self, changes: dict[str, Any]) -> None:
        """Settings listener for `computers`: keep the extra managers in step with the saved list."""
        if "extra" not in changes or getattr(self, "_computer", None) is None:
            return
        pcs = self._pc_list()
        extra = pcs[1:]
        wanted = [c for c in changes["extra"] if isinstance(c, dict)][:MAX_EXTRA_PCS]
        for i, item in enumerate(wanted):
            if i < len(extra):
                extra[i].update(**{k: item[k] for k in ComputerManager.FIELDS if k in item})
            else:
                mgr = ComputerManager(item, _BASE_DIR)
                mgr.ssh = pcs[0].ssh
                extra.append(mgr)
        del extra[len(wanted):]
        self._extra_computers = extra

    # ---- status panel line ----
    def _dash_computer_line(self) -> str | None:
        pc = self._pc(0)
        if pc is None:
            return None
        if not any(item.configured() for item in self._pc_list()):
            return self._tr.t("pc_dash_unconf")
        lines = []
        for i, item in enumerate(self._pc_list()[:3]):
            if not item.configured():
                continue
            if item.is_online():
                lines.append(self._tr.t("pc_dash_on", name=escape_html(self._pc_name(i)), ip=escape_html(item.cfg["ip"])))
            else:
                lines.append(self._tr.t("pc_dash_off", name=escape_html(self._pc_name(i))))
        return "\n".join(lines) or self._tr.t("pc_dash_unconf")

    # ---- panels ----
    def _pc_selector_rows(self) -> list[list[dict[str, str]]]:
        """One button per computer when there is more than one (the shown one is marked)."""
        pcs = self._pc_list()
        if len(pcs) < 2:
            return []
        sel = self._pc_sel()
        buttons = [{"text": f"{'• ' if i == sel else ''}💻 {self._pc_name(i)[:20]}", "callback_data": f"pc:sel:{i}"} for i in range(len(pcs))]
        return [buttons[i:i + 3] for i in range(0, len(buttons), 3)]

    def _render_computer_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        pc = self._pc()
        home = [self._btn_home()]
        extra_rows: list[list[dict[str, str]]] = []
        if len(self._pc_list()) <= MAX_EXTRA_PCS:
            extra_rows.append([{"text": f"➕ {t('btn_pc_add')}", "callback_data": "pc:new"}, {"text": f"🗓 {t('btn_pc_schedules')}", "callback_data": "pc:sch"}])
        else:
            extra_rows.append([{"text": f"🗓 {t('btn_pc_schedules')}", "callback_data": "pc:sch"}])
        if pc is None or not pc.configured():
            text = t("pc_not_configured")
            if banner:
                text = f"{banner}\n\n{text}"
            setup_rows = self._pc_selector_rows() + [[{"text": f"⚙️ {t('btn_pc_setup')}", "callback_data": "pc:set"}]]
            if self._pc_sel() > 0 or pc is None:
                setup_rows += extra_rows
            return text, {"inline_keyboard": setup_rows + [home]}
        online = pc.is_online(max_age=5)
        status = t("pc_state_on") if online else (t("pc_state_off") if online is False else t("pc_state_unknown"))
        text = t(
            "pc_panel_msg",
            name=escape_html(self._pc_name()),
            status=status,
            ip=escape_html(pc.cfg["ip"] or "—"),
            mac=escape_html(pc.cfg["mac"]),
            power=t("pc_power_ready") if pc.power_ready() else t("pc_power_missing"),
        )
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = self._pc_selector_rows()
        if not online:
            rows.append([{"text": f"⚡ {t('btn_pc_wake')}", "callback_data": "pc:wk"}])
        if online and pc.power_ready():
            rows.append([
                {"text": f"⏻ {t('btn_pc_off')}", "callback_data": "pc:ask:off"},
                {"text": f"😴 {t('btn_pc_sleep')}", "callback_data": "pc:ask:sl"},
            ])
            rows.append([{"text": f"🔄 {t('btn_pc_reboot')}", "callback_data": "pc:ask:rb"}])
        rows.append([
            {"text": f"⚙️ {t('btn_pc_setup')}", "callback_data": "pc:set"},
            self._btn_refresh("pc:m"),
        ])
        rows += extra_rows
        rows.append(home)
        return text, {"inline_keyboard": rows}

    def _render_computer_setup(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        pc = self._pc()
        if pc is None:
            return self._render_computer_panel(banner)
        be = pc.ssh.backend()
        text = t(
            "pc_setup_msg",
            name=escape_html(pc.cfg["name"] or "—"),
            mac=escape_html(pc.cfg["mac"] or "—"),
            ip=escape_html(pc.cfg["ip"] or "—"),
            user=escape_html(pc.cfg["ssh_user"] or "—"),
            port=pc.cfg["ssh_port"],
            client={"openssh": "OpenSSH", "dropbear": "Dropbear"}.get(be, t("pc_client_none")),
            keystate=t("pc_key_yes") if pc.ssh.has_key() else t("pc_key_no"),
        )
        if banner:
            text = f"{banner}\n\n{text}"
        rows = [
            [{"text": f"🔍 {t('btn_pc_pick')}", "callback_data": "pc:arp"}],
            [{"text": f"🏷 {t('btn_pc_name')}", "callback_data": "pc:in:name"}, {"text": f"🔗 {t('btn_pc_mac')}", "callback_data": "pc:in:mac"}],
            [{"text": f"🌐 {t('btn_pc_ip')}", "callback_data": "pc:in:ip"}, {"text": f"👤 {t('btn_pc_user')}", "callback_data": "pc:in:user"}],
            [{"text": f"🔑 {t('btn_pc_key')}", "callback_data": "pc:key"}, {"text": f"🧪 {t('btn_pc_test')}", "callback_data": "pc:test"}],
        ]
        if pc.ssh.has_key():
            rows.append([{"text": f"♻️ {t('btn_pc_keynew')}", "callback_data": "pc:keynew"}])
        if self._pc_sel() > 0:
            rows.append([{"text": f"🗑 {t('btn_pc_remove')}", "callback_data": "pc:rmask"}])
        rows.append([self._btn_back("pc:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _render_computer_picker(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        devices = read_arp_table()[:20]
        with self._lock:
            self._pc_arp_cache = getattr(self, "_pc_arp_cache", {})
            self._pc_arp_cache[chat_id] = devices
        rows = [[{"text": f"{d['ip']} · {d['mac']}", "callback_data": f"pc:pk:{i}"}] for i, d in enumerate(devices)]
        rows.append([self._btn_back("pc:set"), self._btn_refresh("pc:arp")])
        return (t("pc_pick_msg") if devices else t("pc_pick_empty")), {"inline_keyboard": rows}

    # ---- schedules ----
    def _pc_schedules(self) -> list[dict[str, Any]]:
        return clean_schedules(self._cfg_section("computers")["schedules"], len(self._pc_list()))

    def _render_pc_schedules(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        scheds = self._pc_schedules()
        lines = []
        rows: list[list[dict[str, str]]] = []
        for i, sc in enumerate(scheds):
            icon, key = SCHEDULE_ACTIONS[sc["action"]]
            state = "✅" if sc["enabled"] else "⏸"
            lines.append(f"{i + 1}. {state} {icon} <b>{escape_html(t(key))}</b> · {escape_html(self._pc_name(sc['pc']))} · "
                         f"<code>{sc['time']}</code> · {escape_html(t(SCHEDULE_DAYS[sc['days']]))}")
            rows.append([
                {"text": f"{'⏸' if sc['enabled'] else '▶️'} {i + 1}", "callback_data": f"pc:st:{i}"},
                {"text": f"🗑 {i + 1}", "callback_data": f"pc:sx:{i}"},
            ])
        text = t("pc_sched_msg", items="\n".join(lines) or t("pc_sched_none"), pc=escape_html(self._pc_name()))
        if banner:
            text = f"{banner}\n\n{text}"
        if len(scheds) < MAX_SCHEDULES and self._pc() is not None:
            rows.append([{"text": f"➕ {t('btn_pc_sched_add', pc=self._pc_name()[:20])}", "callback_data": "pc:sa"}])
        rows.append([self._btn_back("pc:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _save_schedules(self, scheds: list[dict[str, Any]]) -> None:
        self._settings.save({("computers", "schedules"): clean_schedules(scheds, len(self._pc_list()))})

    def run_power_schedules(self, stop_event: threading.Event) -> None:
        """Background loop (started by main.py): run due wake / shutdown / sleep schedules."""
        while not stop_event.is_set():
            try:
                if clock.time_trusted():   # a router clock that is not set yet would run the wrong schedules
                    self._power_schedule_tick(datetime.now())
            except Exception as exc:  # the loop must survive anything a single round throws
                self._logger.exception("Power schedule check failed: %s", exc)
            stop_event.wait(20)

    def _power_schedule_tick(self, now: datetime) -> list[dict[str, Any]]:
        """Start every schedule that is due now (each at most once a day). Returns the started ones."""
        started = []
        mem = getattr(self, "_pc_sched_runs", None)
        if mem is None:
            raw = self._state.get("power_schedule_runs", {}) if self._state is not None else {}
            mem = self._pc_sched_runs = dict(raw) if isinstance(raw, dict) else {}
        today = now.strftime("%Y-%m-%d")
        for sc in self._pc_schedules():
            if not sc["enabled"] or not schedule_matches_day(sc["days"], now.weekday()):
                continue
            hh, mm = (int(x) for x in sc["time"].split(":"))
            due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if not (due <= now < due + _SCHEDULE_WINDOW):
                continue
            key = f"{sc['pc']}|{sc['action']}|{sc['time']}|{sc['days']}"
            if mem.get(key) == today:
                continue
            mem[key] = today
            started.append(sc)
            self._pc_thread(self._run_scheduled_power, sc)
        if started and self._state is not None:
            self._state.set("power_schedule_runs", {k: v for k, v in mem.items() if v == today}, durable=True)
        return started

    def _run_scheduled_power(self, sc: dict[str, Any]) -> None:
        pc = self._pc(sc["pc"])
        if pc is None:
            return
        action = sc["action"]
        try:
            if action == "wake":
                if not pc.configured():
                    raise RuntimeError("not set up")
                pc.wake()
                ok, out = True, ""
            else:
                if not pc.is_online(max_age=0):
                    ok, out = True, "already off"
                else:
                    ok, out = pc.power(action)
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        self._audit.record("-", f"pc:schedule:{action}", "ok" if ok else "fail", f"{self._pc_name(sc['pc'])} {out}"[:80])
        icon, key = SCHEDULE_ACTIONS[action]
        for uid in self._auth.list_admins():
            with self._tr.using(self._tr.user_language(uid)):
                text = self._tr.t("pc_sched_done" if ok else "pc_sched_fail", action=f"{icon} {self._tr.t(key)}",
                                  name=escape_html(self._pc_name(sc["pc"])), error=escape_html(out[:150] or "—"))
                self._pc_notify(uid, text)

    # ---- saving ----
    def _save_computer(self, idx: int | None = None, **kwargs: Any) -> None:
        i = self._pc_sel() if idx is None else idx
        if i == 0:
            self._settings.save({("computer", k): v for k, v in kwargs.items()})
            return
        extra = [dict(m.cfg) for m in self._pc_list()[1:]]
        if not (1 <= i <= len(extra)):
            return
        for k, v in kwargs.items():
            if k in ComputerManager.FIELDS:
                extra[i - 1][k] = int(v) if k == "ssh_port" else v
        self._settings.save({("computers", "extra"): extra})

    # ---- background jobs ----
    def _pc_thread(self, fn: Any, *args: Any) -> None:
        """A separate thread for actions that wait for a long time (minutes), so the pool is not blocked."""
        def _safe() -> None:
            try:
                fn(*args)
            except Exception as exc:  # is parcacigi sessizce olmesin
                self._logger.exception("Computer task %s failed: %s", fn.__name__, exc)
        threading.Thread(target=self._lang_bound(_safe), name=f"qbot-{fn.__name__}", daemon=True).start()

    def _pc_notify(self, chat_id: int, text: str) -> None:
        try:
            self._send_msg(chat_id, text, reply_markup=nb.with_nav(self._tr, [COMPUTER_NAV]))
        except TelegramError:
            pass

    def _pc_wake_bg(self, chat_id: int, msg_id: int, user_id: int, idx: int | None = None) -> None:
        idx = self._pc_sel() if idx is None else idx
        pc = self._pc(idx)
        if pc is None:
            return
        name = escape_html(self._pc_name(idx))
        try:
            pc.wake()
        except (OSError, ValueError) as exc:
            self._update_msg(chat_id, msg_id, self._tr.t("pc_power_fail", error=escape_html(str(exc)[:150])))
            return
        self._audit.record(user_id, "pc:wake", "sent", pc.cfg["mac"])
        if self._pc_sel() == idx:
            text, markup = self._render_computer_panel(self._tr.t("pc_wol_sent", name=name))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._update_msg(chat_id, msg_id, self._tr.t("pc_wol_sent", name=name))
        if not pc.cfg["ip"]:
            return
        secs = pc.wait_for(True, timeout=150, interval=5, stop=self._shutdown_event)
        if secs is None:
            self._pc_notify(chat_id, self._tr.t("pc_wake_fail", name=name))
        else:
            self._pc_notify(chat_id, self._tr.t("pc_woke", name=name, secs=int(secs)))

    def _pc_power_bg(self, chat_id: int, msg_id: int, user_id: int, action: str, idx: int | None = None) -> None:
        idx = self._pc_sel() if idx is None else idx
        pc = self._pc(idx)
        if pc is None:
            return
        name = escape_html(self._pc_name(idx))
        label = self._tr.t(_POWER_LABELS[action])
        try:
            ok, out = pc.power(action)
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        self._audit.record(user_id, f"pc:{action}", "ok" if ok else "fail", out[:80])
        if not ok:
            text, markup = self._render_computer_panel(self._tr.t("pc_power_fail", error=escape_html(out[:200] or "—")))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        self._update_msg(chat_id, msg_id, self._tr.t("pc_power_sent", name=name, action=label))
        secs = pc.wait_for(False, timeout=120, interval=4, stop=self._shutdown_event)
        if action == "rb" and secs is not None:
            back = pc.wait_for(True, timeout=300, interval=6, stop=self._shutdown_event)
            secs = None if back is None else secs + back
        if secs is not None:
            self._pc_notify(chat_id, self._tr.t("pc_power_done", name=name, action=label, secs=int(secs)))

    def _pc_send_key_bg(self, chat_id: int, msg_id: int, regenerate: bool) -> None:
        pc = self._pc()
        t = self._tr.t
        if pc is None:
            return
        if not pc.ssh.backend():
            text, markup = self._render_computer_setup(t("pc_client_missing"))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        try:
            pub = pc.ssh.generate_key() if (regenerate or not pc.ssh.has_key()) else pc.ssh.public_key()
        except (RuntimeError, OSError) as exc:
            text, markup = self._render_computer_setup(t("pc_power_fail", error=escape_html(str(exc)[:200])))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            return
        script = windows_setup_script(pub, local_ip_towards(str(pc.cfg.get("ip") or "")))
        self._send_msg(chat_id, t("pc_key_msg", pubkey=escape_html(pub)))
        res = self._tg.send_document(chat_id=chat_id, filename="qbot_windows_setup.ps1",
                                     content=("\ufeff" + script).encode("utf-8"), caption=t("pc_script_caption"))
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, int(res["message_id"]))
        text, markup = self._render_computer_setup()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _pc_test_bg(self, chat_id: int, msg_id: int) -> None:
        pc = self._pc()
        if pc is None:
            return
        try:
            ok, out = pc.power("test")
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        banner = self._tr.t("pc_test_ok", out=escape_html(out[:80])) if ok else self._tr.t("pc_test_fail", error=escape_html(out[:200] or "—"))
        text, markup = self._render_computer_setup(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    # ---- callback ----
    def _handle_computer_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]) -> None:
        t = self._tr.t
        pc = self._pc()
        sub = parts[1]
        if pc is None:
            self._ack(cb_id)
            return
        idx = self._pc_sel()
        arg = parts[2] if len(parts) >= 3 else ""
        if sub in ("sch", "sa", "sb", "sc", "st", "sx"):
            self._handle_pc_schedule_callback(cb_id, chat_id, msg_id, user_id, parts)
            return
        if sub in ("sel", "new", "rmask", "del"):
            view = self._pc_manage(cb_id, sub, arg, user_id)
            if view is None:
                return
            text, markup = view
        elif sub == "m":
            text, markup = self._render_computer_panel()
        elif sub == "set":
            text, markup = self._render_computer_setup()
        elif sub == "arp":
            text, markup = self._render_computer_picker(chat_id)
        elif sub == "pk" and arg.isdigit():
            devices = getattr(self, "_pc_arp_cache", {}).get(chat_id, [])
            if int(arg) < len(devices):
                self._save_computer(idx, mac=devices[int(arg)]["mac"], ip=devices[int(arg)]["ip"])
                text, markup = self._render_computer_setup(t("settings_saved"))
            else:
                text, markup = self._render_computer_picker(chat_id)
        elif sub == "in" and f"pc_{arg}" in _PC_FIELDS:
            self._arm_input(chat_id, user_id, f"pc_{arg}", msg_id, {"pc": idx})
            markup = {"inline_keyboard": [[self._btn_cancel("pc:set")]]}
            self._update_msg(chat_id, msg_id, t(f"pc_prompt_{arg}"), reply_markup=markup)
            self._ack(cb_id)
            return
        elif sub in ("key", "keynew"):
            self._ack(cb_id, t("pc_key_preparing"))
            self._run_bg(self._pc_send_key_bg, chat_id, msg_id, sub == "keynew")
            return
        elif sub == "test":
            self._ack(cb_id, t("pc_testing"))
            text, markup = self._render_computer_setup(t("pc_testing"))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._run_bg(self._pc_test_bg, chat_id, msg_id)
            return
        elif sub == "wk":
            self._ack(cb_id, t("btn_pc_wake"))
            self._pc_thread(self._pc_wake_bg, chat_id, msg_id, user_id, idx)
            return
        elif sub == "ask" and arg in _POWER_LABELS:
            label = t(_POWER_LABELS[arg])
            text = t("pc_confirm", name=escape_html(self._pc_name()), action=label)
            markup = {"inline_keyboard": [
                [{"text": f"✅ {label}", "callback_data": f"pc:do:{arg}"}],
                [self._btn_cancel("pc:m")],
            ]}
        elif sub == "do" and arg in _POWER_LABELS:
            self._ack(cb_id, t(_POWER_LABELS[arg]))
            self._pc_thread(self._pc_power_bg, chat_id, msg_id, user_id, arg, idx)
            return
        else:
            self._ack(cb_id)
            return
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)

    def _pc_manage(self, cb_id: str, sub: str, arg: str, user_id: int) -> tuple[str, dict[str, Any]] | None:
        """Choose / add / remove a computer. None when the press was already answered (refused)."""
        t = self._tr.t
        pcs = self._pc_list()
        idx = self._pc_sel()
        if sub == "sel" and arg.isdigit() and int(arg) < len(pcs):
            self._pc_index = int(arg)
            return self._render_computer_panel()
        if sub == "new":
            if len(pcs) > MAX_EXTRA_PCS:
                self._ack(cb_id, t("pc_limit", max=MAX_EXTRA_PCS + 1), alert=True)
                return None
            extra = [dict(m.cfg) for m in pcs[1:]]
            extra.append({"name": f"{t('btn_computer')} {len(pcs) + 1}", "mac": "", "ip": "", "broadcast": "", "ssh_user": "", "ssh_port": 22})
            self._settings.save({("computers", "extra"): extra})
            self._pc_index = len(self._pc_list()) - 1
            return self._render_computer_setup(t("pc_added"))
        if sub == "rmask" and idx > 0:
            text = t("pc_remove_confirm", name=escape_html(self._pc_name(idx)))
            return text, {"inline_keyboard": [[{"text": f"🗑 {t('btn_pc_remove')}", "callback_data": f"pc:del:{idx}"}], [self._btn_cancel("pc:set")]]}
        if sub == "del" and arg.isdigit() and 0 < int(arg) < len(pcs):
            gone = int(arg)
            name = self._pc_name(gone)
            extra = [dict(m.cfg) for m in pcs[1:]]
            extra.pop(gone - 1)
            scheds = []
            for sc in self._pc_schedules():  # drop its schedules, renumber the later computers
                if sc["pc"] != gone:
                    scheds.append(dict(sc, pc=sc["pc"] - 1 if sc["pc"] > gone else sc["pc"]))
            self._settings.save({("computers", "extra"): extra, ("computers", "schedules"): scheds})
            self._pc_index = 0
            self._audit.record(user_id, "pc:remove", "ok", name[:60])
            return self._render_computer_panel(t("pc_removed", name=escape_html(name)))
        return self._render_computer_panel()

    def _handle_pc_schedule_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]) -> None:
        t = self._tr.t
        sub = parts[1]
        arg = parts[2] if len(parts) >= 3 else ""
        scheds = self._pc_schedules()
        banner = ""
        if sub == "sa":  # 1/3: what
            rows = [[{"text": f"{icon} {t(key)}", "callback_data": f"pc:sb:{act}"}] for act, (icon, key) in SCHEDULE_ACTIONS.items()]
            rows.append([self._btn_cancel("pc:sch")])
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_action", pc=escape_html(self._pc_name())), reply_markup={"inline_keyboard": rows})
            self._ack(cb_id)
            return
        if sub == "sb" and arg in SCHEDULE_ACTIONS:  # 2/3: which days
            rows = [[{"text": f"📅 {t(key)}", "callback_data": f"pc:sc:{arg}:{days}"}] for days, key in SCHEDULE_DAYS.items()]
            rows.append([self._btn_cancel("pc:sch")])
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_days"), reply_markup={"inline_keyboard": rows})
            self._ack(cb_id)
            return
        if sub == "sc" and arg in SCHEDULE_ACTIONS and len(parts) >= 4 and parts[3] in SCHEDULE_DAYS:  # 3/3: time
            self._arm_input(chat_id, user_id, "pc_sched", msg_id, {"pc": self._pc_sel(), "action": arg, "days": parts[3]})
            self._update_msg(chat_id, msg_id, t("pc_sched_prompt_time"), reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
            self._ack(cb_id)
            return
        if sub in ("st", "sx") and arg.isdigit() and int(arg) < len(scheds):
            if sub == "st":
                scheds[int(arg)]["enabled"] = not scheds[int(arg)]["enabled"]
            else:
                scheds.pop(int(arg))
            self._save_schedules(scheds)
            banner = t("settings_saved")
        text, markup = self._render_pc_schedules(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)

    def _consume_computer_input(self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any] | None = None) -> bool:
        meta = meta or {}
        if field == "pc_sched":
            return self._consume_schedule_time(chat_id, user_id, panel_msg_id, val, meta)
        idx = int(meta.get("pc", self._pc_sel()))
        banner = ""
        if val.lower() not in ("/cancel", "/iptal"):
            key = _PC_FIELDS[field]
            try:
                if key == "mac":
                    clean = normalize_mac(val)
                elif key == "ip":
                    clean = validate_ip(val)
                elif key == "ssh_user":
                    clean = validate_user(val.split("\\")[-1])
                else:
                    clean = val.strip()[:40]
                self._save_computer(idx, **{key: clean})
                banner = self._tr.t("settings_saved")
            except ValueError as exc:
                self._arm_input(chat_id, user_id, field, panel_msg_id, {"pc": idx})
                markup = {"inline_keyboard": [[self._btn_cancel("pc:set")]]}
                prompt = self._tr.t(f"pc_prompt_{field[3:]}")
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pc_invalid', error=escape_html(str(exc)))}\n\n{prompt}", reply_markup=markup)
                return True
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_computer_setup(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _consume_schedule_time(self, chat_id: int, user_id: int, panel_msg_id: int, val: str, meta: dict[str, Any]) -> bool:
        banner = ""
        if val.lower() not in ("/cancel", "/iptal"):
            parts = val.strip().split(":")
            if len(parts) != 2 or not all(x.isdigit() for x in parts) or int(parts[0]) > 23 or int(parts[1]) > 59:
                self._arm_input(chat_id, user_id, "pc_sched", panel_msg_id, meta)
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('err_hhmm', example='07:30')}\n\n{self._tr.t('pc_sched_prompt_time')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
                return True
            scheds = self._pc_schedules()
            scheds.append({"pc": int(meta.get("pc", 0)), "action": str(meta.get("action")), "days": str(meta.get("days")),
                           "time": f"{int(parts[0]):02d}:{int(parts[1]):02d}", "enabled": True})
            try:
                self._save_schedules(scheds)
                banner = self._tr.t("settings_saved")
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_pc_schedules(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True
