"""/hold: one switch for everything the bot does by itself, and /webui: where the WebUI is and who may enter."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from core.pausing import FOREVER, HOLD
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

_SECONDS: dict[str, int | None] = {"1": 3600, "8": 8 * 3600, "on": None, "off": 0}


class HoldMixin(FeatureBase):
    """The hold panel and the WebUI's address."""

    def _render_hold(self) -> tuple[str, dict[str, Any]]:
        t, until = self._tr.t, HOLD.until()
        state = t("hold_state_off") if not until else t("hold_state_ever") if until == FOREVER else \
            t("hold_state_until", time=datetime.fromtimestamp(until).strftime("%d.%m %H:%M"))
        rows = [[{"text": f"▶️ {t('btn_hold_off')}", "callback_data": "hd:off"}]] if until else []
        rows += [[{"text": f"⏸ {t('btn_hold_1h')}", "callback_data": "hd:1"}, {"text": f"⏸ {t('btn_hold_8h')}", "callback_data": "hd:8"}],
                 [{"text": f"⏸ {t('btn_hold_ever')}", "callback_data": "hd:on"}], [self._btn_back("cf:c:aut"), self._btn_home()]]
        return t("hold_msg", state=state), {"inline_keyboard": rows}

    def _cb_hd(self, ctx: CallbackCtx) -> None:
        if ctx.sub in _SECONDS:
            HOLD.set(_SECONDS[ctx.sub])
            self._audit.record(ctx.user_id, "hold", "ok", ctx.sub)
        text, markup = self._render_hold()
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id)

    def _cmd_hold(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        text, markup = self._render_hold()
        self._send_panel(chat_id, text, reply_markup=markup)

    # ---- the WebUI's address ----

    def _webui_addresses(self) -> list[tuple[str, str]]:
        """(name, address) of the ways in: the one for everywhere, then the one at home."""
        web, out = self._cfg_section("web"), []
        for key, field in (("webui_everywhere", "public_url"), ("webui_at_home", "lan_url")):
            url = str(web.get(field) or "").rstrip("/")
            if urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname:
                out.append((self._tr.t(key), url))
        return out

    def _cmd_webui(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        t = self._tr.t
        ui = getattr(self._web_control, "ui", None)
        users = ui.store.users() if ui is not None else []
        cmd = f"cd {Path(__file__).resolve().parents[2]} && python3 webui.py"
        ways = self._webui_addresses()
        if not users:
            self._send_panel(chat_id, t("webui_none", cmd=escape_html(cmd)), reply_markup={"inline_keyboard": [[self._btn_home()]]})
            return
        text = t("webui_msg", urls="\n".join(f"{escape_html(n)}: {escape_html(u)}" for n, u in ways) or "—",
                 names=escape_html(", ".join(u["name"] for u in users)), cmd=escape_html(cmd))
        # Telegram refuses a button with an address it does not take for one, such as a bare host name.
        rows: list[list[dict[str, Any]]] = [[{"text": f"🌐 {n}", "url": u + "/"} for n, u in ways if "." in str(urlsplit(u).hostname)]]
        self._send_panel(chat_id, text, reply_markup={"inline_keyboard": [r for r in rows if r] + [[self._btn_home()]]})
