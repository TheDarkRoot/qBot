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

    def _refresh_command_menu(self, force: bool = False) -> int:
        """Re-apply Telegram's "/" shortcut menu (v2.38, bug J). The plan auto-includes every command, admin,
        operator and chosen language, so a new command or user slots in on the next refresh. Cheap when nothing
        changed (signature guard) unless forced; returns how many scopes were written (0 when unchanged)."""
        try:
            from core.i18n import SUPPORTED_LANGUAGES
            user_langs = {int(k): v for k, v in self._tr.export_user_languages().items()}
            plan = C.plan_menu_registration(self._tr, [code for code, _, _ in SUPPORTED_LANGUAGES],
                                            self._auth.list_admins(), user_langs, self._auth.list_operators())
            sig = C.plan_signature(plan)
            if not force and self._state is not None and self._state.get("command_menu_sig") == sig:
                self._tr.release_unused()
                return 0
            done = C.apply_menu_plan(self._tg, plan)
            if self._state is not None and done == len(plan):
                self._state.set("command_menu_sig", sig)
            self._tr.release_unused()
            return done
        except Exception as exc:  # a menu refresh must never break the action that triggered it
            self._logger.warning("Command menu refresh failed: %s", exc)
            return 0

    def _dispatch_command(self, chat_id: int, user_id: int, role: Role, cmd: str, arg: str) -> None:
        spec = C.resolve(cmd)
        if spec is None:
            self._send_msg(chat_id, self._tr.t("cmd_unknown", cmd=escape_html(cmd[:32])))
            return
        if not C.allowed(spec, role):
            self._send_msg(chat_id, self._tr.t("admin_only"))
            return
        # torrent commands give operators the control buttons; everything else stays admin-only inside
        is_admin = role.can_control if spec.group == "torrents" else role is Role.ADMIN
        try:
            getattr(self, spec.handler)(chat_id, user_id, is_admin, arg)
        except QBittorrentError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _panel(self, chat_id: int, rendered: tuple) -> None:
        text, markup = rendered
        self._send_panel(chat_id, text, reply_markup=markup)

    # ---- Genel ----

    def _cmd_start(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        torrents = self._visible(self._qbt.get_torrents())
        self._send_msg(
            chat_id,
            self._tr.t(
                "welcome_msg",
                version=escape_html(self._app_version),
                role=self._tr.t(f"role_{C.access_level(self._auth.get_role(user_id))}"),
                user_id=user_id,
                qbt_ver=escape_html(self._qbt.get_app_version()),
                count=len(torrents),
            ),
        )

    def _cmd_menu(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_menu(is_admin=is_admin))

    _cmd_status = _cmd_menu

    def _cmd_help(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._send_msg(chat_id, C.build_help(self._tr, self._auth.get_role(user_id), self._app_version))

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
        if not self._gate_add(chat_id, user_id, self._auth.get_role(user_id), self._extract_magnet_name(arg), links=[arg]):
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
        self._handle_speed_command(chat_id, arg, admin=self._auth.get_role(user_id) is Role.ADMIN)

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
        # Outages merged into Traffic (v2.41.6, A3).
        self._panel(chat_id, self._render_traffic_panel())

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

    def _cmd_pc(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_computer_panel())

    def _cmd_wake(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        """/wake [name]: Wake-on-LAN for the named computer (or the one the panel shows)."""
        pcs = self._pc_list()
        idx = self._pc_sel()
        wanted = arg.strip().lower()
        if wanted:
            names = [self._pc_name(i).lower() for i in range(len(pcs))]
            matches = [i for i, n in enumerate(names) if n == wanted] or [i for i, n in enumerate(names) if n.startswith(wanted)]
            if len(matches) != 1:
                listing = ", ".join(f"<code>{escape_html(self._pc_name(i))}</code>" for i in range(len(pcs))) or "—"
                self._send_msg(chat_id, self._tr.t("pc_wake_which", names=listing))
                return
            idx = matches[0]
        pc = self._pc(idx)
        if pc is None or not pc.configured():
            self._panel(chat_id, self._render_computer_panel())
            return
        msg_id = self._send_msg(chat_id, self._tr.t("pc_wol_sending", name=escape_html(self._pc_name(idx))))
        if msg_id:
            self._pc_thread(self._pc_wake_bg, chat_id, msg_id, user_id, idx)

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

    def _cmd_setup(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self._render_setup_panel())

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

    def _cmd_requests(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_requests_list())
