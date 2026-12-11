"""Handlers of the text commands. Which commands exist, who may use them and their aliases live in
the `handlers/commands.py` registry; this module only holds what each command does."""

from __future__ import annotations

from api.qbittorrent import QBittorrentError
from core.auth import Role
from handlers import commands as C
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html


class CommandHandlersMixin(RouterContext):
    """Route `/command` texts to the matching `_cmd_<name>` method according to the registry."""

    def _dispatch_command(self, chat_id: int, user_id: int, role: Role, cmd: str, arg: str) -> None:
        is_admin = role is Role.ADMIN
        spec = C.resolve(cmd)
        if spec is None:
            self._send_msg(chat_id, self._tr.t("cmd_unknown", cmd=escape_html(cmd[:32])))
            return
        if spec.admin and not is_admin:
            self._send_msg(chat_id, self._tr.t("admin_only"))
            return
        try:
            getattr(self, spec.handler)(chat_id, user_id, is_admin, arg)
        except QBittorrentError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _panel(self, chat_id: int, rendered: tuple) -> None:
        text, markup = rendered
        self._send_panel(chat_id, text, reply_markup=markup)

    # ---- Genel ----

    def _cmd_start(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        torrents = self._qbt.get_torrents()
        self._send_msg(
            chat_id,
            self._tr.t(
                "welcome_msg",
                version=escape_html(self._app_version),
                role=self._tr.t("role_admin" if is_admin else "role_user"),
                user_id=user_id,
                qbt_ver=escape_html(self._qbt.get_app_version()),
                count=len(torrents),
            ),
        )

    def _cmd_menu(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_menu(is_admin=is_admin))

    _cmd_status = _cmd_menu

    def _cmd_help(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_msg(chat_id, C.build_help(self._tr, is_admin, self._app_version))

    def _cmd_lang(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_lang_picker())

    # ---- Torrentler ----

    def _cmd_list(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "all", 0, is_admin=is_admin)

    def _cmd_downloading(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "dl", 0, is_admin=is_admin)

    def _cmd_seeding(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "up", 0, is_admin=is_admin)

    def _cmd_completed(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "cp", 0, is_admin=is_admin)

    def _cmd_paused(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "ps", 0, is_admin=is_admin)

    def _cmd_errored(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_list(chat_id, "er", 0, is_admin=is_admin)

    def _cmd_find(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_find_command(chat_id, arg)

    def _cmd_add(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        if not arg:
            self._send_msg(chat_id, self._tr.t("add_usage"))
            return
        self._open_preadd_for_links(chat_id, user_id, [arg])

    def _cmd_search(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        if arg:
            self._run_bg(self.run_search_bg, chat_id, None, arg)
        else:
            self._panel(chat_id, self.render_search_home())

    def _cmd_categories(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_categories_panel(chat_id))

    def _cmd_speed(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._handle_speed_command(chat_id, arg)

    def _cmd_turtle(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._qbt.toggle_speed_limits_mode()
        self._send_msg(chat_id, self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off"))

    def _cmd_schedule(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._handle_schedule_command(chat_id, arg)

    def _cmd_pauseall(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._qbt.pause_torrents("all")
        self._send_msg(chat_id, self._tr.t("action_paused_all"))

    def _cmd_resumeall(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._qbt.resume_torrents("all")
        self._send_msg(chat_id, self._tr.t("action_resumed_all"))

    def _cmd_rss(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._handle_rss_command(chat_id, arg)

    # ---- Sistem ----

    def _cmd_sysinfo(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        tab = "dsk" if arg.strip().lower() in ("disk", "disks", "smart") else "sum"
        self._run_bg(self._send_sysinfo_bg, chat_id, tab)

    def _cmd_traffic(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_traffic_panel())

    def _cmd_outages(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_wan_panel())

    def _cmd_services(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_bg(self.send_services_bg, chat_id, None, None)

    def _cmd_opkg(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_bg(self.send_opkg_check_bg, chat_id, None, None)

    def _cmd_logs(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        src = "qbt" if arg.strip().lower() in ("qbt", "qbittorrent") else "qbot"
        self._panel(chat_id, self._render_logs(src=src))

    def _cmd_cleanup(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_bg(self._send_cleanup_scan, chat_id, None)

    def _cmd_update(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_bg(self._send_update_check, chat_id, None, None)

    # ---- Otomasyon ----

    def _cmd_rules(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_smart_rules_panel())

    def _cmd_autotasks(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_auto_tasks_panel())

    def _cmd_oom(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_oom_panel())

    def _cmd_digest(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_digest_panel())

    def _cmd_quiet(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_quiet_panel())

    # ---- Settings ----

    def _cmd_settings(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_settings_home(user_id))

    def _cmd_backup(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_backup_panel())

    def _cmd_export(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._run_bg(self._send_export_backup, chat_id)

    def _cmd_profiles(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_profiles_panel())

    def _cmd_pins(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_menu_pins_panel())

    def _cmd_audit(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_audit_panel())
