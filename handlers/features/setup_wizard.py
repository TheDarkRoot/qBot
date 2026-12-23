"""In-Telegram first-time setup wizard (C.6, v2.41): a checklist that walks a new admin through the
essential configuration, each step linking to the panel that completes it. It reuses the existing panels
rather than duplicating their logic, so it stays correct as those panels evolve."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from handlers.features._shared import FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class SetupWizardMixin(FeatureBase):
    def _setup_steps(self) -> list[tuple[bool, str, str]]:
        """Each step as (done, label_key, target_callback). 'done' drives the ✅/⬜ marker."""
        cfg = self._cfg
        qbt = cfg.get("qbittorrent", {}) if isinstance(cfg.get("qbittorrent"), dict) else {}
        wd = cfg.get("watchdog", {}) if isinstance(cfg.get("watchdog"), dict) else {}
        wan = cfg.get("wan_monitor", {}) if isinstance(cfg.get("wan_monitor"), dict) else {}
        clients_ok = False
        try:
            clients_ok = bool(self._qbt.get_app_version())
        except Exception:
            clients_ok = False
        return [
            (True, "setup_step_lang", "ln:open"),
            (clients_ok, "setup_step_clients", "cf:sec"),
            (bool(qbt.get("default_save_path")), "setup_step_path", "cf:in:path"),
            (bool(wd.get("enabled")), "setup_step_watchdog", "cf:sec"),
            (bool(wan.get("enabled")), "setup_step_wan", "tf:m"),
        ]

    def _render_setup_panel(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        steps = self._setup_steps()
        done = sum(1 for s in steps if s[0])
        lines = [t("setup_title"), t("setup_progress", done=done, total=len(steps)), "", t("setup_intro")]
        rows: list[list[dict[str, str]]] = []
        for ok, label_key, target in steps:
            mark = "✅" if ok else "⬜"
            rows.append([{"text": f"{mark} {t(label_key)}", "callback_data": target}])
        if done >= len(steps):
            lines.append("\n" + t("setup_all_done"))
        rows.append([self._btn_refresh("su:r"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _cb_su(self, ctx: CallbackCtx) -> None:
        text, markup = self._render_setup_panel()
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)
