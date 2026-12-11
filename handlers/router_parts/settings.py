"""Ayarlar: /settings kategorileri, metin girdileri ve dil secimi."""

from __future__ import annotations

import socket
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from api.qbittorrent import QBittorrentAuthError, QBittorrentError
from core.config import ConfigError, update_config_values
from core.i18n import get_language_label, is_supported_language
from core.security import list_init_services, safe_command_argv
from handlers.router_parts.base import RouterContext
from monitor.network_info import detect_default_route_interface, list_interfaces
from telegram.client import TelegramError, escape_html

_INPUT_TTL_SEC = 180



_SETUP_PROTECTIONS = ("watchdog", "auto_recover", "disk_guard", "oom_guardian", "update_notify")


class SettingsMixin(RouterContext):
    """Ayarlar: /settings kategorileri, metin girdileri ve dil secimi."""


    # =========================================================================
    # TAM KAPSAMLI BOT ICI AYARLAR (/settings)
    # =========================================================================

    def _remember_profile(self, user: Any) -> None:
        """Ayarlar sayfasindaki kullanici bilgisi icin son gorulen Telegram profilini tut."""
        if isinstance(user, dict) and isinstance(user.get("id"), int):
            profiles = self.__dict__.setdefault("_profiles", {})
            profiles[user["id"]] = {k: user.get(k) for k in ("first_name", "last_name", "username", "language_code")}

    def _settings_info_lines(self, user_id: Optional[int]) -> List[str]:
        t = self._tr.t
        lines: List[str] = []
        if user_id is not None:
            prof = self.__dict__.get("_profiles", {}).get(user_id, {})
            name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x) or "—"
            uname = f" (@{escape_html(prof['username'])})" if prof.get("username") else ""
            role = t("role_admin") if user_id in self._auth.list_admins() else t("role_user")
            lines.append(t("settings_info_user", name=escape_html(name), username=uname, id=user_id, role=role))
        lines.append(t("settings_info_access", admins=len(self._auth.list_admins()), users=len(self._auth.list_users())))
        lines.append(t("settings_info_router", host=escape_html(socket.gethostname() or "—")))
        wan_if = detect_default_route_interface()
        for iface in list_interfaces()[:4]:
            tag = " 🌍" if iface["name"] == wan_if else ""
            mac = f" · <code>{iface['mac']}</code>" if iface["mac"] else ""
            lines.append(f"   • {escape_html(iface['name'])}{tag}: <code>{iface['ip']}</code>{mac}")
        wan_ip = str(self._state.get("last_wan_ip") or "") if self._state is not None else ""
        if wan_ip:
            lines.append(t("settings_info_wan", ip=escape_html(wan_ip)))
        try:
            qurl = str(self._qbt.get_connection_info().get("url") or "")
        except Exception:
            qurl = ""
        if qurl:
            lines.append(t("settings_info_qbt", url=escape_html(qurl)))
        pc = getattr(self, "_computer", None)
        if pc is not None and pc.configured():
            lines.append(t("settings_info_pc", name=escape_html(pc.cfg.get("name") or t("btn_computer")),
                           ip=escape_html(pc.cfg.get("ip") or "—"), mac=escape_html(pc.cfg.get("mac") or "—")))
        return lines

    def _render_settings_home(self, user_id: Optional[int] = None) -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        title, _sep, prompt = t("settings_title", version=f"v{self._app_version}").partition("\n\n")
        text = "\n".join([title, ""] + self._settings_info_lines(user_id) + ["", prompt]).strip()
        rows = [
            [
                {"text": f"🔐 {t('settings_cat_sec')}", "callback_data": "cf:c:sec"},
                {"text": f"🤖 {t('settings_cat_aut')}", "callback_data": "cf:c:aut"},
            ],
            [
                {"text": f"🔔 {t('settings_cat_ntf')}", "callback_data": "cf:c:ntf"},
                {"text": f"💾 {t('settings_cat_mnt')}", "callback_data": "cf:c:mnt"},
            ],
            [{"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"}, {"text": f"🔄 {t('btn_refresh')}", "callback_data": "cf:m"}],
        ]
        return text, {"inline_keyboard": rows}

    def _render_settings_category(self, cat: str) -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        if cat == "sys":
            # Eski "Sistem & Entware" kategorisi artik ana menudeki Sistem sayfasi
            return self._render_system_hub()
        nav = [
            {"text": f"⬅️ {t('btn_back')}", "callback_data": "cf:m"},
            {"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"},
        ]
        if cat == "sec":
            rows = [
                [
                    {"text": f"🔐 {t('btn_pin')}", "callback_data": "cf:pin"},
                    {"text": f"🧾 {t('btn_audit')}", "callback_data": "cf:aud"},
                ],
                [
                    {"text": f"🔑 {t('settings_btn_security')}", "callback_data": "cf:sec"},
                    {"text": f"👥 {t('settings_btn_users')}", "callback_data": "us:m"},
                ],
                [
                    {"text": f"🖥 {t('menu_btn_profiles')}", "callback_data": "pf:m"},
                    {"text": f"⌨️ {t('btn_terminal')}", "callback_data": "sh:m"},
                ],
                nav,
            ]
            return t("settings_cat_sec_msg"), {"inline_keyboard": rows}
        if cat == "dl":
            try:
                turtle_on = self._qbt.get_speed_limits_mode()
            except QBittorrentError:
                turtle_on = False
            turtle_txt = f"🐢 {t('btn_turtle_toggle')}: {t('turtle_on' if turtle_on else 'turtle_off')}"
            rows = [
                [
                    {"text": f"⚡ {t('btn_speed')}", "callback_data": "sp:m"},
                    {"text": turtle_txt, "callback_data": "cf:tu"},
                ],
                [
                    {"text": f"⏰ {t('menu_btn_schedule')}", "callback_data": "sc:rf"},
                    {"text": f"⚙️ {t('settings_btn_sched')}", "callback_data": "ss:m"},
                ],
                [{"text": f"🛠 {t('settings_btn_general')}", "callback_data": "cf:gen"}],
                [
                    {"text": f"⬅️ {t('btn_back')}", "callback_data": "hb:tr"},
                    {"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"},
                ],
            ]
            return t("settings_cat_dl_msg"), {"inline_keyboard": rows}
        if cat == "aut":
            rows = [
                [
                    {"text": f"💽 {t('btn_disk_guard')}", "callback_data": "dk:m"},
                    {"text": f"🩺 {t('btn_recover')}", "callback_data": "rc:m"},
                ],
                [
                    {"text": f"🧠 {t('settings_btn_rules')}", "callback_data": "rl:m"},
                    {"text": f"🛡 {t('settings_btn_oom')}", "callback_data": "om:m"},
                ],
                [
                    {"text": f"🌡 {t('settings_btn_monitor')}", "callback_data": "ms:m"},
                    {"text": f"🤖 {t('settings_btn_autotasks')}", "callback_data": "at:m"},
                ],
                nav,
            ]
            return t("settings_cat_aut_msg"), {"inline_keyboard": rows}
        if cat == "ntf":
            rows = [
                [
                    {"text": f"📈 {t('settings_btn_digest')}", "callback_data": "dg:m"},
                    {"text": f"🌙 {t('settings_btn_quiet')}", "callback_data": "qh:m"},
                ],
                nav,
            ]
            return t("settings_cat_ntf_msg"), {"inline_keyboard": rows}
        if cat == "mnt":
            rows = [
                [
                    {"text": f"💾 {t('menu_btn_backup')}", "callback_data": "bk:m"},
                    {"text": f"📌 {t('settings_btn_pins')}", "callback_data": "mp:m"},
                ],
                [{"text": f"🌐 {t('menu_btn_lang')}", "callback_data": "ln:open"}],
                nav,
            ]
            return t("settings_cat_mnt_msg"), {"inline_keyboard": rows}
        return self._render_settings_home()

    def _render_settings_security(self) -> Tuple[str, Dict[str, Any]]:
        info = self._qbt.get_connection_info()
        wd_lbl = escape_html(self._watchdog_restart_cmd) if self._watchdog_restart_cmd else "—"
        text = self._tr.t(
            "settings_sec_msg",
            url=escape_html(info["url"]),
            username=escape_html(info["username"]),
            password="••••••••" if info["has_password"] else "—",
            watchdog_cmd=wd_lbl,
        )
        text += f"\n🔐 {self._tr.t('btn_pin')}: <b>{self._tr.t('on_label' if self._pin.enabled else 'off_label')}</b>"
        rows = [
            [
                {"text": f"🔐 {self._tr.t('btn_pin')}", "callback_data": "cf:pin"},
                {"text": f"📜 {self._tr.t('btn_audit')}", "callback_data": "cf:aud"},
            ],
            [
                {"text": f"🔑 {self._tr.t('btn_set_pass')}", "callback_data": "cf:in:pass"},
                {"text": f"👤 {self._tr.t('btn_set_user')}", "callback_data": "cf:in:user"},
            ],
            [
                {"text": f"🌐 {self._tr.t('btn_set_url')}", "callback_data": "cf:in:url"},
                {"text": f"🔄 {self._tr.t('btn_set_wd')}", "callback_data": "cf:in:wd"},
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:sec"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _render_settings_general(self) -> Tuple[str, Dict[str, Any]]:
        save_lbl = escape_html(self._default_save_path) if self._default_save_path else self._tr.t("qbt_default_path")
        seed_lbl = (
            f"{int(self._seed_target_hours)}h"
            if self._seed_target_hours > 0
            else self._tr.t("off_label")
        )
        ap_on = self._notifier.global_auto_pause if self._notifier is not None else False
        ap_lbl = self._tr.t("on_label" if ap_on else "off_label")
        text = self._tr.t(
            "settings_gen_msg",
            save_path=save_lbl,
            seed_hours=seed_lbl,
            language=escape_html(self._tr.native_label),
        )
        text += f"\n⏸ {self._tr.t('btn_set_autopause')}: <b>{ap_lbl}</b>"
        rows = [
            [
                {"text": f"📁 {self._tr.t('btn_set_path')}", "callback_data": "cf:in:path"},
                {"text": f"🏆 {self._tr.t('btn_set_seed')}", "callback_data": "cf:in:seed"},
            ],
            [
                {"text": f"{'✅' if ap_on else '⬜'} {self._tr.t('btn_set_autopause')}: {ap_lbl}", "callback_data": "cf:ap"}
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:dl"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_settings_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]
    ) -> None:
        sub = parts[1]
        if sub == "m":
            text, markup = self._render_settings_home(user_id)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "pin":
            act = parts[2] if len(parts) >= 3 else ""
            banner = ""
            if act == "set":
                self._arm_input(chat_id, user_id, "pinset", msg_id, {})
                markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "cf:pin"}]]}
                self._update_msg(chat_id, msg_id, self._tr.t("pin_set_prompt"), reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
                return
            if act == "rm" and self._pin.enabled:
                if self._config_path is not None:
                    update_config_values(self._config_path, {("security", "pin_hash"): ""})
                self._cfg.setdefault("security", {})["pin_hash"] = ""
                self._pin.set_hash("")
                self._audit.record(user_id, "pin", "removed")
                banner = self._tr.t("pin_removed")
            text, markup = self._render_pin_panel(banner)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "aud":
            text, markup = self._render_audit_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed") if len(parts) >= 3 else None)
            return

        if sub == "c" and len(parts) >= 3:
            text, markup = self._render_settings_category(parts[2])
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "sec":
            text, markup = self._render_settings_security()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "gen":
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "tu":
            self._qbt.toggle_speed_limits_mode()
            toast = self._tr.t(
                "turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off"
            )
            text, markup = self._render_settings_category("dl")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
            return

        if sub == "ap":
            if self._notifier is not None:
                nv = not self._notifier.global_auto_pause
                self._notifier.set_global_auto_pause(nv)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("bot", "auto_pause_on_seed_target"): nv})
                self._cfg.setdefault("bot", {})["auto_pause_on_seed_target"] = nv
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            return

        if sub == "cx":
            text, markup = self._render_settings_home()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("btn_cancel"))
            return

        if sub == "in" and len(parts) >= 3:
            field = parts[2]
            prompt_map = {
                "pass": "settings_prompt_pass",
                "user": "settings_prompt_user",
                "url": "settings_prompt_url",
                "wd": "settings_prompt_wd",
                "path": "settings_prompt_path",
                "seed": "settings_prompt_seed",
            }
            if field not in prompt_map:
                self._tg.answer_callback_query(cb_id)
                return

            with self._lock:
                self._pending_inputs[chat_id] = {
                    "user_id": user_id,
                    "field": field,
                    "msg_id": msg_id,
                    "meta": {},
                    "created_at": time.monotonic(),
                }
            back_cb = "cf:gen" if field in ("path", "seed") else "cf:sec"
            text = self._tr.t(prompt_map[field])
            markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": back_cb}]]}
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        self._tg.answer_callback_query(cb_id)

    def _consume_pending_input(
        self, chat_id: int, user_id: int, user_msg_id: Any, text: str
    ) -> bool:
        """Handle admin reply for active settings or v2.5 panel inputs."""
        with self._lock:
            pending = self._pending_inputs.get(chat_id)
            if not pending or pending["user_id"] != user_id:
                return False
            if (time.monotonic() - pending["created_at"]) > _INPUT_TTL_SEC:
                self._pending_inputs.pop(chat_id, None)
                return False
            self._pending_inputs.pop(chat_id, None)

        field = str(pending["field"])
        panel_msg_id = int(pending["msg_id"])
        meta = pending.get("meta") if isinstance(pending.get("meta"), dict) else {}

        if field in ("pin", "pinset"):
            if user_msg_id:
                try:
                    self._tg.delete_message(chat_id, int(user_msg_id))
                except TelegramError:
                    pass
            return self._consume_pin_input(chat_id, user_id, field, panel_msg_id, text.strip(), meta)

        if field == "sh_pin":
            if user_msg_id:
                try:
                    self._tg.delete_message(chat_id, int(user_msg_id))
                except TelegramError:
                    pass
            return self._consume_terminal_pin(chat_id, user_id, panel_msg_id, text.strip())

        if field in ("pc_name", "pc_mac", "pc_ip", "pc_user"):
            return self._consume_computer_input(chat_id, user_id, field, panel_msg_id, text.strip())

        if field in ("dk_min", "dk_mg"):
            return self._consume_disk_guard_input(chat_id, user_id, field, panel_msg_id, text.strip())

        if field in ("pass", "user", "url", "wd", "v26:pf_add", "v26:bk_pw", "v26:bk_dec") and user_msg_id:
            try:
                self._tg.delete_message(chat_id, int(user_msg_id))
            except TelegramError:
                pass

        val = text.strip()
        if field.startswith("v25:"):
            return self._ops_consume_input(chat_id, field, panel_msg_id, val, meta)
        if field.startswith("v26:"):
            return self._tools_consume_input(chat_id, field, panel_msg_id, val, meta)

        if val.lower() in ("/cancel", "/iptal"):
            t_out, mk = (
                self._render_settings_general()
                if field in ("path", "seed")
                else self._render_settings_security()
            )
            self._update_msg(chat_id, panel_msg_id, t_out, reply_markup=mk)
            return True

        try:
            if field == "pass":
                ver = self._qbt.test_and_update_credentials(password=val)
                if val and val not in self._secrets:
                    self._secrets.append(val)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "password"): val})
                self._cfg.setdefault("qbittorrent", {})["password"] = val
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "user":
                ver = self._qbt.test_and_update_credentials(username=val)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "username"): val})
                self._cfg.setdefault("qbittorrent", {})["username"] = val
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "url":
                if not (val.startswith("http://") or val.startswith("https://")):
                    raise ValueError(self._tr.t("err_url_scheme"))
                clean_url = val.rstrip("/")
                ver = self._qbt.test_and_update_credentials(base_url=clean_url)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "url"): clean_url})
                self._cfg.setdefault("qbittorrent", {})["url"] = clean_url
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "wd":
                cleaned_wd = "" if val in ("-", "none", "off", "0") else val
                if cleaned_wd:
                    try:
                        safe_command_argv(cleaned_wd)
                    except ValueError as exc:
                        self._audit.record(user_id, "watchdog_cmd", "rejected", cleaned_wd)
                        services = ", ".join(f"<code>{escape_html(x)}</code>" for x in list_init_services()) or "—"
                        self._send_msg(chat_id, self._tr.t("wd_cmd_invalid", error=escape_html(str(exc)), services=services))
                        t_out, mk = self._render_settings_security()
                        self._update_msg(chat_id, panel_msg_id, t_out, reply_markup=mk)
                        return True
                self._audit.record(user_id, "watchdog_cmd", "set", cleaned_wd or "-")
                self._watchdog_restart_cmd = cleaned_wd
                if self._notifier is not None:
                    self._notifier.set_watchdog_restart_cmd(cleaned_wd)
                if self._automation is not None:
                    self._automation.set_watchdog_restart_cmd(cleaned_wd)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("watchdog", "restart_command"): cleaned_wd})
                self._cfg.setdefault("watchdog", {})["restart_command"] = cleaned_wd
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_security()
            elif field == "path":
                cleaned_path = "" if val in ("-", "none", "default") else val
                self._default_save_path = cleaned_path
                if self._automation is not None:
                    self._automation.set_default_save_path(cleaned_path)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "default_save_path"): cleaned_path})
                self._cfg.setdefault("qbittorrent", {})["default_save_path"] = cleaned_path
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_general()
            elif field == "seed":
                hours = int(val)
                if hours < 0:
                    raise ValueError("Must be >= 0")
                self._seed_target_hours = float(hours)
                if self._notifier is not None:
                    self._notifier.set_seed_target_hours(float(hours))
                if self._config_path is not None:
                    update_config_values(
                        self._config_path,
                        {
                            ("bot", "seed_target_hours"): hours,
                            ("bot", "notify_on_seed_target"): hours > 0,
                        },
                    )
                self._cfg.setdefault("bot", {})["seed_target_hours"] = hours
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_general()
            else:
                return True

            self._update_msg(chat_id, panel_msg_id, f"{banner}\n\n{t_out}", reply_markup=mk)
        except (QBittorrentAuthError, QBittorrentError, ConfigError, ValueError) as exc:
            err_banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
            t_out, mk = (
                self._render_settings_general()
                if field in ("path", "seed")
                else self._render_settings_security()
            )
            self._update_msg(chat_id, panel_msg_id, f"{err_banner}\n\n{t_out}", reply_markup=mk)
        return True

    # =========================================================================
    # DIL SECIM ARACI (ILK ACILIS + /lang)
    # =========================================================================

    def _build_lang_keyboard(self, include_menu_back: bool = True) -> Dict[str, Any]:
        cur = self._tr.language
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code, flag, native_name in self._tr.available_languages():
            mark = "• " if (include_menu_back and code == cur) else ""
            row.append({"text": f"{mark}{flag} {native_name}", "callback_data": f"ln:set:{code}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if include_menu_back:
            rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return {"inline_keyboard": rows}

    def send_initial_language_prompt(self, admin_ids: Iterable[int]) -> None:
        text = (
            "🌐 <b>Select Language / Dil Seçin</b>\n\n"
            "Welcome to <b>qBot</b>! Please choose your language below.\n"
            "You can change it anytime with <code>/lang</code>."
        )
        markup = self._build_lang_keyboard(include_menu_back=False)
        for chat_id in admin_ids:
            try:
                self._send_msg(int(chat_id), text, reply_markup=markup)
            except TelegramError as exc:
                self._logger.warning("Failed to send initial language prompt to %s: %s", chat_id, exc)

    def send_setup_report(self, admin_ids: Iterable[int]) -> bool:
        """Kurulum sihirbazinin biraktigi ozeti (state: setup_report) yoneticilere bir kez gonder."""
        if self._state is None:
            return False
        report = self._state.get("setup_report")
        if not isinstance(report, dict) or not self._state.get_bool("language_selected", False):
            return False
        sent = False
        for chat_id in admin_ids:
            with self._tr.for_user(int(chat_id)):
                text, markup = self._render_setup_report(report)
                try:
                    self._send_msg(int(chat_id), text, reply_markup=markup)
                    sent = True
                except TelegramError as exc:
                    self._logger.warning("Failed to send setup report to %s: %s", chat_id, exc)
        if sent:
            self._state.set("setup_report", None)
        return sent

    def _render_setup_report(self, report: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        t = self._tr.t
        lines = [t("setup_ready_title")]
        if report.get("qbt_ok"):
            lines.append(t("setup_qbt_ok", version=escape_html(str(report.get("qbt_version") or ""))))
        else:
            lines.append(t("setup_qbt_fail"))
        if report.get("save_path"):
            lines.append(t("setup_save", path=escape_html(str(report["save_path"]))))
        prot = [t(f"setup_p_{p}") for p in report.get("protection") or [] if p in _SETUP_PROTECTIONS]
        lines.append(t("setup_prot", items=", ".join(prot)) if prot else t("setup_prot_none"))
        wait = str(report.get("wait_mount") or "")
        if wait.startswith("patched:"):
            lines.append(t("setup_wait", mount=escape_html(wait.split(":", 1)[1])))
        lines.append("")
        lines.append(t("setup_next"))
        markup = {"inline_keyboard": [[
            {"text": f"🔐 {t('btn_pin')}", "callback_data": "cf:pin"},
            {"text": f"🏠 {t('btn_menu')}", "callback_data": "mn:home"},
        ]]}
        return "\n".join(lines), markup

    def _render_lang_picker(self) -> Tuple[str, Dict[str, Any]]:
        return (
            self._tr.t("lang_title", current=escape_html(self._tr.native_label)),
            self._build_lang_keyboard(include_menu_back=True),
        )

    def _handle_lang_callback(
        self, cb_id: str, chat_id: int, msg_id: int, parts: List[str], user_id: int = 0, is_admin: bool = True
    ) -> None:
        sub = parts[1]
        if sub == "open":
            text, markup = self._render_lang_picker()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        if sub == "set" and len(parts) >= 3:
            code = parts[2].strip().lower()
            if not is_supported_language(code):
                self._tg.answer_callback_query(cb_id)
                return
            applied = self._tr.set_user_language(user_id, code) if user_id else code
            if self._state is not None:
                self._state.set("user_languages", self._tr.export_user_languages())
            if is_admin:
                # Yoneticinin secimi, dil secmemis kullanicilar ve gunlukler icin varsayilan olur.
                self._tr.set_language(applied)
                if self._state is not None:
                    self._state.set("language", applied)
                    self._state.set("language_selected", True)
            if self._on_language_change is not None:
                self._run_bg(self._on_language_change)
            with self._tr.using(applied):
                label = get_language_label(applied)
                text = self._tr.t("lang_changed", label=escape_html(label))
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": f"🌐 {self._tr.t('menu_btn_lang')}", "callback_data": "ln:open"},
                            {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                        ]
                    ]
                }
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=label)
            if is_admin:
                self.send_setup_report([chat_id])
            return
        self._tg.answer_callback_query(cb_id)
