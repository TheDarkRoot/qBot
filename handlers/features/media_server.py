"""Media server panel: rescan Jellyfin / Emby / Plex libraries when torrents finish (core/media_server.py)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.media_server import KIND_LABELS, KINDS, validate_url
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from core.media_server import MediaRefresher
    from handlers.routing import CallbackCtx


class MediaServerMixin(FeatureBase):
    """Settings → Automations → Media Server."""

    def _md(self) -> MediaRefresher | None:
        return getattr(self._notifier, "media", None) if self._notifier is not None else None

    def _md_cfg(self) -> dict[str, Any]:
        md = self._md()
        return md.config() if md is not None else dict(self._cfg_section("media_server"))

    def render_media_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._md_cfg()
        md = self._md()
        st = md.status() if md is not None else {"at": 0.0}
        if st.get("at"):
            when = datetime.fromtimestamp(float(st["at"])).strftime("%d.%m.%Y %H:%M")
            last = f"{when} · {'✅' if st.get('ok') else '❌'} {escape_html(str(st.get('detail') or ''))}"
        else:
            last = "—"
        text = t(
            "md_panel_msg",
            status=t("on_label" if cfg["enabled"] else "off_label"),
            kind=KIND_LABELS.get(cfg["kind"], cfg["kind"]),
            url=escape_html(cfg["url"]) if cfg["url"] else "—",
            token=t("md_token_set") if cfg["token"] else "—",
            last=last,
        )
        if banner:
            text = f"{banner}\n\n{text}"
        on = bool(cfg["enabled"])
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🎬' if on else '⚪'} {t('btn_md_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "md:tg"}],
            [
                {"text": f"🔁 {KIND_LABELS.get(cfg['kind'], cfg['kind'])}", "callback_data": "md:kd"},
                {"text": f"🔗 {t('btn_md_url')}", "callback_data": "md:url"},
            ],
            [{"text": f"🔑 {t('btn_md_token')}", "callback_data": "md:tok"}],
        ]
        if cfg["url"] and cfg["token"]:
            rows.append([
                {"text": f"🧪 {t('btn_md_test')}", "callback_data": "md:ts"},
                {"text": f"🗑 {t('btn_hk_clear')}", "callback_data": "md:cl"},
            ])
        rows.append([self._btn_back("cf:c:aut"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _md_redraw(self, chat_id: int, msg_id: int, banner: str = "") -> None:
        text, markup = self.render_media_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _cb_md(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        sub = ctx.parts[1]
        cfg = self._md_cfg()
        if sub == "tg":
            if not cfg["enabled"] and not (cfg["url"] and cfg["token"]):
                self._ack(ctx.cb_id, t("md_need_setup"), alert=True)
                return
            self._save_cfg({("media_server", "enabled"): not cfg["enabled"]})
        elif sub == "kd":
            nxt = KINDS[(KINDS.index(cfg["kind"]) + 1) % len(KINDS)] if cfg["kind"] in KINDS else KINDS[0]
            self._save_cfg({("media_server", "kind"): nxt})
        elif sub in ("url", "tok"):
            self._set_pending(ctx.chat_id, ctx.user_id, f"md:{sub}", ctx.msg_id)
            prompt = t("md_prompt_url") if sub == "url" else t("md_prompt_token", kind=KIND_LABELS.get(cfg["kind"], ""))
            self._update_msg(ctx.chat_id, ctx.msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel("md:m")]]})
            self._ack(ctx.cb_id)
            return
        elif sub == "cl":
            self._save_cfg({("media_server", "url"): "", ("media_server", "token"): "", ("media_server", "enabled"): False})
        elif sub == "ts":
            self._ack(ctx.cb_id, t("md_testing"))
            self._run_bg(self._md_test_bg, ctx.chat_id, ctx.msg_id)
            return
        self._md_redraw(ctx.chat_id, ctx.msg_id)
        self._ack(ctx.cb_id)

    def _md_test_bg(self, chat_id: int, msg_id: int) -> None:
        md = self._md()
        ok, detail = md.refresh_now() if md is not None else (False, "—")
        self._md_redraw(chat_id, msg_id, self._tr.t("md_test_ok" if ok else "md_test_fail", detail=escape_html(detail)))

    def _input_md(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            if field == "md:url":
                try:
                    url = validate_url(val)
                except ValueError as exc:
                    raise ValueError(self._tr.t("md_bad_url")) from exc
                self._save_cfg({("media_server", "url"): url})
            else:
                token = val.strip()
                if len(token) < 8 or " " in token:
                    raise ValueError(self._tr.t("md_bad_token"))
                if token not in self._secrets:
                    self._secrets.append(token)   # masked in logs from now on
                self._save_cfg({("media_server", "token"): token})
            banner = self._tr.t("settings_saved")
        self._md_redraw(chat_id, panel_msg_id, banner)
