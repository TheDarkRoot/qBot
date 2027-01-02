"""My Computer panel: Wake-on-LAN, shutdown / sleep / restart (v2.17.0), several computers and
scheduled wake / shutdown / sleep (v2.28.0).

The first computer lives in the `computer` config section (as before); up to five more are kept in
`computers.extra`, and the schedules in `computers.schedules`. All computers share the router's SSH key.
"""

from __future__ import annotations

import threading
import time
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
from core.pausing import HOLD
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import _BASE_DIR
from telegram.client import TelegramError, escape_html

_PC_FIELDS = {"pc_name": "name", "pc_mac": "mac", "pc_ip": "ip", "pc_user": "ssh_user"}
_POWER_LABELS = {"off": "btn_pc_off", "sl": "btn_pc_sleep", "rb": "btn_pc_reboot"}
COMPUTER_NAV = ("💻", "btn_computer", "pc:m")
MAX_EXTRA_PCS = 5
MAX_SCHEDULES = 10
SCHEDULE_ACTIONS = {"wake": ("⚡", "btn_pc_wake"), "off": ("⏻", "btn_pc_off"), "sl": ("😴", "btn_pc_sleep")}
# Recurrence kinds (v2.38): the three legacy presets plus one-time, weekly (chosen weekdays) and monthly.
SCHEDULE_RECUR = {"once": "pc_recur_once", "daily": "pc_days_daily", "weekdays": "pc_days_weekdays",
                  "weekend": "pc_days_weekend", "weekly": "pc_recur_weekly", "monthly": "pc_recur_monthly"}
_SCHEDULE_WINDOW = timedelta(minutes=3)  # a schedule still runs when the check comes a little late


def clean_schedules(raw: Any, pc_count: int) -> list[dict[str, Any]]:
    """Validated schedule list (unknown computers, actions, recurrences or times are dropped). Understands
    the legacy daily/weekdays/weekend `days` field and the richer v2.38 model (once/weekly/monthly + repeat)."""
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
        action = str(item.get("action", ""))
        recur = str(item.get("recur") or item.get("days") or "daily")  # legacy `days` -> `recur`
        if action not in SCHEDULE_ACTIONS or recur not in SCHEDULE_RECUR:
            continue
        sc: dict[str, Any] = {"pc": pc, "action": action, "time": f"{hh:02d}:{mm:02d}", "recur": recur,
                              "enabled": bool(item.get("enabled", True))}
        if recur == "once":
            date = str(item.get("date", ""))
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                continue
            sc["date"] = date
        elif recur == "weekly":
            dow = [int(d) for d in item.get("dow", []) if isinstance(d, int) and 0 <= d <= 6]
            if not dow:
                continue
            sc["dow"] = sorted(set(dow))
        elif recur == "monthly":
            try:
                dom = int(item.get("dom", 0))
            except (TypeError, ValueError):
                continue
            if not (1 <= dom <= 28):
                continue
            sc["dom"] = dom
        try:
            repeat = int(item.get("repeat", 0))
        except (TypeError, ValueError):
            repeat = 0
        sc["repeat"] = max(0, repeat)   # 0 = indefinite (ignored for one-time)
        out.append(sc)
        if len(out) >= MAX_SCHEDULES:
            break
    return out


def schedule_matches_day(recur: str, weekday: int, sc: dict[str, Any] | None = None, now: datetime | None = None) -> bool:
    """Whether a schedule's recurrence matches the given day."""
    if recur == "daily":
        return True
    if recur == "weekdays":
        return weekday < 5
    if recur == "weekend":
        return weekday >= 5
    if recur == "weekly":
        return bool(sc and weekday in sc.get("dow", []))
    if recur == "monthly":
        return bool(sc and now and now.day == sc.get("dom"))
    if recur == "once":
        return bool(sc and now and now.strftime("%Y-%m-%d") == sc.get("date"))
    return False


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
            {"text": f"🗓 {t('btn_pc_schedules')}", "callback_data": "pc:sch"},
        ])
        notify_on = self._pc_notify_on()
        rows.append([{"text": f"{'🔔' if notify_on else '🔕'} {t('btn_pc_notify')}: "
                              f"{t('on_label') if notify_on else t('off_label')}", "callback_data": "pc:nt"}])
        bottom: list[dict[str, str]] = []
        if len(self._pc_list()) <= MAX_EXTRA_PCS:
            bottom.append({"text": "➕", "callback_data": "pc:new"})   # icon-only "add computer"
        bottom.append(self._btn_refresh("pc:m"))
        bottom.append(self._btn_home())
        rows.append(bottom)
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

    def _recur_label(self, sc: dict[str, Any]) -> str:
        """Human-readable recurrence, e.g. 'One-time · 25.12.2026', 'Weekly · Mon,Wed' or 'Every day · ×5'."""
        t = self._tr.t
        recur = sc.get("recur", "daily")
        base = t(SCHEDULE_RECUR.get(recur, "pc_days_daily"))
        if recur == "once":
            try:
                base += " · " + datetime.strptime(sc.get("date", ""), "%Y-%m-%d").strftime("%d.%m.%Y")
            except ValueError:
                pass
        elif recur == "weekly":
            short = [t("pc_dow_mon"), t("pc_dow_tue"), t("pc_dow_wed"), t("pc_dow_thu"),
                     t("pc_dow_fri"), t("pc_dow_sat"), t("pc_dow_sun")]
            base += " · " + ",".join(short[d] for d in sc.get("dow", []) if 0 <= d <= 6)
        elif recur == "monthly":
            base += " · " + t("pc_recur_dom", d=sc.get("dom", 1))
        rep = sc.get("repeat", 0)
        if recur != "once" and rep > 0:
            base += f" · ×{rep}"
        return base

    def _render_pc_schedules(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        scheds = self._pc_schedules()
        lines = []
        rows: list[list[dict[str, str]]] = []
        for i, sc in enumerate(scheds):
            icon, key = SCHEDULE_ACTIONS[sc["action"]]
            state = "✅" if sc["enabled"] else "⏸"
            lines.append(f"{i + 1}. {state} {icon} <b>{escape_html(t(key))}</b> · {escape_html(self._pc_name(sc['pc']))} · "
                         f"<code>{sc['time']}</code> · {escape_html(self._recur_label(sc))}")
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
        """Background loop (started by main.py): run due wake / shutdown / sleep schedules, and watch each
        computer's on/off state so the owner is told whenever a PC turns on or off — even when the change
        did not come from qBot (v2.36)."""
        while not stop_event.is_set():
            try:
                if clock.time_trusted() and not HOLD.on:   # a router clock that is not set yet would run the wrong schedules
                    self._power_schedule_tick(datetime.now())
            except Exception as exc:  # the loop must survive anything a single round throws
                self._logger.exception("Power schedule check failed: %s", exc)
            try:
                self._pc_state_tick(time.monotonic())
            except Exception as exc:
                self._logger.exception("Computer state check failed: %s", exc)
            try:
                if clock.time_trusted() and not HOLD.on:
                    now = datetime.now()
                    self._smart_auto_tick(now)       # v2.41.6 (E4): scheduled S.M.A.R.T. tests
                    self._speedtest_auto_tick(now)   # v2.42.0 (B8): scheduled internet speed tests
            except Exception as exc:
                self._logger.exception("Auto-test check failed: %s", exc)
            stop_event.wait(20)

    def _pc_notify_on(self) -> bool:
        return self._state.get_bool("pc_notify", True) if self._state is not None else True

    def _pc_state_tick(self, now_mono: float) -> None:
        """Every ~60s, notice when any configured computer switches on/off and tell the admins (when the
        on/off notifications are enabled). The first observation only sets the baseline, so enabling the
        toggle never fires a backlog."""
        if now_mono - getattr(self, "_pc_state_last", 0.0) < 55.0:
            return
        self._pc_state_last = now_mono
        states: dict[str, bool] = getattr(self, "_pc_online_last", {})
        baseline = not hasattr(self, "_pc_online_last")
        notify = self._pc_notify_on()
        admins = self._auth.list_admins()
        for i, item in enumerate(self._pc_list()):
            if not item.configured():
                continue
            name = self._pc_name(i)
            cur = item.is_online(max_age=50)
            if cur is None:
                continue
            prev = states.get(name)
            states[name] = cur
            if baseline or prev is None or prev == cur or not notify:
                continue
            key = "pc_auto_on" if cur else "pc_auto_off"
            for uid in admins:
                with self._tr.using(self._tr.user_language(uid)):
                    self._pc_notify(uid, self._tr.t(key, name=escape_html(name)))
        self._pc_online_last = states

    def _power_schedule_tick(self, now: datetime) -> list[dict[str, Any]]:
        """Start every schedule that is due now (each at most once a day). Returns the started ones."""
        started = []
        mem = getattr(self, "_pc_sched_runs", None)
        if mem is None:
            raw = self._state.get("power_schedule_runs", {}) if self._state is not None else {}
            mem = self._pc_sched_runs = dict(raw) if isinstance(raw, dict) else {}
        today = now.strftime("%Y-%m-%d")
        scheds = self._pc_schedules()
        changed = False
        for sc in scheds:
            if not sc["enabled"] or not schedule_matches_day(sc["recur"], now.weekday(), sc, now):
                continue
            hh, mm = (int(x) for x in sc["time"].split(":"))
            due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if not (due <= now < due + _SCHEDULE_WINDOW):
                continue
            key = f"{sc['pc']}|{sc['action']}|{sc['time']}|{sc['recur']}"
            if mem.get(key) == today:
                continue
            mem[key] = today
            started.append(sc)
            self._pc_thread(self._run_scheduled_power, sc)
            # One-time schedules are spent after a single run; limited-repeat ones count down and expire at 0.
            if sc["recur"] == "once":
                sc["enabled"] = False
                changed = True
            elif sc.get("repeat", 0) > 0:
                sc["repeat"] -= 1
                if sc["repeat"] == 0:
                    sc["enabled"] = False
                changed = True
        if started and self._state is not None:
            self._state.set("power_schedule_runs", {k: v for k, v in mem.items() if v == today}, durable=True)
        if changed:
            self._save_schedules(scheds)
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
        if sub in ("sch", "sa", "sb", "sr", "sw", "sd", "st", "sx"):
            self._handle_pc_schedule_callback(cb_id, chat_id, msg_id, user_id, parts)
            return
        if sub in ("sel", "new", "rmask", "del"):
            view = self._pc_manage(cb_id, sub, arg, user_id)
            if view is None:
                return
            text, markup = view
        elif sub == "m":
            text, markup = self._render_computer_panel()
        elif sub == "nt":   # toggle the on/off notifications for computers
            if self._state is not None:
                self._state.set("pc_notify", not self._pc_notify_on(), durable=True)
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

    def _remove_computer(self, gone: int, user_id: int) -> str:
        """Forget an extra computer and its schedules, renumbering the later ones. Returns its name."""
        name = self._pc_name(gone)
        extra = [dict(m.cfg) for m in self._pc_list()[1:]]
        extra.pop(gone - 1)
        scheds = [dict(sc, pc=sc["pc"] - 1 if sc["pc"] > gone else sc["pc"]) for sc in self._pc_schedules() if sc["pc"] != gone]
        self._settings.save({("computers", "extra"): extra, ("computers", "schedules"): scheds})
        self._pc_index = 0
        self._audit.record(user_id, "pc:remove", "ok", name[:60])
        return name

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
            name = self._remove_computer(int(arg), user_id)
            return self._render_computer_panel(t("pc_removed", name=escape_html(name)))
        return self._render_computer_panel()

    def _weekly_kbd(self, action: str, mask: int) -> dict[str, Any]:
        """Day-of-week toggle keyboard for a weekly schedule (two rows of days + Continue when any is set)."""
        t = self._tr.t
        names = [t("pc_dow_mon"), t("pc_dow_tue"), t("pc_dow_wed"), t("pc_dow_thu"),
                 t("pc_dow_fri"), t("pc_dow_sat"), t("pc_dow_sun")]
        btns = [{"text": f"{'✅' if mask & (1 << d) else '▫️'} {names[d]}", "callback_data": f"pc:sw:{action}:{mask}:{d}"}
                for d in range(7)]
        rows = [btns[:4], btns[4:]]
        if mask:
            rows.append([{"text": f"▶️ {t('btn_continue')}", "callback_data": f"pc:sd:{action}:{mask}"}])
        rows.append([self._btn_cancel("pc:sch")])
        return {"inline_keyboard": rows}

    def _sched_recur_step(self, chat_id: int, msg_id: int, user_id: int, action: str, recur: str) -> None:
        """After the recurrence is chosen, ask for whatever that kind still needs (weekday set, date,
        day-of-month) or go straight to the time prompt for the simple presets."""
        t = self._tr.t
        if recur == "weekly":
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_dows"), reply_markup=self._weekly_kbd(action, 0))
            return
        meta = {"pc": self._pc_sel(), "action": action, "recur": recur}
        if recur == "once":
            self._arm_input(chat_id, user_id, "pc_sched_date", msg_id, meta)
            prompt = t("pc_sched_prompt_date")
        elif recur == "monthly":
            self._arm_input(chat_id, user_id, "pc_sched_dom", msg_id, meta)
            prompt = t("pc_sched_prompt_dom")
        else:
            self._arm_input(chat_id, user_id, "pc_sched", msg_id, meta)
            prompt = t("pc_sched_prompt_time")
        self._update_msg(chat_id, msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})

    def _handle_pc_schedule_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]) -> None:
        t = self._tr.t
        sub = parts[1]
        arg = parts[2] if len(parts) >= 3 else ""
        scheds = self._pc_schedules()
        banner = ""
        if sub == "sa":  # step 1: what
            rows = [[{"text": f"{icon} {t(key)}", "callback_data": f"pc:sb:{act}"}] for act, (icon, key) in SCHEDULE_ACTIONS.items()]
            rows.append([self._btn_cancel("pc:sch")])
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_action", pc=escape_html(self._pc_name())), reply_markup={"inline_keyboard": rows})
            self._ack(cb_id)
            return
        if sub == "sb" and arg in SCHEDULE_ACTIONS:  # step 2: how often
            rows = [[{"text": f"📅 {t(key)}", "callback_data": f"pc:sr:{arg}:{recur}"}] for recur, key in SCHEDULE_RECUR.items()]
            rows.append([self._btn_cancel("pc:sch")])
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_recur"), reply_markup={"inline_keyboard": rows})
            self._ack(cb_id)
            return
        if sub == "sr" and arg in SCHEDULE_ACTIONS and len(parts) >= 4 and parts[3] in SCHEDULE_RECUR:  # step 3: details
            self._sched_recur_step(chat_id, msg_id, user_id, arg, parts[3])
            self._ack(cb_id)
            return
        if sub == "sw" and arg in SCHEDULE_ACTIONS and len(parts) >= 4:  # weekly: toggle one weekday
            mask = int(parts[3]) if parts[3].isdigit() else 0
            if len(parts) >= 5 and parts[4].isdigit() and 0 <= int(parts[4]) <= 6:
                mask ^= 1 << int(parts[4])
            self._update_msg(chat_id, msg_id, t("pc_sched_pick_dows"), reply_markup=self._weekly_kbd(arg, mask))
            self._ack(cb_id)
            return
        if sub == "sd" and arg in SCHEDULE_ACTIONS and len(parts) >= 4 and parts[3].isdigit():  # weekly done -> time
            mask = int(parts[3])
            dow = [d for d in range(7) if mask & (1 << d)]
            self._arm_input(chat_id, user_id, "pc_sched", msg_id,
                            {"pc": self._pc_sel(), "action": arg, "recur": "weekly", "dow": dow})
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
        if field == "pc_sched_date":
            return self._consume_schedule_date(chat_id, user_id, panel_msg_id, val, meta)
        if field == "pc_sched_dom":
            return self._consume_schedule_dom(chat_id, user_id, panel_msg_id, val, meta)
        if field == "pc_sched_rep":
            return self._consume_schedule_rep(chat_id, user_id, panel_msg_id, val, meta)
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

    def _consume_schedule_date(self, chat_id: int, user_id: int, panel_msg_id: int, val: str, meta: dict[str, Any]) -> bool:
        """One-time schedule: read a GG.AA.YYYY (or YYYY-MM-DD) date, then move on to the time prompt."""
        t = self._tr.t
        if val.lower() in ("/cancel", "/iptal"):
            return self._schedule_cancelled(chat_id, panel_msg_id)
        raw = val.strip().replace("/", ".").replace("-", ".")
        parsed = None
        for fmt in ("%d.%m.%Y", "%Y.%m.%d"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        if parsed is None or parsed.date() < datetime.now().date():
            self._arm_input(chat_id, user_id, "pc_sched_date", panel_msg_id, meta)
            self._update_msg(chat_id, panel_msg_id, f"{t('pc_sched_date_invalid')}\n\n{t('pc_sched_prompt_date')}",
                             reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
            return True
        meta = dict(meta, date=parsed.strftime("%Y-%m-%d"))
        self._arm_input(chat_id, user_id, "pc_sched", panel_msg_id, meta)
        self._update_msg(chat_id, panel_msg_id, t("pc_sched_prompt_time"),
                         reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
        return True

    def _consume_schedule_dom(self, chat_id: int, user_id: int, panel_msg_id: int, val: str, meta: dict[str, Any]) -> bool:
        """Monthly schedule: read a day-of-month 1-28, then move on to the time prompt."""
        t = self._tr.t
        if val.lower() in ("/cancel", "/iptal"):
            return self._schedule_cancelled(chat_id, panel_msg_id)
        raw = val.strip()
        if not raw.isdigit() or not (1 <= int(raw) <= 28):
            self._arm_input(chat_id, user_id, "pc_sched_dom", panel_msg_id, meta)
            self._update_msg(chat_id, panel_msg_id, f"{t('pc_sched_dom_invalid')}\n\n{t('pc_sched_prompt_dom')}",
                             reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
            return True
        meta = dict(meta, dom=int(raw))
        self._arm_input(chat_id, user_id, "pc_sched", panel_msg_id, meta)
        self._update_msg(chat_id, panel_msg_id, t("pc_sched_prompt_time"),
                         reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
        return True

    def _consume_schedule_time(self, chat_id: int, user_id: int, panel_msg_id: int, val: str, meta: dict[str, Any]) -> bool:
        t = self._tr.t
        if val.lower() in ("/cancel", "/iptal"):
            return self._schedule_cancelled(chat_id, panel_msg_id)
        parts = val.strip().split(":")
        if len(parts) != 2 or not all(x.isdigit() for x in parts) or int(parts[0]) > 23 or int(parts[1]) > 59:
            self._arm_input(chat_id, user_id, "pc_sched", panel_msg_id, meta)
            self._update_msg(chat_id, panel_msg_id, f"{t('err_hhmm', example='07:30')}\n\n{t('pc_sched_prompt_time')}",
                             reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
            return True
        meta = dict(meta, time=f"{int(parts[0]):02d}:{int(parts[1]):02d}")
        if str(meta.get("recur")) == "once":
            return self._finalize_schedule(chat_id, panel_msg_id, meta)
        # Recurring: ask how many times it should run (0 = run indefinitely).
        self._arm_input(chat_id, user_id, "pc_sched_rep", panel_msg_id, meta)
        self._update_msg(chat_id, panel_msg_id, t("pc_sched_prompt_repeat"),
                         reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
        return True

    def _consume_schedule_rep(self, chat_id: int, user_id: int, panel_msg_id: int, val: str, meta: dict[str, Any]) -> bool:
        """Repeat count for a recurring schedule: 0 (or ∞/-) means run with no limit."""
        t = self._tr.t
        if val.lower() in ("/cancel", "/iptal"):
            return self._schedule_cancelled(chat_id, panel_msg_id)
        raw = val.strip()
        repeat = 0
        if raw not in ("", "-", "0", "∞"):
            if not raw.isdigit() or int(raw) > 999:
                self._arm_input(chat_id, user_id, "pc_sched_rep", panel_msg_id, meta)
                self._update_msg(chat_id, panel_msg_id, f"{t('pc_sched_repeat_invalid')}\n\n{t('pc_sched_prompt_repeat')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("pc:sch")]]})
                return True
            repeat = int(raw)
        return self._finalize_schedule(chat_id, panel_msg_id, dict(meta, repeat=repeat))

    def _schedule_cancelled(self, chat_id: int, panel_msg_id: int) -> bool:
        text, markup = self._render_pc_schedules()
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _finalize_schedule(self, chat_id: int, panel_msg_id: int, meta: dict[str, Any]) -> bool:
        """Build the schedule dict from the collected meta, validate it and save."""
        recur = str(meta.get("recur", "daily"))
        sc: dict[str, Any] = {"pc": int(meta.get("pc", 0)), "action": str(meta.get("action")),
                              "recur": recur, "time": str(meta.get("time")), "enabled": True,
                              "repeat": int(meta.get("repeat", 0))}
        if recur == "once":
            sc["date"] = str(meta.get("date"))
        elif recur == "weekly":
            sc["dow"] = list(meta.get("dow", []))
        elif recur == "monthly":
            sc["dom"] = int(meta.get("dom", 1))
        scheds = self._pc_schedules()
        scheds.append(sc)
        try:
            self._save_schedules(scheds)
            banner = self._tr.t("settings_saved")
        except ConfigError as exc:
            banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_pc_schedules(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True
