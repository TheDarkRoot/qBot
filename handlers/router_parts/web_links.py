"""Settings → Security & Connection → Download links: the web server panel (split from settings, v2.45.0)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from handlers.router_parts.base import RouterContext
from telegram.client import escape_html


class WebLinksMixin(RouterContext):
    """Password, addresses and the on/off switch of the download-link web server."""

    def _web_cfg(self) -> dict[str, Any]:
        sec = self._cfg.get("web")
        return sec if isinstance(sec, dict) else {}

    def _render_web_links(self) -> tuple[str, dict[str, Any]]:
        """Download-links / web-server panel: password, external + local address, and the on/off switch."""
        t = self._tr.t
        web = self._web_cfg()
        on = bool(web.get("enabled"))
        control = self._web_control
        running = control is not None and control.running
        wan = str(web.get("public_url") or "")
        lan = str(web.get("lan_url") or "")
        status = t("web_running") if running else (t("web_not_running") if on else t("off_label"))
        text = t("web_msg", status=status, pw=t("web_pw_set") if web.get("password") else t("web_pw_unset"),
                 wan=escape_html(wan) if wan else "—", lan=escape_html(lan) if lan else "—",
                 port=int(web.get("port", 7268) or 7268))
        if running and control.lan_error:
            text += "\n\n" + t("web_lan_failed", error=escape_html(control.lan_error[:160]))
        rows = [
            [{"text": f"🔑 {t('web_set_pass')}", "callback_data": "cf:in:web_pass"}],
            [{"text": f"🌍 {t('web_set_wan')}", "callback_data": "cf:in:web_wan"}],
            [{"text": f"🏠 {t('web_set_lan')}", "callback_data": "cf:in:web_lan"}],
            [{"text": f"{'🟢' if on else '⚪'} {t('web_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "cf:web:tg"}],
            [{"text": f"{'🟢' if web.get('mini_app') else '⚪'} Mini App: {t('on_label' if web.get('mini_app') else 'off_label')}", "callback_data": "cf:web:app"}],
            [self._btn_back("cf:sec"), self._btn_refresh("cf:web"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _web_apply(self) -> bool:
        """Restart the web server with the current settings; True when it runs (or is meant to be off)."""
        if self._web_control is None:
            return False
        running = bool(self._web_control.apply())
        return running or not self._web_cfg().get("enabled")

    def _cf_web(self, sub: str, cb_id: str, chat_id: int, msg_id: int, user_id: int) -> None:
        toast, alert = None, False
        if sub == "tg":
            web = self._web_cfg()
            if not web.get("enabled") and not web.get("password"):
                self._ack(cb_id, self._tr.t("web_need_pass"), alert=True)
                return
            new = not bool(web.get("enabled"))
            self._settings.save({("web", "enabled"): new})
            self._audit.record(user_id, "web_server", "on" if new else "off")
            ok = self._web_apply()
            toast, alert = self._tr.t(("on_label" if new else "off_label") if ok else "web_start_failed"), not ok
        elif sub == "app":
            web = self._web_cfg()
            new = not bool(web.get("mini_app"))
            if new and not (web.get("enabled") and web.get("password") and str(web.get("public_url") or "").startswith("https://")):
                self._ack(cb_id, self._tr.t("web_app_needs"), alert=True)
                return
            self._settings.save({("web", "mini_app"): new})
            self._audit.record(user_id, "mini_app", "on" if new else "off")
            ok = self._web_apply()
            self._run_bg(self._sync_app_button)
            toast, alert = self._tr.t(("on_label" if new else "off_label") if ok else "web_start_failed"), not ok
        text, markup = self._render_web_links()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast, alert=alert)

    def _sync_app_button(self) -> None:
        """The button next to the message box opens the Mini App, or the command list again."""
        from handlers.miniapp import sync_menu_button
        web = self._web_cfg()
        sync_menu_button(self, bool(web.get("mini_app")), str(web.get("public_url") or ""))  # type: ignore[arg-type]

    def _save_web_field(self, field: str, value: str) -> str:
        self._settings.save({("web", field): value})
        if self._web_cfg().get("enabled") and not self._web_apply():
            return self._tr.t("web_start_failed")
        return self._tr.t("web_saved")

    def _web_base_url(self, val: str, scheme: str) -> str:
        """An address typed without http(s):// gets the usual scheme; anything that is no address is refused."""
        raw = val.strip().rstrip("/")
        url = raw if "://" in raw else f"{scheme}://{raw}"
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in url):
            raise ValueError(self._tr.t("err_url_scheme"))
        return url

    def _input_web_pass(self, chat_id: int, user_id: int, val: str) -> str:
        if not val:
            raise ValueError(self._tr.t("web_need_pass"))
        if val not in self._secrets:
            self._secrets.append(val)
        return self._save_web_field("password", val)

    def _input_web_wan(self, chat_id: int, user_id: int, val: str) -> str:
        text = self._save_web_field("public_url", self._web_base_url(val, "https"))
        if self._web_cfg().get("mini_app"):   # the button holds the address
            self._run_bg(self._sync_app_button)
        return text

    def _input_web_lan(self, chat_id: int, user_id: int, val: str) -> str:
        url = self._web_base_url(val, "http")
        if urlsplit(url).port is None:   # 192.168.1.1 alone would open the router's own page
            url += f":{int(self._web_cfg().get('port', 7268) or 7268)}"
        return self._save_web_field("lan_url", url)
