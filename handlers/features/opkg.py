"""Entware package updates (opkg)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from handlers.features._shared import FeatureBase, _fmt_elapsed
from monitor.entware_ops import check_opkg_updates, run_opkg_upgrade
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class OpkgMixin(FeatureBase):
    """Entware package updates (opkg)."""

    def send_opkg_check_bg(
        self, chat_id: int, msg_id: int | None, cb_id: str | None = None
    ) -> None:
        res = check_opkg_updates()
        self._record_opkg_check(res)  # a manual check updates the main panel too
        rows: list[list[dict[str, str]]] = []
        if not res.get("supported"):
            text = self._tr.t("opkg_unsupported")
        elif not res.get("ok"):
            text = self._tr.t("opkg_check_fail", error=escape_html(str(res.get("error", ""))))
        else:
            pkgs = res.get("packages") or []
            with self._lock:
                self._opkg_cache[chat_id] = pkgs
            if not pkgs:
                text = self._tr.t("opkg_up_to_date", time=res.get("checked_at", "—"))
            else:
                lines = [self._tr.t("opkg_avail_header", count=len(pkgs)), ""]
                for p in pkgs[:25]:
                    lines.append(
                        f"• <b>{escape_html(p['name'])}</b>: <code>{escape_html(p['old'])}</code> → <code>{escape_html(p['new'])}</code>"
                    )
                if len(pkgs) > 25:
                    lines.append(f"<i>… +{len(pkgs) - 25}</i>")
                text = "\n".join(lines)
                rows.append(
                    [{"text": f"⬆️ {self._tr.t('btn_opkg_upgrade', count=len(pkgs))}", "callback_data": "op:up"}]
                )
        rows.append(
            [
                self._btn_back("hb:sy"),
                self._btn_refresh("op:ck"),
                self._btn_home(),
            ]
        )
        mk = {"inline_keyboard": rows}
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
        else:
            self._send_panel(chat_id, text, reply_markup=mk)
        if cb_id is not None:
            self._ack(cb_id)

    def _run_opkg_upgrade_bg(self, chat_id: int, msg_id: int) -> None:
        with self._lock:
            expected = list(self._opkg_cache.get(chat_id, []))
        self._update_msg(chat_id, msg_id, self._tr.t("opkg_upgrading"))
        res = run_opkg_upgrade(expected)
        upgraded = res.get("upgraded") or []
        remaining = res.get("remaining") or []
        dur = _fmt_elapsed(int(res.get("duration_sec", 0)))

        lines = [
            self._tr.t(
                "opkg_upgrade_done" if res.get("ok") else "opkg_upgrade_fail",
                count=len(upgraded),
                duration=dur,
            ),
            "",
        ]
        for p in upgraded[:25]:
            lines.append(
                f"✅ <b>{escape_html(p['name'])}</b>: <code>{escape_html(p['old'])}</code> → <code>{escape_html(p['new'])}</code>"
            )
        if len(upgraded) > 25:
            lines.append(f"<i>… +{len(upgraded) - 25}</i>")
        if remaining:
            lines.append("")
            lines.append(self._tr.t("opkg_remaining", count=len(remaining)))
            for p in remaining[:10]:
                lines.append(f"⚠️ <code>{escape_html(p['name'])}</code> ({escape_html(p['old'])})")
        if res.get("error"):
            lines.extend(["", f"<code>{escape_html(str(res['error']))}</code>"])

        mk = {
            "inline_keyboard": [
                [
                    self._btn_refresh("op:ck"),
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:new"},
                ]
            ]
        }
        self._send_msg(chat_id, "\n".join(lines).strip(), reply_markup=mk)

    def _cb_op(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        if parts[1] == "ck":
            self._run_bg(self.send_opkg_check_bg, chat_id, msg_id, cb_id)
        elif parts[1] == "up":
            self._ack(cb_id, self._tr.t("opkg_upgrading_toast"))
            self._run_bg(self._run_opkg_upgrade_bg, chat_id, msg_id)
        else:
            self._ack(cb_id)
