"""Button handlers of the core screens (menu, lists, details, settings, updates, ...).

Which kind goes to which method, and whether it is admin-only, is declared in handlers/routing.py.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import _FILTERS

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class CoreCallbacksMixin(RouterContext):
    """`_cb_<kind>` methods for the core screens."""

    def _cb_nf(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.parts, ctx.can_control
        self._handle_notify_action_callback(cb_id, chat_id, parts[1], parts[2], is_admin)

    def _cb_cf(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_settings_callback(cb_id, chat_id, msg_id, int(user_id), parts)

    def _cb_ln(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts, ctx.is_admin
        self._handle_lang_callback(cb_id, chat_id, msg_id, parts, int(user_id), is_admin)

    def _cb_fn(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        text, markup = self._render_find_results(parts[1], int(parts[2]) if parts[2].isdigit() else 0)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)

    def _cb_so(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        self._handle_sort_callback(cb_id, chat_id, msg_id, parts, is_admin=is_admin)

    def _cb_up(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        if parts[1] == "ck":
            self._run_bg(self._send_update_check, chat_id, msg_id, cb_id)
        elif parts[1] in ("go", "rbok"):
            # Reserved here, in the order the presses arrive: a second tap (or a second admin) is told
            # that an update is already running instead of starting a second updater.
            if not self._claim_update():
                self._ack(cb_id, self._tr.t("update_busy_short"), alert=True)
                return
            self._ack(cb_id, self._tr.t("update_starting"))
            self._update_msg(chat_id, msg_id, self._tr.t("update_rollback_running" if parts[1] == "rbok" else "update_running"))
            self._run_bg(self._trigger_self_update, chat_id, msg_id, parts[1] == "rbok", True)
        elif parts[1] == "rb":
            text, markup = self._render_rollback_confirm()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif parts[1] == "ch":
            nxt = "stable" if self._update_channel() == "beta" else "beta"
            self._settings.save({("bot", "update_channel"): nxt})
            self._latest_tag = None
            self._ack(cb_id, self._tr.t("upd_channel_changed", channel=self._tr.t(f"upd_channel_{nxt}")))
            self._run_bg(self._send_update_check, chat_id, msg_id)
        else:
            self._ack(cb_id)

    def _cb_wd(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, parts = ctx.cb_id, ctx.chat_id, ctx.parts
        if parts[1] == "rs":
            if not self._watchdog_restart_cmd:
                self._ack(cb_id, self._tr.t("watchdog_no_cmd"), alert=True)
                return
            self._ack(cb_id, self._tr.t("watchdog_restarting"))
            self._run_bg(self._restart_qbt_bg, chat_id)
        else:
            self._ack(cb_id)

    def _cb_mn(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.is_admin
        if parts[1] == "home":
            text, markup = self._render_menu(is_admin=is_admin)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif parts[1] == "rf":
            # Refresh: check for updates right away and write the result into the same message
            if is_admin:
                self._dash_checking = True
                self._ack(cb_id, self._tr.t("dash_checking_toast"))
            else:
                self._ack(cb_id)
            text, markup = self._render_menu(is_admin=is_admin)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            if is_admin:
                self._run_bg(self._dashboard_force_refresh, chat_id, msg_id, is_admin)
        elif parts[1] == "new":
            text, markup = self._render_menu(is_admin=is_admin)
            self._clear_old_buttons(chat_id, msg_id)
            self._send_panel(chat_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif parts[1] == "ex":
            if not is_admin:
                self._deny(cb_id)
                return
            self._ack(cb_id, self._tr.t("export_preparing"))
            self._run_bg(self._send_export_backup, chat_id)
        else:
            self._ack(cb_id)

    def _cb_lg(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        if parts[1] == "dl":                      # download the full log as a timestamped file (enh K)
            src = "qbt" if len(parts) > 2 and parts[2] == "qbt" else "qbot"
            self._ack(cb_id, self._tr.t("log_sending"))
            self._run_bg(self._send_log_file, chat_id, src)
            return
        text, markup = self._render_logs(src="qbt" if parts[1] == "qbt" else "qbot")
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, self._tr.t("callback_refreshed"))

    def _cb_cl(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_cleanup_callback(cb_id, chat_id, msg_id, parts)

    def _cb_ba(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_batch_callback(cb_id, chat_id, msg_id, parts)

    def _cb_pa(self, ctx: CallbackCtx) -> None:
        if not self._may_add(ctx.role):
            self._ack(ctx.cb_id, self._tr.t("users_cannot_add"), alert=True)
            return
        cb_id, chat_id, msg_id, user_id, parts, role = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts, ctx.role
        self._handle_preadd_callback(cb_id, chat_id, msg_id, int(user_id), role, parts)

    def _cb_sy(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._run_bg(self._handle_sysinfo_callback, cb_id, chat_id, msg_id, parts)

    def _cb_st(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.is_admin
        text, markup = self._render_menu(is_admin=is_admin)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, self._tr.t("callback_refreshed"))

    def _cb_pc(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_computer_callback(cb_id, chat_id, msg_id, int(user_id), parts)

    def _cb_sh(self, ctx: CallbackCtx) -> None:
        cb, cb_id, chat_id, msg_id, user_id, parts = ctx.cb, ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_terminal_callback(cb, cb_id, chat_id, msg_id, int(user_id), parts)

    def _cb_hb(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.is_admin
        self._handle_hub_callback(cb_id, chat_id, msg_id, parts, is_admin, can_control=ctx.can_control)

    def _cb_az(self, ctx: CallbackCtx) -> None:
        """Buttons of the removed Active Tasks screen in old messages: open the main menu instead."""
        text, markup = self._render_menu(ctx.is_admin)
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)

    def _cb_gl(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        notice = ""
        if parts[1] in ("pa", "ra"):
            notice = self._tr.t("action_paused_all" if parts[1] == "pa" else "action_resumed_all")
            self._ack(cb_id, notice)  # answer at once; the panel follows when qBittorrent has applied it
            cb_id = ""
            (self._qbt.pause_torrents if parts[1] == "pa" else self._qbt.resume_torrents)("all")
            time.sleep(0.4)
        elif parts[1] == "tu":
            self._qbt.toggle_speed_limits_mode()
            notice = self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off")
        text, markup = self._render_torrents_hub(ctx.is_admin, notice=notice, chat_id=chat_id, can_control=True)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, notice)

    def _cb_sp(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_speed_callback(cb_id, chat_id, msg_id, parts, admin=ctx.is_admin)

    def _cb_sc(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_schedule_callback(cb_id, chat_id, msg_id, parts[1])

    def _cb_ls(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        flt = parts[1] if parts[1] in _FILTERS else "all"
        page = max(0, int(parts[2])) if parts[2].isdigit() else 0
        text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)

    def _cb_dt(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        self._show_detail(cb_id, chat_id, msg_id, parts[1], parts[2] if parts[2] in _FILTERS else "all", max(0, int(parts[3])) if parts[3].isdigit() else 0, is_admin)

    def _cb_lv(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        flt = parts[3] if parts[3] in _FILTERS else "all"
        page = max(0, int(parts[4])) if parts[4].isdigit() else 0
        if parts[1] == "on":
            self._start_live_track(cb_id, chat_id, msg_id, parts[2], flt, page, is_admin)
        else:
            self._stop_live_track(chat_id)
            self._show_detail(cb_id, chat_id, msg_id, parts[2], flt, page, is_admin, toast=self._tr.t("live_stopped"))

    def _cb_fl(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        self._show_files(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, int(parts[4]) if parts[4].isdigit() else 0, is_admin)

    def _cb_ft(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._toggle_file_priority(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, int(parts[4]) if parts[4].isdigit() else 0, int(parts[5]) if parts[5].isdigit() else -1)

    def _cb_fa(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._set_all_files_priority(cb_id, chat_id, msg_id, parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0, int(parts[5]) if parts[5].isdigit() else 0, enable=(parts[1] == "1"))

    def _cb_tr(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts, is_admin = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts, ctx.can_control
        self._show_trackers(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, is_admin)

    def _cb_tl(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._show_torrent_limits(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0)

    def _cb_ts(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._apply_torrent_limit(cb_id, chat_id, msg_id, parts[1], int(parts[2]) * 1024 if parts[2].isdigit() else 0, parts[3], parts[4], int(parts[5]) if parts[5].isdigit() else 0)

    def _cb_ac(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._run_torrent_action(cb_id, chat_id, msg_id, parts[1], parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0)

    def _cb_export(self, ctx: CallbackCtx) -> None:
        kind = ctx.kind
        cb_id, chat_id, parts = ctx.cb_id, ctx.chat_id, ctx.parts
        self._handle_torrent_export_callback(cb_id, chat_id, kind, parts[1])

    def _cb_rc(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_recover_callback(cb_id, chat_id, msg_id, parts)

    def _cb_wn(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_wan_callback(cb_id, chat_id, msg_id, parts)

    def _cb_tf(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._handle_traffic_callback(cb_id, chat_id, msg_id, parts, int(ctx.user_id))

    def _cb_sz(self, ctx: CallbackCtx) -> None:
        self._handle_speedtest_callback(ctx)

    def _cb_dk(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        self._handle_disk_guard_callback(cb_id, chat_id, msg_id, int(user_id), parts)

    def _cb_dc(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        self._run_delete_confirmed(cb_id, chat_id, msg_id, parts[1], parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0)
