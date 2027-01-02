"""Entware service manager (/opt/etc/init.d)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from core.formatters import truncate
from handlers.features._shared import FeatureBase
from monitor.entware_ops import control_entware_service, list_entware_services
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


def _service_badge(script_name: str) -> str:
    """🔵⭐ for the init script of qBittorrent, the client qBot drives."""
    return "🔵⭐" if "qbit" in script_name.lower() else ""


class ServicesMixin(FeatureBase):
    """Entware service manager (/opt/etc/init.d)."""

    def render_services_list(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        services = list_entware_services()
        with self._lock:
            self._services_cache[chat_id] = services
        if not services:
            return (
                self._tr.t("svc_empty"),
                {"inline_keyboard": [[self._btn_back("hb:sy"), self._btn_home()]]},
            )
        lines = [self._tr.t("svc_header", count=len(services)), self._tr.t("svc_legend"), ""]
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for idx, svc in enumerate(services):
            ic = "🟢" if svc["status"] == "running" else ("🔴" if svc["status"] == "stopped" else "⚪")
            badge = _service_badge(svc["name"])
            bt = f"{badge} " if badge else ""
            lines.append(f"{ic} {bt}<code>{escape_html(svc['name'])}</code>")
            row.append({"text": f"{ic} {bt}{truncate(svc['name'], 16)}", "callback_data": f"sv:vw:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [
                self._btn_back("hb:sy"),
                self._btn_refresh("sv:ls"),
                self._btn_home(),
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_service_detail(self, chat_id: int, idx: int) -> tuple[str, dict[str, Any]]:
        with self._lock:
            svcs = list(self._services_cache.get(chat_id, []))
        if not (0 <= idx < len(svcs)):
            return self.render_services_list(chat_id)
        svc = svcs[idx]
        ic = "🟢" if svc["status"] == "running" else ("🔴" if svc["status"] == "stopped" else "⚪")
        st_lbl = self._tr.t("svc_running" if svc["status"] == "running" else "svc_stopped")
        badge = _service_badge(svc["name"])
        text = self._tr.t(
            "svc_detail_msg",
            name=(f"{badge} " if badge else "") + escape_html(svc["name"]),
            status=f"{ic} {st_lbl}",
            detail=escape_html(svc["detail"] or "—"),
        )
        if badge:
            text += "\n" + self._tr.t("svc_qbot_backend")
        rows = [
            [
                {"text": f"▶️ {self._tr.t('btn_svc_start')}", "callback_data": f"sv:ac:start:{idx}"},
                {"text": f"⏹ {self._tr.t('btn_sh_stop')}", "callback_data": f"sv:ac:stop:{idx}"},
            ] if svc["name"] != "S99qbot" else [],   # stopped, the bot could not be started from here again
            [{"text": f"🔄 {self._tr.t('btn_svc_restart')}", "callback_data": f"sv:ac:restart:{idx}"}],
            [self._btn_back("sv:ls")],
        ]
        return text, {"inline_keyboard": [row for row in rows if row]}

    def send_services_bg(self, chat_id: int, msg_id: int | None, cb_id: str | None = None) -> None:
        text, markup = self.render_services_list(chat_id)
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._ack(cb_id, self._tr.t("callback_refreshed"))

    def _run_service_action_bg(
        self, cb_id: str, chat_id: int, msg_id: int, action: str, idx: int
    ) -> None:
        with self._lock:
            svcs = list(self._services_cache.get(chat_id, []))
        if not (0 <= idx < len(svcs)):
            self._ack(cb_id)
            return
        name = svcs[idx]["name"]
        if name == "S99qbot" and action != "restart":   # an old button
            self._ack(cb_id, self._tr.t("svc_self_stop"), alert=True)
            return
        # Remember an intentional self-restart so the next start-up confirms "qBot restarted" (v2.36).
        if name == "S99qbot" and action == "restart" and self._state is not None:
            self._state.set("restart_notice", True, durable=True)
        ok, out = control_entware_service(name, action)
        toast = self._tr.t("svc_action_ok" if ok else "svc_action_fail", name=name, action=action)
        self._ack(cb_id, toast[:180], alert=not ok)
        if name == "S99qbot" and action in ("restart", "stop"):
            self._update_msg(chat_id, msg_id, self._tr.t("svc_self_restart"))
            return
        time.sleep(1.0)
        text, markup = self.render_services_list(chat_id)
        self._update_msg(chat_id, msg_id, f"{'✅' if ok else '❌'} <code>{escape_html(name)} {action}</code>\n<i>{escape_html(out[:140])}</i>\n\n{text}", reply_markup=markup)

    def _cb_sv(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        sub = parts[1]
        if sub == "ls":
            self._run_bg(self.send_services_bg, chat_id, msg_id, cb_id)
        elif sub == "vw" and len(parts) >= 3 and parts[2].isdigit():
            text, markup = self._render_service_detail(chat_id, int(parts[2]))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "ac" and len(parts) >= 4 and parts[3].isdigit():
            self._run_bg(self._run_service_action_bg, cb_id, chat_id, msg_id, parts[2], int(parts[3]))
        else:
            self._ack(cb_id)
