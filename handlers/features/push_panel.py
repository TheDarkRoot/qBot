"""Settings → Notifications → 📣 Second channel (v2.31): ntfy or Gotify for important alerts."""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING, Any

from core import push
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

_CYCLE = ("", "ntfy", "gotify")


class PushPanelMixin(FeatureBase):
    """ntfy / Gotify: alerts also arrive when Telegram cannot be reached."""

    def render_push_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._cfg_section("push")
        kind = str(cfg.get("kind") or "")
        url = str(cfg.get("url") or "")
        host = urllib.parse.urlsplit(url).hostname if url else ""
        text = t("nt_panel_msg", kind=push.LABELS.get(kind, t("off_label")),
                 host=escape_html(host or "—"), token=t("md_token_set") if cfg.get("token") else "—",
                 scope=t("nt_scope_critical" if cfg.get("only_critical", True) else "nt_scope_all"),
                 status=t("on_label" if push.CHANNEL.ready else "off_label"))
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [
            [{"text": f"🔁 {push.LABELS.get(kind, t('off_label'))}", "callback_data": "nt:kd"}],
        ]
        if kind:
            rows.append([{"text": f"🔗 {t('btn_md_url')}", "callback_data": "nt:url"},
                         {"text": f"🔑 {t('btn_nt_token')}", "callback_data": "nt:tok"}])
            rows.append([{"text": f"🎚 {t('nt_scope_critical' if cfg.get('only_critical', True) else 'nt_scope_all')}",
                          "callback_data": "nt:oc"}])
        if push.CHANNEL.ready:
            rows.append([{"text": f"🧪 {t('btn_hk_test')}", "callback_data": "nt:ts"},
                         {"text": f"🗑 {t('btn_hk_clear')}", "callback_data": "nt:cl"}])
        rows.append([self._btn_back("cf:c:ntf"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _nt_redraw(self, chat_id: int, msg_id: int, banner: str = "") -> None:
        text, markup = self.render_push_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _cb_nt(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        sub = ctx.parts[1]
        cfg = self._cfg_section("push")
        if sub == "kd":
            kind = str(cfg.get("kind") or "")
            self._save_cfg({("push", "kind"): _CYCLE[(_CYCLE.index(kind) + 1) % len(_CYCLE)] if kind in _CYCLE else ""})
        elif sub in ("url", "tok"):
            self._set_pending(ctx.chat_id, ctx.user_id, f"nt:{sub}", ctx.msg_id)
            kind = str(cfg.get("kind") or "ntfy")
            prompt = t("nt_prompt_url_gotify" if kind == "gotify" else "nt_prompt_url_ntfy") if sub == "url" \
                else t("nt_prompt_token_gotify" if kind == "gotify" else "nt_prompt_token_ntfy")
            self._update_msg(ctx.chat_id, ctx.msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel("nt:m")]]})
            self._ack(ctx.cb_id)
            return
        elif sub == "oc":
            self._save_cfg({("push", "only_critical"): not bool(cfg.get("only_critical", True))})
        elif sub == "cl":
            self._save_cfg({("push", "kind"): "", ("push", "url"): "", ("push", "token"): ""})
        elif sub == "ts":
            self._ack(ctx.cb_id, t("nt_testing"))
            self._run_bg(self._nt_test_bg, ctx.chat_id, ctx.msg_id)
            return
        self._nt_redraw(ctx.chat_id, ctx.msg_id)
        self._ack(ctx.cb_id)

    def _nt_test_bg(self, chat_id: int, msg_id: int) -> None:
        ok, err = push.CHANNEL.send_now(self._tr.t("nt_test_text"), critical=False)
        self._nt_redraw(chat_id, msg_id, self._tr.t("nt_test_ok") if ok else self._tr.t("nt_test_fail", detail=escape_html(err)))

    def _input_nt(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            value = val.strip()
            if field == "nt:url":
                try:
                    value = push.validate_url(value)
                except ValueError as exc:
                    raise ValueError(self._tr.t("md_bad_url")) from exc
                self._save_cfg({("push", "url"): value})
            else:
                if " " in value or len(value) > 200:
                    raise ValueError(self._tr.t("md_bad_token"))
                self._save_cfg({("push", "token"): value})
            if value and value not in self._secrets:
                self._secrets.append(value)   # masked in logs from now on
            banner = self._tr.t("settings_saved")
        self._nt_redraw(chat_id, panel_msg_id, banner)
