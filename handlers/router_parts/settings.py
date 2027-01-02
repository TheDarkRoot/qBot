"""Settings: /settings categories, text inputs and language selection."""

from __future__ import annotations

import socket
import time
from collections.abc import Iterable
from typing import Any

from api.qbittorrent import QBittorrentAuthError, QBittorrentError
from core import clock
from core.config import ConfigError
from core.i18n import get_language_label, is_supported_language
from core.notifier_parts.watchdog import AUTO_RESTART_CHOICES
from core.security import list_init_services, safe_command_argv
from handlers.router_parts.base import RouterContext
from handlers.routing import INPUT_KINDS
from monitor.network_info import detect_default_route_interface, list_interfaces
from telegram.client import TelegramError, escape_html

_INPUT_TTL_SEC = 180



_SETUP_PROTECTIONS = ("watchdog", "auto_recover", "disk_guard", "oom_guardian", "update_notify")


class SettingsMixin(RouterContext):
    """Settings: /settings categories, text inputs and language selection."""


    # =========================================================================
    # FULL IN-BOT SETTINGS (/settings)
    # =========================================================================

    def _remember_profile(self, user: Any) -> None:
        """Remember the last seen Telegram profile for the user info on the settings page."""
        if not isinstance(user, dict) or not isinstance(user.get("id"), int):
            return
        seen = {k: str(user.get(k) or "")[:80] for k in ("first_name", "last_name", "username", "language_code")}
        profiles = self.__dict__.setdefault("_profiles", {})
        if profiles.get(user["id"]) == seen:
            return
        profiles[user["id"]] = seen
        if self._state is not None:   # the name is still known after a restart
            self._state.set("profiles", {str(uid): p for uid, p in list(profiles.items())[-60:] if uid > 0})

    def _load_profiles(self) -> None:
        """The names remembered before the restart."""
        kept = self._state.get("profiles") if self._state is not None else None
        self.__dict__["_profiles"] = {int(uid): p for uid, p in kept.items() if uid.isdigit() and isinstance(p, dict)
                                      } if isinstance(kept, dict) else {}

    def _settings_info_lines(self, user_id: int | None) -> list[str]:
        t = self._tr.t
        lines: list[str] = []
        if user_id is not None:
            prof = self.__dict__.get("_profiles", {}).get(user_id, {})
            name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x) or "—"
            uname = f" (@{escape_html(prof['username'])})" if prof.get("username") else ""
            level = self._auth.get_role(user_id).value
            role = t(f"role_{level}")
            lines.append(t("settings_info_user", name=escape_html(name), username=uname, id=user_id, role=role))
        lines.append(t("settings_info_access", admins=len(self._auth.list_admins()),
                       operators=len(self._auth.list_operators()), users=len(self._auth.list_users())))
        lines.append(t("settings_info_router", host=escape_html(socket.gethostname() or "—")))
        lines.append(t("settings_info_clock", now=escape_html(clock.now_label())))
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

    def _render_settings_home(self, user_id: int | None = None) -> tuple[str, dict[str, Any]]:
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
            [self._btn_refresh("cf:m"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _render_settings_category(self, cat: str) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        if cat == "sys":
            # The old "System & Entware" category is now the System page on the main menu
            return self._render_system_hub()
        nav = [
            self._btn_back("cf:m"),
            self._btn_home(),
        ]
        if cat == "sec":
            # PIN and Terminal were removed here (bug I, v2.33): PIN lives in Security & Connection
            # (cf:sec) below, and Terminal is on the main menu, so both were duplicates on this page.
            rows = [
                [
                    {"text": f"🔑 {t('settings_btn_security')}", "callback_data": "cf:sec"},
                    {"text": f"🧾 {t('btn_audit')}", "callback_data": "cf:aud"},
                ],
                [
                    {"text": f"👥 {t('settings_btn_users')}", "callback_data": "us:m"},
                    {"text": f"🖥 {t('menu_btn_profiles')}", "callback_data": "pf:m"},
                ],
                nav,
            ]
            return t("settings_cat_sec_msg"), {"inline_keyboard": rows}
        if cat == "dl":
            try:
                turtle_on = self._qbt.get_speed_limits_mode()
            except QBittorrentError:
                turtle_on = False
            turtle_txt = f"🐢 {t('btn_turtle_toggle')}: {t('on_label' if turtle_on else 'off_label')}"
            rows = [
                [
                    {"text": f"⚡ {t('btn_speed')}", "callback_data": "sp:m"},
                    {"text": turtle_txt, "callback_data": "cf:tu"},
                ],
                # The scheduler's own settings (ss:m) were removed here (bug K, v2.33): they open from the
                # ⚙️ button inside the Scheduler panel (sc:rf), so a second "Scheduler" here was a duplicate.
                [
                    {"text": f"⏰ {t('menu_btn_schedule')}", "callback_data": "sc:rf"},
                    {"text": f"🛠 {t('settings_btn_general')}", "callback_data": "cf:gen"},
                ],
                [
                    {"text": f"🧰 {t('btn_qbt_profile')}", "callback_data": "qp:m"},
                ],
                self._nav_row(back="hb:tr"),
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
                [
                    {"text": f"🏷 {t('settings_btn_catrules')}", "callback_data": "cg:m"},
                    {"text": f"💓 {t('settings_btn_heartbeat')}", "callback_data": "hk:m"},
                ],
                [
                    {"text": f"👁 {t('btn_watchlist')}", "callback_data": "wl:m"},
                    {"text": f"🎬 {t('btn_media_server')}", "callback_data": "md:m"},
                ],
                [{"text": f"🪄 {t('btn_flows')}", "callback_data": "fw:m"}, {"text": f"⏸ {t('btn_hold')}", "callback_data": "hd:m"}],
                nav,
            ]
            return t("settings_cat_aut_msg"), {"inline_keyboard": rows}
        if cat == "ntf":
            rows = [
                [
                    {"text": f"📈 {t('settings_btn_digest')}", "callback_data": "dg:m"},
                    {"text": f"🌙 {t('settings_btn_quiet')}", "callback_data": "qh:m"},
                ],
                [{"text": f"📣 {t('settings_btn_push')}", "callback_data": "nt:m"}],
                nav,
            ]
            return t("settings_cat_ntf_msg"), {"inline_keyboard": rows}
        if cat == "mnt":
            rows = [
                [
                    {"text": f"💾 {t('menu_btn_backup')}", "callback_data": "bk:m"},
                    {"text": f"📌 {t('settings_btn_pins')}", "callback_data": "mp:m"},
                ],
                [
                    {"text": f"🌐 {t('menu_btn_lang')}", "callback_data": "ln:open"},
                    {"text": f"🕒 {t('settings_btn_timezone')}", "callback_data": "tz:m"},
                ],
                nav,
            ]
            return t("settings_cat_mnt_msg"), {"inline_keyboard": rows}
        return self._render_settings_home()

    def _render_settings_security(self) -> tuple[str, dict[str, Any]]:
        info = self._qbt.get_connection_info()
        wd_lbl = escape_html(self._watchdog_restart_cmd) if self._watchdog_restart_cmd else "—"
        text = self._tr.t(
            "settings_sec_msg",
            url=escape_html(info["url"]),
            username=escape_html(info["username"]),
            password="••••••••" if info["has_password"] else "—",
            watchdog_cmd=wd_lbl,
        )
        text += f"\n🔐 {self._tr.t('btn_pin')}: <b>{self._tr.t('on_label' if self._pin.enabled or self._pin.one else 'off_label')}</b>"
        auto_lbl = self._wd_auto_label()
        text += "\n" + self._tr.t("wd_auto_line", value=auto_lbl)
        rows = [
            [
                {"text": f"🔐 {self._tr.t('btn_pin')}", "callback_data": "cf:pin"},
                {"text": f"📜 {self._tr.t('btn_audit')}", "callback_data": "cf:aud:s"},
            ],
            [
                {"text": f"🔑 {self._tr.t('btn_set_pass')}", "callback_data": "cf:in:pass"},
                {"text": f"👤 {self._tr.t('btn_set_user')}", "callback_data": "cf:in:user"},
            ],
            [
                {"text": f"🌐 {self._tr.t('btn_set_url')}", "callback_data": "cf:in:url"},
                {"text": f"🔄 {self._tr.t('btn_set_wd')}", "callback_data": "cf:in:wd"},
            ],
            [{"text": f"🔁 {self._tr.t('btn_wd_auto', value=auto_lbl)}", "callback_data": "cf:wda"}],
            [{"text": f"🔗 {self._tr.t('web_btn')}", "callback_data": "cf:web"}],
            [
                self._btn_back("cf:c:sec"),
                self._btn_home(),
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _cf_watchdog_auto(self, cb_id: str, chat_id: int, msg_id: int, user_id: int) -> None:
        """Cycle the watchdog auto-restart interval (off → 5 → 10 → 30 → off) and redraw the security tab."""
        if not self._watchdog_restart_cmd:
            self._ack(cb_id, self._tr.t("wd_auto_needs_cmd"), alert=True)
            return
        choices = AUTO_RESTART_CHOICES
        cur = int(self._settings.section("watchdog").get("auto_restart_min") or 0)
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else choices[1]
        self._settings.save({("watchdog", "auto_restart_min"): nxt})
        self._audit.record(user_id, "watchdog_auto_restart", str(nxt))
        text, markup = self._render_settings_security()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, self._tr.t("settings_saved"))

    def _wd_auto_label(self) -> str:
        minutes = int(self._settings.section("watchdog").get("auto_restart_min") or 0) if getattr(self, "_settings", None) is not None else 0
        if not minutes or not self._watchdog_restart_cmd:
            return self._tr.t("off_label")
        return self._tr.t("wd_auto_after", minutes=minutes)

    def _render_settings_general(self) -> tuple[str, dict[str, Any]]:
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
        folders = self._qbt_folder_lines()   # the folders qBittorrent actually uses (bug F)
        if folders:
            text += "\n\n" + "\n".join(folders)
        rows = [
            [
                {"text": f"📁 {self._tr.t('btn_set_path')}", "callback_data": "cf:in:path"},
                {"text": f"🏆 {self._tr.t('btn_set_seed')}", "callback_data": "cf:in:seed"},
            ],
            [
                {"text": f"{'✅' if ap_on else '⬜'} {self._tr.t('btn_set_autopause')}: {ap_lbl}", "callback_data": "cf:ap"}
            ],
            [
                self._btn_back("cf:c:dl"),
                self._btn_home(),
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_settings_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]
    ) -> None:
        sub = parts[1]
        if sub == "m":
            text, markup = self._render_settings_home(user_id)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return

        if sub == "pin":
            act = parts[2] if len(parts) >= 3 else ""
            banner = ""
            if act == "set":
                self._arm_input(chat_id, user_id, "pinset", msg_id, {})
                markup = {"inline_keyboard": [[self._btn_cancel("cf:pin")]]}
                self._update_msg(chat_id, msg_id, self._tr.t("pin_set_prompt"), reply_markup=markup)
                self._ack(cb_id)
                return
            if act == "rm" and self._pin.enabled:
                self._settings.save({("security", "pin_hash"): ""})
                self._audit.record(user_id, "pin", "removed")
                banner = self._tr.t("pin_removed")
            text, markup = self._render_pin_panel(banner, back="sh:m" if act == "sh" else "cf:sec")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return

        if sub == "aud":
            if len(parts) >= 3 and parts[2] == "dl":
                self._send_audit_file(chat_id, cb_id)
                return
            origin = parts[2] if len(parts) >= 3 else ""   # s = opened from Security & Connection; r… = refresh
            text, markup = self._render_audit_panel("cf:sec" if origin.endswith("s") else "cf:c:sec")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("callback_refreshed") if origin.startswith("r") else None)
            return

        if sub == "c" and len(parts) >= 3:
            text, markup = self._render_settings_category(parts[2])
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return

        if sub == "sec":
            text, markup = self._render_settings_security()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return

        if sub == "wda":
            self._cf_watchdog_auto(cb_id, chat_id, msg_id, user_id)
            return

        if sub == "gen":
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return

        if sub == "web":
            self._cf_web(parts[2] if len(parts) >= 3 else "", cb_id, chat_id, msg_id, user_id)
            return

        if sub == "tu":
            self._qbt.toggle_speed_limits_mode()
            toast = self._tr.t(
                "turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off"
            )
            text, markup = self._render_settings_category("dl")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, toast)
            return

        if sub == "ap":
            if self._notifier is not None:
                nv = not self._notifier.global_auto_pause
                self._settings.save({("bot", "auto_pause_on_seed_target"): nv})
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
            return

        if sub == "cx":
            text, markup = self._render_settings_home()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("btn_cancel"))
            return

        if sub == "in" and len(parts) >= 3:
            self._cf_input_prompt(parts[2], cb_id, chat_id, msg_id, user_id)
            return

        self._ack(cb_id)

    def _cf_input_prompt(self, field: str, cb_id: str, chat_id: int, msg_id: int, user_id: int) -> None:
        """Arm a settings text input and show its prompt (extracted from the callback switch)."""
        prompt_map = {
            "pass": "settings_prompt_pass", "user": "settings_prompt_user", "url": "settings_prompt_url",
            "wd": "settings_prompt_wd", "path": "settings_prompt_path", "seed": "settings_prompt_seed",
            "web_pass": "web_prompt_pass", "web_wan": "web_prompt_wan", "web_lan": "web_prompt_lan",
        }
        if field not in prompt_map:
            self._ack(cb_id)
            return
        with self._lock:
            self._pending_inputs[chat_id] = {
                "user_id": user_id, "field": field, "msg_id": msg_id, "meta": {}, "created_at": time.monotonic(),
            }
        if field in ("path", "seed"):
            back_cb = "cf:gen"
        elif field.startswith("web_"):
            back_cb = "cf:web"
        else:
            back_cb = "cf:sec"
        text = self._tr.t(prompt_map[field])
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": [[self._btn_cancel(back_cb)]]})
        self._ack(cb_id)

    def _consume_feature_input(
        self, kind: str, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], user_id: int = 0
    ) -> bool:
        """Text inputs of the feature panels: `<kind>:<field>` -> self._input_<kind>(...)."""
        cancelled = val.lower() in ("/cancel", "/iptal")
        watch = self._replay_begin(chat_id, panel_msg_id, "watch")
        try:
            getattr(self, f"_input_{kind}")(chat_id, field, panel_msg_id, val, meta, cancelled)
        except ValueError as exc:
            # A validation error (e.g. a bad heartbeat URL): show it inline on the same prompt and keep
            # waiting for a corrected answer — never a separate "failed" notification (v2.36, bug H / G3).
            still_waiting = user_id and not cancelled and not self._replay_forget(watch)
            if still_waiting:
                with self._lock:
                    self._pending_inputs.setdefault(chat_id, {"user_id": user_id, "field": field, "msg_id": panel_msg_id,
                                                              "meta": meta, "created_at": time.monotonic()})
                self._update_msg(chat_id, panel_msg_id, self._tr.t("input_retry", error=escape_html(str(exc)[:180])),
                                 reply_markup={"inline_keyboard": [[self._btn_cancel(f"{kind}:m")]]})
            else:
                self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180])))
        except (QBittorrentError, ConfigError) as exc:
            self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180])))
            if user_id and not cancelled and not self._replay_forget(watch):
                with self._lock:
                    self._pending_inputs.setdefault(chat_id, {"user_id": user_id, "field": field, "msg_id": panel_msg_id,
                                                              "meta": meta, "created_at": time.monotonic()})
        finally:
            self._replay_forget(watch)
        return True

    # Fields whose answer is a secret: the user's message is deleted from the chat right away.
    _SENSITIVE_FIELDS = frozenset({"pin", "pw_app", "pinset", "sh_pin", "pass", "user", "url", "wd", "pf:add", "bk:pw", "bk:dec", "ab:pw", "hk:url", "md:tok", "ix:key", "nt:url", "nt:tok", "su:pw"})
    # Settings-panel text inputs: field -> handler(chat_id, user_id, value) returning the banner (or None).
    _SETTINGS_INPUTS: dict[str, str] = {
        "pass": "_input_qbt_password",
        "user": "_input_qbt_username",
        "url": "_input_qbt_url",
        "wd": "_input_watchdog_command",
        "path": "_input_default_save_path",
        "seed": "_input_seed_target",
        "web_pass": "_input_web_pass",
        "web_wan": "_input_web_wan",
        "web_lan": "_input_web_lan",
    }

    def _take_pending_input(self, chat_id: int, user_id: int) -> dict[str, Any] | None:
        """Remove and return this user's pending input for the chat (None if absent). One past its time
        limit comes back with "expired": True."""
        with self._lock:
            pending = self._pending_inputs.get(chat_id)
            if not pending or pending["user_id"] != user_id:
                return None
            self._pending_inputs.pop(chat_id, None)
        if (time.monotonic() - pending["created_at"]) > _INPUT_TTL_SEC:
            return dict(pending, expired=True)
        return pending

    def _expired_input(self, chat_id: int, pending: dict[str, Any], user_msg_id: Any, text: str) -> bool:
        """A reply after the prompt's time limit (v2.32.1). It is not used, and the prompt says so instead of
        waiting on the screen. A reply to a secret prompt (PIN, password, token) is deleted, as an answer in
        time would be, unless it is a command or a torrent link: those are handled as usual."""
        try:
            self._update_msg(chat_id, int(pending["msg_id"]), self._tr.t("input_expired", minutes=_INPUT_TTL_SEC // 60),
                             reply_markup={"inline_keyboard": [[self._btn_home()]]})
        except TelegramError as exc:
            self._logger.warning("Could not mark the expired prompt: %s", exc)
        low = text.strip().lower()
        is_other = low.startswith("/") or "magnet:?" in low or ".torrent" in low
        if str(pending["field"]) in self._SENSITIVE_FIELDS and not is_other:
            self._delete_user_message(chat_id, user_msg_id)
            return True
        return False

    def _delete_user_message(self, chat_id: int, user_msg_id: Any) -> None:
        if user_msg_id:
            try:
                self._tg.delete_message(chat_id, int(user_msg_id))
            except TelegramError:
                pass

    def _consume_pending_input(self, chat_id: int, user_id: int, user_msg_id: Any, text: str) -> bool:
        """Route an admin's text reply to the panel that asked for it. False: nothing was pending."""
        pending = self._take_pending_input(chat_id, user_id)
        if pending is None:
            return False
        if pending.get("expired"):
            return self._expired_input(chat_id, pending, user_msg_id, text)
        field = str(pending["field"])
        panel_msg_id = int(pending["msg_id"])
        raw_meta = pending.get("meta")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        val = text.strip()
        # Keep the chat clean: the typed answer to any armed prompt (a name, an hour, a PIN) is removed once
        # read, so folder/file names and the like no longer pile up in the conversation (v2.42.0, D4).
        self._delete_user_message(chat_id, user_msg_id)

        if field in ("pin", "pinset"):
            return self._consume_pin_input(chat_id, user_id, field, panel_msg_id, val, meta)
        if field == "pw_app":
            return self._consume_password(chat_id, user_id, panel_msg_id, val)
        if field == "sh_pin":
            return self._consume_terminal_pin(chat_id, user_id, panel_msg_id, val)
        if field in ("pc_name", "pc_mac", "pc_ip", "pc_user", "pc_sched",
                     "pc_sched_date", "pc_sched_dom", "pc_sched_rep"):
            return self._consume_computer_input(chat_id, user_id, field, panel_msg_id, val, meta)
        if field in ("dk_min", "dk_mg"):
            return self._consume_disk_guard_input(chat_id, user_id, field, panel_msg_id, val)
        if field == "tf_cap":
            return self._consume_traffic_cap_input(chat_id, user_id, panel_msg_id, val)
        if field == "tf_rd":
            return self._consume_traffic_reset_day_input(chat_id, user_id, panel_msg_id, val)
        if field == "smart_hour":
            return self._consume_smart_hour_input(chat_id, user_id, panel_msg_id, val)
        if field == "smart_keep":
            return self._consume_smart_keep_input(chat_id, user_id, panel_msg_id, val)
        if field == "speedtest_hour":
            return self._consume_speedtest_hour_input(chat_id, user_id, panel_msg_id, val)
        if field == "speedtest_keep":
            return self._consume_speedtest_keep_input(chat_id, user_id, panel_msg_id, val)
        kind = field.split(":", 1)[0] if ":" in field else ""
        if kind in INPUT_KINDS:
            return self._consume_feature_input(kind, chat_id, field, panel_msg_id, val, meta, user_id=user_id)
        return self._consume_settings_input(chat_id, user_id, field, panel_msg_id, val)

    def _consume_settings_input(self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str) -> bool:
        handler = self._SETTINGS_INPUTS.get(field)
        if handler is None:
            return True
        if field in ("path", "seed"):
            render = self._render_settings_general
        elif field.startswith("tr_"):
            render = self._render_clients
        elif field.startswith("web_"):
            render = self._render_web_links   # stay on the panel the answer was for (v2.43.2)
        else:
            render = self._render_settings_security
        banner: str | None = None
        if val.lower() not in ("/cancel", "/iptal"):
            try:
                banner = getattr(self, handler)(chat_id, user_id, val)
            except (QBittorrentAuthError, QBittorrentError, ConfigError, ValueError) as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        t_out, mk = render()
        self._update_msg(chat_id, panel_msg_id, f"{banner}\n\n{t_out}" if banner else t_out, reply_markup=mk)
        return True

    def _input_qbt_password(self, chat_id: int, user_id: int, val: str) -> str:
        ver = self._qbt.test_and_update_credentials(password=val)
        if val and val not in self._secrets:
            self._secrets.append(val)  # masked in logs from now on
        self._settings.save({("qbittorrent", "password"): val})
        return self._tr.t("settings_saved_qbt", ver=escape_html(ver))

    def _input_qbt_username(self, chat_id: int, user_id: int, val: str) -> str:
        ver = self._qbt.test_and_update_credentials(username=val)
        self._settings.save({("qbittorrent", "username"): val})
        return self._tr.t("settings_saved_qbt", ver=escape_html(ver))

    def _input_qbt_url(self, chat_id: int, user_id: int, val: str) -> str:
        if not (val.startswith("http://") or val.startswith("https://")):
            raise ValueError(self._tr.t("err_url_scheme"))
        clean_url = val.rstrip("/")
        ver = self._qbt.test_and_update_credentials(base_url=clean_url)
        self._settings.save({("qbittorrent", "url"): clean_url})
        return self._tr.t("settings_saved_qbt", ver=escape_html(ver))

    def _input_watchdog_command(self, chat_id: int, user_id: int, val: str) -> str | None:
        cleaned = "" if val in ("-", "none", "off", "0") else val
        if cleaned:
            try:
                safe_command_argv(cleaned)
            except ValueError as exc:
                self._audit.record(user_id, "watchdog_cmd", "rejected", cleaned)
                services = ", ".join(f"<code>{escape_html(x)}</code>" for x in list_init_services()) or "—"
                self._send_msg(chat_id, self._tr.t("wd_cmd_invalid", error=escape_html(str(exc)), services=services))
                return None
        self._audit.record(user_id, "watchdog_cmd", "set", cleaned or "-")
        self._settings.save({("watchdog", "restart_command"): cleaned})
        return self._tr.t("settings_saved")

    def _input_default_save_path(self, chat_id: int, user_id: int, val: str) -> str:
        cleaned = "" if val in ("-", "none") else val   # "default" dropped (bug F, v2.33.1)
        self._settings.save({("qbittorrent", "default_save_path"): cleaned})
        return self._tr.t("settings_saved")

    def _qbt_folder_lines(self) -> list[str]:
        """The folders qBittorrent actually uses now, read from its preferences (bug F, v2.33.1)."""
        t = self._tr.t
        try:
            p = self._qbt.get_preferences()
        except QBittorrentError:
            return []
        lines = [t("settings_folders_title")]

        def add(label_key: str, path: str) -> None:
            if str(path or "").strip():
                lines.append(f"• {t(label_key)}: <code>{escape_html(str(path))}</code>")

        add("folder_download", p.get("save_path", ""))
        if p.get("temp_path_enabled"):
            add("folder_incomplete", p.get("temp_path", ""))
        if p.get("export_dir"):
            add("folder_torrent_copy", p.get("export_dir", ""))
        if p.get("export_dir_fin"):
            add("folder_torrent_done", p.get("export_dir_fin", ""))
        scan = p.get("scan_dirs")
        if isinstance(scan, dict):
            for watched in list(scan)[:5]:
                add("folder_watched", watched)
        return lines if len(lines) > 1 else []

    def _input_seed_target(self, chat_id: int, user_id: int, val: str) -> str:
        hours = int(val)
        if hours < 0:
            raise ValueError(self._tr.t("err_not_negative"))
        self._settings.save({("bot", "seed_target_hours"): hours, ("bot", "notify_on_seed_target"): hours > 0})
        return self._tr.t("settings_saved")

    # =========================================================================
    # LANGUAGE PICKER (FIRST START + /lang)
    # =========================================================================

    def _build_lang_keyboard(self, include_menu_back: bool = True) -> dict[str, Any]:
        cur = self._tr.language
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for code, flag, native_name in self._tr.available_languages():
            mark = "• " if (include_menu_back and code == cur) else ""
            row.append({"text": f"{mark}{flag} {native_name}", "callback_data": f"ln:set:{code}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if include_menu_back:
            rows.append([self._btn_back("cf:c:mnt"), self._btn_home()])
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
        """Send the summary left by the setup wizard (state: setup_report) to the admins once."""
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

    def _render_setup_report(self, report: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        lines = [t("setup_ready_title")]
        if report.get("qbt_ok"):
            lines.append(t("setup_qbt_ok", version=escape_html(str(report.get("qbt_version") or ""))))
        else:
            lines.append(t("setup_qbt_none" if report.get("qbt_missing") else "setup_qbt_fail"))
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
            {"text": f"🚀 {t('btn_setup')}", "callback_data": "su:r"},
            {"text": f"🔐 {t('btn_pin')}", "callback_data": "cf:pin"},
            self._btn_home(),
        ]]}
        return "\n".join(lines), markup

    def _choose_language(self, user_id: int, code: str, is_admin: bool) -> str:
        """Keep a person's language; an admin's choice becomes the default for people without one and the logs."""
        applied = self._tr.set_user_language(user_id, code) if user_id else code
        if self._state is not None:
            self._state.set("user_languages", self._tr.export_user_languages())
        if is_admin:
            self._tr.set_language(applied)
            if self._state is not None:
                self._state.set("language", applied)
                self._state.set("language_selected", True)
        if self._on_language_change is not None:
            self._run_bg(self._on_language_change)
        return str(applied)

    def _render_lang_picker(self) -> tuple[str, dict[str, Any]]:
        return (
            self._tr.t("lang_title", current=escape_html(self._tr.native_label)),
            self._build_lang_keyboard(include_menu_back=True),
        )

    def _handle_lang_callback(
        self, cb_id: str, chat_id: int, msg_id: int, parts: list[str], user_id: int = 0, is_admin: bool = True
    ) -> None:
        sub = parts[1]
        if sub == "open":
            text, markup = self._render_lang_picker()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub == "set" and len(parts) >= 3:
            code = parts[2].strip().lower()
            if not is_supported_language(code):
                self._ack(cb_id)
                return
            applied = self._choose_language(user_id, code, is_admin)
            with self._tr.using(applied):
                label = get_language_label(applied)
                text = self._tr.t("lang_changed", label=escape_html(label))
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": f"🌐 {self._tr.t('menu_btn_lang')}", "callback_data": "ln:open"},
                            self._btn_home(),
                        ]
                    ]
                }
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._ack(cb_id, label)
            if is_admin:
                self.send_setup_report([chat_id])
            return
        self._ack(cb_id)
