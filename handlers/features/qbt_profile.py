"""Router profile panel: qBittorrent limits sized for the router's memory (core/qbt_profile.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import qbt_profile as QP
from handlers.features._shared import FeatureBase
from monitor.system_info import _read_meminfo
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

# Rows shown in the comparison (preference -> locale key of its label).
_SHOWN = (
    ("max_active_downloads", "qp_f_active_dl"),
    ("max_active_torrents", "qp_f_active_all"),
    ("max_connec", "qp_f_conn"),
    ("max_connec_per_torrent", "qp_f_conn_t"),
    ("max_uploads", "qp_f_slots"),
    ("disk_cache", "qp_f_cache"),
    ("checking_memory_use", "qp_f_check"),
)


class QbtProfileMixin(FeatureBase):
    """Settings → Downloads & Speed → Router Profile."""

    def render_qbt_profile_panel(self, selected: str = "", banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        mem = int(_read_meminfo().get("MemTotal", 0))
        rec = QP.recommended_profile(mem)
        selected = selected if selected in QP.PROFILES else rec
        try:
            current = self._qbt.get_preferences() or {}
        except QBittorrentError as exc:
            text = t("dash_qbt_down", error=escape_html(str(exc)[:120]))
            return text, {"inline_keyboard": [[self._btn_back("cf:c:dl"), self._btn_home()]]}
        target = QP.PROFILES[selected]
        lines = []
        for key, label in _SHOWN:
            if key not in current:
                continue
            now, new = current.get(key), target.get(key)
            mark = "  " if now == new else "→ "
            lines.append(f"{mark}{t(label)}: <b>{escape_html(str(now))}</b>" + ("" if now == new else f" → <b>{new}</b>"))
        changes = QP.changes_for(selected, current)
        text = t("qp_panel_msg", ram=f"{mem // (1024 * 1024)} MB" if mem else "?", rec=t(f"qp_{rec}"),
                 profile=t(f"qp_{selected}"), rows="\n".join(lines) or "—")
        if not changes:
            text += "\n\n" + t("qp_already")
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [[
            {"text": ("✅ " if p == selected else "") + t(f"qp_{p}") + (" ⭐" if p == rec else ""), "callback_data": f"qp:s:{p}"}
            for p in QP.PROFILE_ORDER
        ]]
        if changes:
            rows.append([{"text": f"✔️ {t('btn_qp_apply', count=len(changes))}", "callback_data": f"qp:ap:{selected}"}])
        saved = self._state.get(QP.STATE_KEY) if self._state is not None else None
        if isinstance(saved, dict) and saved.get("previous"):
            rows.append([{"text": f"↩️ {t('btn_qp_undo')}", "callback_data": "qp:un"}])
        rows.append([self._btn_back("cf:c:dl"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cb_qp(self, ctx: CallbackCtx) -> None:
        parts, t = ctx.parts, self._tr.t
        sub = parts[1]
        selected, banner = "", ""
        if sub == "s" and len(parts) >= 3:
            selected = parts[2]
        elif sub == "ap" and len(parts) >= 3 and parts[2] in QP.PROFILES:
            self._ack(ctx.cb_id)
            changes = QP.apply_profile(self._qbt, self._state, parts[2])
            self._audit.record(ctx.user_id, "qp:apply", parts[2], ",".join(sorted(changes)))
            selected, banner = parts[2], t("qp_applied", count=len(changes))
            text, markup = self.render_qbt_profile_panel(selected, banner)
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            return
        elif sub == "un":
            restored = QP.undo(self._qbt, self._state)
            self._audit.record(ctx.user_id, "qp:undo", "ok", ",".join(sorted(restored)))
            banner = t("qp_undone", count=len(restored))
        text, markup = self.render_qbt_profile_panel(selected, banner)
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)
