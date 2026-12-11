"""Bilgisayarim paneli: Wake-on-LAN, kapat / uyku / yeniden baslat (v2.17.0)."""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

from core import notify_buttons as nb
from core.computer import (
    normalize_mac,
    read_arp_table,
    validate_ip,
    validate_user,
    windows_setup_script,
)
from core.config import ConfigError, update_config_values
from handlers.router_parts.base import RouterContext
from telegram.client import TelegramError, escape_html

_PC_FIELDS = {"pc_name": "name", "pc_mac": "mac", "pc_ip": "ip", "pc_user": "ssh_user"}
_POWER_LABELS = {"off": "btn_pc_off", "sl": "btn_pc_sleep", "rb": "btn_pc_reboot"}
COMPUTER_NAV = ("💻", "btn_computer", "pc:m")


class ComputerMixin(RouterContext):
    """Bilgisayarim: uzaktan acma ve guc islemleri."""

    def _pc(self):
        return getattr(self, "_computer", None)

    def _pc_name(self) -> str:
        pc = self._pc()
        return (pc.cfg.get("name") if pc else "") or self._tr.t("btn_computer")

    # ---- durum paneli satiri ----
    def _dash_computer_line(self) -> Optional[str]:
        pc = self._pc()
        if pc is None:
            return None
        if not pc.configured():
            return self._tr.t("pc_dash_unconf")
        online = pc.is_online()
        if online:
            return self._tr.t("pc_dash_on", name=escape_html(self._pc_name()), ip=escape_html(pc.cfg["ip"]))
        return self._tr.t("pc_dash_off", name=escape_html(self._pc_name()))

    # ---- paneller ----
    def _render_computer_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        pc = self._pc()
        home = [{"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"}]
        if pc is None or not pc.configured():
            text = t("pc_not_configured")
            if banner:
                text = f"{banner}\n\n{text}"
            return text, {"inline_keyboard": [[{"text": f"⚙️ {t('btn_pc_setup')}", "callback_data": "pc:set"}], home]}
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
        rows: List[List[Dict[str, str]]] = []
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
            {"text": f"🔄 {t('btn_refresh')}", "callback_data": "pc:m"},
        ])
        rows.append(home)
        return text, {"inline_keyboard": rows}

    def _render_computer_setup(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        pc = self._pc()
        be = pc.ssh.backend() if pc else ""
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
        rows.append([{"text": f"⬅️ {t('btn_back')}", "callback_data": "pc:m"}, {"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    def _render_computer_picker(self, chat_id: int) -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        devices = read_arp_table()[:20]
        with self._lock:
            self._pc_arp_cache = getattr(self, "_pc_arp_cache", {})
            self._pc_arp_cache[chat_id] = devices
        rows = [[{"text": f"{d['ip']} · {d['mac']}", "callback_data": f"pc:pk:{i}"}] for i, d in enumerate(devices)]
        rows.append([{"text": f"⬅️ {t('btn_back')}", "callback_data": "pc:set"}, {"text": f"🔄 {t('btn_refresh')}", "callback_data": "pc:arp"}])
        return (t("pc_pick_msg") if devices else t("pc_pick_empty")), {"inline_keyboard": rows}

    # ---- kayit ----
    def _save_computer(self, **kwargs: Any) -> None:
        pc = self._pc()
        cfg = pc.update(**kwargs)
        if self._config_path is not None:
            update_config_values(self._config_path, {("computer", k): cfg[k] for k in kwargs})
        sec = self._cfg.setdefault("computer", {})
        for k in kwargs:
            sec[k] = cfg[k]

    # ---- arka plan islemleri ----
    def _pc_thread(self, fn: Any, *args: Any) -> None:
        """Uzun sureli bekleme (dakikalarca) yapan islemler havuzu tikamasin diye ayri is parcacigi."""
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

    def _pc_wake_bg(self, chat_id: int, msg_id: int, user_id: int) -> None:
        pc = self._pc()
        name = escape_html(self._pc_name())
        try:
            pc.wake()
        except (OSError, ValueError) as exc:
            self._update_msg(chat_id, msg_id, self._tr.t("pc_power_fail", error=escape_html(str(exc)[:150])))
            return
        self._audit.record(user_id, "pc:wake", "sent", pc.cfg["mac"])
        text, markup = self._render_computer_panel(self._tr.t("pc_wol_sent", name=name))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        if not pc.cfg["ip"]:
            return
        secs = pc.wait_for(True, timeout=150, interval=5, stop=self._shutdown_event)
        if secs is None:
            self._pc_notify(chat_id, self._tr.t("pc_wake_fail", name=name))
        else:
            self._pc_notify(chat_id, self._tr.t("pc_woke", name=name, secs=int(secs)))

    def _pc_power_bg(self, chat_id: int, msg_id: int, user_id: int, action: str) -> None:
        pc = self._pc()
        name = escape_html(self._pc_name())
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
        script = windows_setup_script(pub)
        self._send_msg(chat_id, t("pc_key_msg", pubkey=escape_html(pub)))
        res = self._tg.send_document(chat_id=chat_id, filename="qbot_windows_kurulum.ps1",
                                     content=("﻿" + script).encode("utf-8"), caption=t("pc_script_caption"))
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, int(res["message_id"]))
        text, markup = self._render_computer_setup()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _pc_test_bg(self, chat_id: int, msg_id: int) -> None:
        pc = self._pc()
        try:
            ok, out = pc.power("test")
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        banner = self._tr.t("pc_test_ok", out=escape_html(out[:80])) if ok else self._tr.t("pc_test_fail", error=escape_html(out[:200] or "—"))
        text, markup = self._render_computer_setup(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    # ---- callback ----
    def _handle_computer_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]) -> None:
        t = self._tr.t
        pc = self._pc()
        sub = parts[1]
        if pc is None:
            self._tg.answer_callback_query(cb_id)
            return
        if sub == "m":
            text, markup = self._render_computer_panel()
        elif sub == "set":
            text, markup = self._render_computer_setup()
        elif sub == "arp":
            text, markup = self._render_computer_picker(chat_id)
        elif sub == "pk" and len(parts) >= 3 and parts[2].isdigit():
            devices = getattr(self, "_pc_arp_cache", {}).get(chat_id, [])
            idx = int(parts[2])
            if 0 <= idx < len(devices):
                self._save_computer(mac=devices[idx]["mac"], ip=devices[idx]["ip"])
                text, markup = self._render_computer_setup(t("settings_saved"))
            else:
                text, markup = self._render_computer_picker(chat_id)
        elif sub == "in" and len(parts) >= 3 and f"pc_{parts[2]}" in _PC_FIELDS:
            field = f"pc_{parts[2]}"
            self._arm_input(chat_id, user_id, field, msg_id, {})
            markup = {"inline_keyboard": [[{"text": f"❌ {t('btn_cancel')}", "callback_data": "pc:set"}]]}
            self._update_msg(chat_id, msg_id, t(f"pc_prompt_{parts[2]}"), reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        elif sub in ("key", "keynew"):
            self._tg.answer_callback_query(cb_id, text=t("pc_key_preparing"))
            self._run_bg(self._pc_send_key_bg, chat_id, msg_id, sub == "keynew")
            return
        elif sub == "test":
            self._tg.answer_callback_query(cb_id, text=t("pc_testing"))
            text, markup = self._render_computer_setup(t("pc_testing"))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._run_bg(self._pc_test_bg, chat_id, msg_id)
            return
        elif sub == "wk":
            self._tg.answer_callback_query(cb_id, text=t("btn_pc_wake"))
            self._pc_thread(self._pc_wake_bg, chat_id, msg_id, user_id)
            return
        elif sub == "ask" and len(parts) >= 3 and parts[2] in _POWER_LABELS:
            label = t(_POWER_LABELS[parts[2]])
            text = t("pc_confirm", name=escape_html(self._pc_name()), action=label)
            markup = {"inline_keyboard": [
                [{"text": f"✅ {label}", "callback_data": f"pc:do:{parts[2]}"}],
                [{"text": f"❌ {t('btn_cancel')}", "callback_data": "pc:m"}],
            ]}
        elif sub == "do" and len(parts) >= 3 and parts[2] in _POWER_LABELS:
            self._tg.answer_callback_query(cb_id, text=t(_POWER_LABELS[parts[2]]))
            self._pc_thread(self._pc_power_bg, chat_id, msg_id, user_id, parts[2])
            return
        else:
            self._tg.answer_callback_query(cb_id)
            return
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id)

    def _consume_computer_input(self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str) -> bool:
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
                self._save_computer(**{key: clean})
                banner = self._tr.t("settings_saved")
            except ValueError as exc:
                self._arm_input(chat_id, user_id, field, panel_msg_id, {})
                markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "pc:set"}]]}
                prompt = self._tr.t(f"pc_prompt_{field[3:]}")
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pc_invalid', error=escape_html(str(exc)))}\n\n{prompt}", reply_markup=markup)
                return True
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_computer_setup(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True
